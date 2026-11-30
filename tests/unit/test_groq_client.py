"""Test bounded Groq retries and usage accounting (R6.3, R6.4)."""

import asyncio

import httpx
import pytest

from firstresponder.budget import Budget
from firstresponder.llm.base import LLMFailure
from firstresponder.llm.groq_client import GroqClient
from firstresponder.schemas.proposals import DecisionProposal
from firstresponder.settings import Settings
from firstresponder.trace import TraceWriter


@pytest.mark.parametrize("malformed", [False, True])
def test_groq_retries(tmp_path, malformed):
    trace = TraceWriter(tmp_path / "trace.jsonl")
    settings = Settings(llm_model="openai/gpt-oss-20b", groq_api_key="unused-by-mock")
    budget = Budget(settings, trace=trace, run_id="run")
    calls = []

    def respond(request):
        calls.append(request)
        if len(calls) == 1 and not malformed:
            return httpx.Response(429, headers={"Retry-After": "0"})
        return httpx.Response(
            200,
            headers={
                "x-ratelimit-remaining-tokens": "0",
                "x-ratelimit-reset-tokens": "0.01s",
            },
            json={
                "usage": {"prompt_tokens": 12, "completion_tokens": 3},
                "choices": [
                    {
                        "message": {
                            "content": "invalid"
                            if malformed
                            else '{"action":"escalate"}'
                        }
                    }
                ],
            },
        )

    client = GroqClient(
        settings, trace, transport=httpx.MockTransport(respond), request_interval=0
    )
    if malformed:
        with pytest.raises(LLMFailure, match="llm_invalid_output"):
            asyncio.run(client.complete(DecisionProposal, "schema", "evidence", budget))
    else:
        response = asyncio.run(
            client.complete(DecisionProposal, "schema", "evidence", budget)
        )
        assert response.action == "escalate"
        assert any(
            event.type == "rate_limited"
            for event in TraceWriter.read(tmp_path / "trace.jsonl")
        )
    assert len(calls) == 2
    assert budget.snapshot()["tokens_in"]["used"] == (24 if malformed else 12)
    assert budget.snapshot()["cost_usd"]["used"] > 0


def test_rolling_groq_quota_and_retry_after(tmp_path):
    import json

    class Clock:
        now = 0.0

        def __call__(self):
            return self.now

        async def sleep(self, seconds):
            self.now += seconds

    clock = Clock()
    trace_path = tmp_path / "quota.jsonl"
    trace = TraceWriter(trace_path)
    settings = Settings(llm_model="openai/gpt-oss-20b", groq_api_key="mock-only")
    sent = []

    def respond(request):
        sent.append(clock.now)
        body = json.loads(request.content)
        assert body["max_completion_tokens"] == 600
        assert body["reasoning_effort"] == "low"
        if len(sent) == 3:
            return httpx.Response(429, headers={"Retry-After": "7"})
        return httpx.Response(
            200,
            json={
                "usage": {
                    "prompt_tokens": 2400,
                    "completion_tokens": 600,
                    "total_tokens": 3000,
                },
                "choices": [{"message": {"content": '{"action":"escalate"}'}}],
            },
        )

    client = GroqClient(
        settings,
        trace,
        transport=httpx.MockTransport(respond),
        request_interval=0,
        clock=clock,
        sleep=clock.sleep,
    )

    async def incidents():
        for run_id in ("first", "second"):
            budget = Budget(settings, clock=clock, trace=trace, run_id=run_id)
            for _ in range(2):
                await client.complete(DecisionProposal, "schema", "x" * 2400, budget)

    asyncio.run(incidents())
    assert sent == [0, 0, 60, 67, 67]
    events = TraceWriter.read(trace_path)
    assert any(e.reason == "rolling_window" for e in events)
    assert any(e.reason == "provider_429" for e in events)
    assert [e.args["total_tokens"] for e in events if e.type == "llm_usage"] == [
        3000
    ] * 4
