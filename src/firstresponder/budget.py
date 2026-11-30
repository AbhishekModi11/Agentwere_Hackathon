"""Account for per-run usage and stop exhausted runs (R6.3, R8.1)."""

import time
from collections.abc import Callable, Mapping
from decimal import Decimal
from math import inf, isfinite, nextafter
from threading import RLock
from typing import Literal

from firstresponder.settings import Settings
from firstresponder.trace import TraceWriter

LimitKind = Literal["cost_usd", "llm_tokens", "steps", "wall_time_s"]


class BudgetExceeded(Exception):
    """Report the first limit exceeded by a run (R6.3)."""

    def __init__(self, kind: LimitKind, limit: float, used: float) -> None:
        self.kind = kind
        self.limit = limit
        self.used = used
        super().__init__(f"{kind} budget exceeded: {used} > {limit}")


class Budget:
    """Track one run's usage and retain its first breach (R6.3)."""

    def __init__(
        self,
        limits: Settings,
        clock: Callable[[], float] = time.monotonic,
        trace: TraceWriter | None = None,
        run_id: str | None = None,
    ) -> None:
        self._limits: dict[LimitKind, float] = {
            "cost_usd": limits.max_cost_usd,
            "llm_tokens": limits.max_llm_tokens,
            "steps": limits.max_steps,
            "wall_time_s": limits.max_wall_time_seconds,
        }
        if any(not isfinite(limit) or limit <= 0 for limit in self._limits.values()):
            raise ValueError("Budget limits must be finite and positive")
        if trace is not None and not run_id:
            raise ValueError("Budget tracing requires a run ID")
        self._clock = clock
        self._started = clock()
        self._trace = trace
        self._run_id = run_id
        self._lock = RLock()
        self._breach: tuple[LimitKind, float, float] | None = None
        self._used = dict.fromkeys(
            ("cost_usd", "steps", "tokens_in", "tokens_out"), Decimal(0)
        )

    @property
    def run_id(self) -> str | None:
        """Identify the run that can use this budget (R6.3)."""
        return self._run_id

    def _raise_if_exceeded(self, kind: LimitKind, used: Decimal) -> None:
        limit = self._limits[kind]
        if self._breach is None and used > Decimal(str(limit)):
            self._breach = (kind, limit, float(used))
            if self._trace is not None and self._run_id is not None:
                self._trace.write(
                    self._run_id,
                    "budget_exceeded",
                    kind=kind,
                    limit=limit,
                    used=float(used),
                )
        if self._breach is not None:
            raise BudgetExceeded(*self._breach)

    def _elapsed(self) -> float:
        return max(0.0, self._clock() - self._started)

    def charge(self, kind: str, amount: float) -> None:
        """Reserve a step or record usage already incurred (R6.3)."""
        if kind == "step":
            kind = "steps"
        if kind not in self._used:
            raise ValueError(f"Unknown budget charge kind: {kind}")
        if not isfinite(amount) or amount < 0:
            raise ValueError("Budget charges must be finite and nonnegative")
        with self._lock:
            used = self._used[kind] + Decimal(str(amount))
            if kind == "steps":
                self.check()
                self._raise_if_exceeded("steps", used)
            self._used[kind] = used
            if kind in {"tokens_in", "tokens_out"}:
                self._raise_if_exceeded("llm_tokens", self._llm_tokens())
            if kind == "cost_usd":
                self._raise_if_exceeded("cost_usd", used)
            if kind != "steps":
                self.check()

    def check(self) -> None:
        """Raise if the wall deadline or any prior limit was exceeded (R6.3)."""
        with self._lock:
            self._raise_if_exceeded("wall_time_s", Decimal(str(self._elapsed())))

    def remaining_wall_time(self) -> float:
        """Return the time available for an in-flight wait (R6.3)."""
        with self._lock:
            elapsed = self._elapsed()
            self._raise_if_exceeded("wall_time_s", Decimal(str(elapsed)))
            return self._limits["wall_time_s"] - elapsed

    def expire_wall_time(self) -> None:
        """Latch a breach when an asyncio wait reaches its wall deadline (R6.3)."""
        with self._lock:
            past_limit = nextafter(self._limits["wall_time_s"], inf)
            self._raise_if_exceeded(
                "wall_time_s", Decimal(str(max(self._elapsed(), past_limit)))
            )

    def charge_llm_usage(
        self, tokens_in: int, tokens_out: int, cost_usd: float
    ) -> None:
        """Record all usage from one provider response before checking limits (R6.3)."""
        charges = {
            "tokens_in": tokens_in,
            "tokens_out": tokens_out,
            "cost_usd": cost_usd,
        }
        if any(not isfinite(amount) or amount < 0 for amount in charges.values()):
            raise ValueError("Budget charges must be finite and nonnegative")
        with self._lock:
            for kind, amount in charges.items():
                self._used[kind] += Decimal(str(amount))
            self._raise_if_exceeded("llm_tokens", self._llm_tokens())
            self._raise_if_exceeded("cost_usd", self._used["cost_usd"])
            self.check()

    def _llm_tokens(self) -> Decimal:
        return self._used["tokens_in"] + self._used["tokens_out"]

    def snapshot(self) -> dict[str, dict[str, float | None]]:
        """Return current usage and limits, including unbounded token counts (R8.1)."""
        with self._lock:
            snapshot = {
                kind: {"used": float(used), "limit": self._limits.get(kind)}
                for kind, used in self._used.items()
            }
            snapshot["llm_tokens"] = {
                "used": float(self._llm_tokens()),
                "limit": self._limits["llm_tokens"],
            }
            snapshot["wall_time_s"] = {
                "used": self._elapsed(),
                "limit": self._limits["wall_time_s"],
            }
            return snapshot


def cost_for(
    model: str,
    tokens_in: int,
    tokens_out: int,
    pricing: Mapping[str, Mapping[str, float]],
) -> float:
    """Compute usage cost from the model's USD-per-million rates (R6.3)."""
    if model not in pricing:
        raise ValueError(f"Missing pricing for model {model!r}")
    if tokens_in < 0 or tokens_out < 0:
        raise ValueError("Token counts must be nonnegative")
    rates = pricing[model]
    input_rate = rates.get("input_usd_per_million")
    output_rate = rates.get("output_usd_per_million")
    if any(
        rate is None or not isfinite(rate) or rate < 0
        for rate in (input_rate, output_rate)
    ):
        raise ValueError(f"Invalid pricing for model {model!r}")
    assert input_rate is not None and output_rate is not None
    return float(
        (tokens_in * Decimal(str(input_rate)) + tokens_out * Decimal(str(output_rate)))
        / 1_000_000
    )
