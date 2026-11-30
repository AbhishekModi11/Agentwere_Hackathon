"""Bounded async Groq JSON-mode client (R6.3, R6.4)."""

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from time import monotonic

import httpx
import yaml
from pydantic import BaseModel, Field, ValidationError

from firstresponder.budget import Budget, cost_for
from firstresponder.llm.base import LLMFailure, Proposal
from firstresponder.llm.rate_limit import (
    MAX_COMPLETION_TOKENS,
    MAX_PROMPT_TOKENS,
    RateWindow,
    estimate_prompt_tokens,
    header_seconds,
)
from firstresponder.settings import Settings
from firstresponder.trace import TraceWriter

_URL = "https://api.groq.com/openai/v1/chat/completions"
_PRICING = Path(__file__).resolve().parents[3] / "config" / "pricing.yaml"


class Usage(BaseModel):
    prompt_tokens: int = Field(ge=0, strict=True)
    completion_tokens: int = Field(ge=0, strict=True)
    total_tokens: int | None = Field(default=None, ge=0, strict=True)


class Message(BaseModel):
    content: str


class Choice(BaseModel):
    message: Message


class Completion(BaseModel):
    choices: list[Choice] = Field(min_length=1, max_length=1)


class GroqClient:
    """Throttle requests across runs and charge even invalid replies (R6.3)."""

    def __init__(
        self,
        settings: Settings,
        trace: TraceWriter,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        request_interval: float = 0.0,
        clock: Callable[[], float] = monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.settings = settings
        self.trace = trace
        self.transport = transport
        self.request_interval = request_interval
        self._lock = asyncio.Lock()
        self._next_request = 0.0
        self._clock = clock
        self._sleep = sleep
        self._window = RateWindow()
        self._pricing = yaml.safe_load(_PRICING.read_text(encoding="utf-8"))

    async def complete(
        self,
        schema: type[Proposal],
        system: str,
        evidence: str,
        budget: Budget,
    ) -> Proposal:
        model = self.settings.llm_model
        key = self.settings.groq_api_key
        run_id = budget.run_id
        if not model or not key or not run_id:
            raise LLMFailure("llm_unconfigured")
        try:
            rates = self._pricing[model]
            if (
                min(rates["input_usd_per_million"], rates["output_usd_per_million"])
                <= 0
            ):
                raise ValueError
            cost_for(model, 1, 1, self._pricing)
        except (KeyError, TypeError, ValueError):
            raise LLMFailure("llm_missing_pricing") from None

        estimated_input = estimate_prompt_tokens(system, evidence)
        if estimated_input > MAX_PROMPT_TOKENS:
            raise LLMFailure("llm_prompt_too_large")
        estimated_total = estimated_input + MAX_COMPLETION_TOKENS
        body = {
            "model": model,
            "response_format": {"type": "json_object"},
            "max_completion_tokens": MAX_COMPLETION_TOKENS,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": evidence},
            ],
        }
        if model == "openai/gpt-oss-20b":
            body["reasoning_effort"] = "low"
            body["reasoning_format"] = "hidden"

        parse_failures = 0
        rate_failures = 0
        deadline = asyncio.timeout(budget.remaining_wall_time())
        try:
            async with (
                deadline,
                httpx.AsyncClient(
                    timeout=self.settings.tool_timeout_seconds,
                    trust_env=False,
                    transport=self.transport,
                    headers={"Authorization": f"Bearer {key.get_secret_value()}"},
                ) as client,
            ):
                while True:
                    async with self._lock:
                        while True:
                            now = self._clock()
                            delay, throttle = self._window.delay(now, estimated_total)
                            backoff = self._next_request - now
                            if max(delay, backoff) <= 0:
                                break
                            if delay > 0:
                                self.trace.write(
                                    run_id, "rate_limited", reason=throttle
                                )
                            await self._sleep(max(delay, backoff))

                        budget.charge("step", 1)
                        now = self._clock()
                        reservation = self._window.reserve(now, estimated_total)
                        self._next_request = now + self.request_interval
                        response = await client.post(_URL, json=body)
                        now = self._clock()
                        self._window.observe(now, response.headers)
                        if response.status_code == 429:
                            reservation.tokens = 0
                            rate_failures += 1
                            delay = header_seconds(
                                response.headers.get("retry-after"),
                                2**rate_failures,
                            )
                            self._next_request = max(self._next_request, now + delay)
                            self.trace.write(
                                run_id,
                                "rate_limited",
                                reason="provider_429",
                                attempt=rate_failures,
                            )
                            if rate_failures > 2:
                                raise LLMFailure("llm_rate_limited")
                            continue

                        if response.status_code not in {200, 400}:
                            raise LLMFailure("llm_http_error")
                        try:
                            payload = response.json()
                        except ValueError:
                            payload = None
                        if not isinstance(payload, dict):
                            payload = {}
                        if response.status_code == 200 or "usage" in payload:
                            usage = self._account_usage(
                                run_id, model, payload.get("usage"), budget
                            )
                            reservation.tokens = usage
                    if response.status_code == 400:
                        error = payload.get("error")
                        if (
                            not isinstance(error, dict)
                            or error.get("code") != "json_validate_failed"
                        ):
                            raise LLMFailure("llm_http_error")
                    else:
                        try:
                            reply = Completion.model_validate(payload)
                            return schema.model_validate_json(
                                reply.choices[0].message.content
                            )
                        except ValidationError:
                            pass
                    parse_failures += 1
                    self.trace.write(
                        run_id, "llm_invalid_output", attempt=parse_failures
                    )
                    if parse_failures >= 2:
                        raise LLMFailure("llm_invalid_output")
        except TimeoutError:
            if deadline.expired():
                budget.expire_wall_time()
            raise LLMFailure("llm_timeout") from None
        except httpx.HTTPError:
            raise LLMFailure("llm_transport_error") from None

    def _account_usage(
        self, run_id: str, model: str, item: object, budget: Budget
    ) -> int:
        try:
            usage = Usage.model_validate(item)
        except ValidationError:
            raise LLMFailure("llm_missing_usage") from None
        combined = usage.prompt_tokens + usage.completion_tokens
        total = max(combined, usage.total_tokens or 0)
        cost = cost_for(
            model, usage.prompt_tokens, total - usage.prompt_tokens, self._pricing
        )
        self.trace.write(
            run_id,
            "llm_usage",
            cost_usd=cost,
            args={
                "tokens_in": usage.prompt_tokens,
                "tokens_out": usage.completion_tokens,
                "total_tokens": total,
            },
        )
        budget.charge_llm_usage(usage.prompt_tokens, total - usage.prompt_tokens, cost)
        return total
