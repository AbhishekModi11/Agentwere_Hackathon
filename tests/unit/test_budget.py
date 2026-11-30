"""Exercise per-run limits, accounting and gateway enforcement (R6.3)."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from test_gateway import Spy, context, logs

from firstresponder.budget import Budget, BudgetExceeded, cost_for
from firstresponder.gateway import Gateway
from firstresponder.settings import Settings
from firstresponder.trace import TraceWriter


class Clock:
    now = 100.0

    def __call__(self) -> float:
        return self.now


@pytest.mark.parametrize(
    ("kind", "limit", "retained"),
    [("cost_usd", 1, 2), ("steps", 2, 2), ("wall_time_s", 3, 4)],
)
def test_independent_sticky_limits(
    tmp_path: Path, kind: str, limit: int, retained: int
) -> None:
    path = tmp_path / "trace.jsonl"
    clock = Clock()
    budget = Budget(
        Settings(max_cost_usd=1, max_steps=2, max_wall_time_seconds=3),
        clock=clock,
        trace=TraceWriter(path),
        run_id="run",
    )
    if kind == "wall_time_s":
        clock.now += limit
    else:
        budget.charge(kind, limit)
    budget.check()

    with pytest.raises(BudgetExceeded) as raised:
        if kind == "wall_time_s":
            clock.now += 1
            budget.check()
        else:
            budget.charge(kind, 1)
    assert (raised.value.kind, raised.value.limit, raised.value.used) == (
        kind,
        limit,
        limit + 1,
    )
    assert budget.snapshot()[kind] == {"used": retained, "limit": limit}

    clock.now = 100
    for _ in range(2):
        with pytest.raises(BudgetExceeded, match=kind):
            budget.check()
    (event,) = TraceWriter.read(path)
    assert (event.type, event.kind, event.limit, event.used) == (
        "budget_exceeded",
        kind,
        limit,
        limit + 1,
    )


@pytest.mark.parametrize("amount", [-1, float("nan"), float("inf")])
def test_invalid_charge(amount: float) -> None:
    budget = Budget(Settings())
    with pytest.raises(ValueError):
        budget.charge("tokens_in", amount)
    assert budget.snapshot()["tokens_in"]["used"] == 0


@pytest.mark.parametrize(
    "field", ["max_cost_usd", "max_steps", "max_wall_time_seconds"]
)
@pytest.mark.parametrize("value", [0, -1])
def test_invalid_limit(field: str, value: int) -> None:
    limits = Settings().model_copy(update={field: value})
    with pytest.raises(ValueError):
        Budget(limits)


def test_concurrent_charges_and_snapshot() -> None:
    budget = Budget(
        Settings(max_cost_usd=1, max_steps=4, max_wall_time_seconds=5), clock=Clock()
    )
    with ThreadPoolExecutor() as pool:
        list(pool.map(lambda _: budget.charge("tokens_in", 3), range(100)))
    budget.charge("tokens_out", 5)
    budget.charge("step", 1)
    assert budget.snapshot() == {
        "cost_usd": {"used": 0, "limit": 1},
        "steps": {"used": 1, "limit": 4},
        "wall_time_s": {"used": 0, "limit": 5},
        "tokens_in": {"used": 300, "limit": None},
        "tokens_out": {"used": 5, "limit": None},
        "llm_tokens": {"used": 305, "limit": 16_000},
    }


def test_pricing() -> None:
    pricing = {"example": {"input_usd_per_million": 2.0, "output_usd_per_million": 4.0}}
    assert cost_for("example", 100, 50, pricing) == pytest.approx(0.0004)
    with pytest.raises(ValueError, match="missing-model"):
        cost_for("missing-model", 100, 50, pricing)


def test_incurred_usage_is_retained_after_exhaustion() -> None:
    budget = Budget(Settings(max_cost_usd=0.3), clock=Clock())
    budget.charge("cost_usd", 0.1)
    budget.charge("cost_usd", 0.2)
    budget.check()
    with pytest.raises(BudgetExceeded, match="cost_usd"):
        budget.charge("cost_usd", 0.1)
    with pytest.raises(BudgetExceeded, match="cost_usd"):
        budget.charge("tokens_out", 5)
    assert budget.snapshot()["cost_usd"]["used"] == 0.4
    assert budget.snapshot()["tokens_out"]["used"] == 5


def test_gateway_refuses_dispatch_after_wall_deadline(tmp_path: Path) -> None:
    clock = Clock()
    trace = TraceWriter(tmp_path / "trace.jsonl")
    budget = Budget(
        Settings(max_wall_time_seconds=1), clock=clock, trace=trace, run_id="run"
    )
    spy = Spy()
    gateway = Gateway(trace, {"read_logs": spy}, budget=budget)
    clock.now += 2
    result = asyncio.run(gateway.call(context(), "run", logs()))
    assert (result.status, result.reason) == ("failed", "budget_exceeded")
    assert not spy.calls
    assert budget.snapshot()["steps"]["used"] == 0


def test_gateway_cuts_off_retries_and_isolates_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MAX_STEPS", "2")
    path = tmp_path / "trace.jsonl"
    spy = Spy()
    spy.failures = 2
    gateway = Gateway(TraceWriter(path), {"read_logs": spy}, backoff_s=0)

    for _ in range(2):
        result = asyncio.run(gateway.call(context(), "run-a", logs()))
        assert (result.status, result.reason) == ("failed", "budget_exceeded")
    assert len(spy.calls) == 2
    events = TraceWriter.read(path, "run-a")
    (exceeded,) = [event for event in events if event.type == "budget_exceeded"]
    assert (exceeded.kind, exceeded.limit, exceeded.used) == ("steps", 2, 3)
    assert events[-1].reason == "budget_exceeded"
    assert asyncio.run(gateway.call(context(), "run-b", logs())).status == "ok"
    gateway.release_budget("run-a")
    assert asyncio.run(gateway.call(context(), "run-a", logs())).status == "ok"


def test_injected_budget_cannot_cross_runs(tmp_path: Path) -> None:
    trace = TraceWriter(tmp_path / "trace.jsonl")
    spy = Spy()
    with pytest.raises(ValueError, match="run ID"):
        Gateway(trace, {"read_logs": spy}, budget=Budget(Settings()))
    budget = Budget(Settings(), run_id="run-a", trace=trace)
    gateway = Gateway(trace, {"read_logs": spy}, budget=budget)
    result = asyncio.run(gateway.call(context(), "run-b", logs()))
    assert result.status == "failed"
    assert not spy.calls
    assert budget.snapshot()["steps"]["used"] == 0
    assert asyncio.run(gateway.call(context(), "run-a", logs())).status == "ok"


def test_llm_usage_is_recorded_atomically_after_wall_breach(tmp_path: Path) -> None:
    clock = Clock()
    trace = TraceWriter(tmp_path / "trace.jsonl")
    budget = Budget(
        Settings(max_wall_time_seconds=1),
        clock=clock,
        trace=trace,
        run_id="run",
    )
    clock.now += 2
    with pytest.raises(BudgetExceeded, match="wall_time_s"):
        budget.check()
    with pytest.raises(BudgetExceeded, match="wall_time_s"):
        budget.charge_llm_usage(10, 20, 0.3)
    snapshot = budget.snapshot()
    assert snapshot["tokens_in"]["used"] == 10
    assert snapshot["tokens_out"]["used"] == 20
    assert snapshot["cost_usd"]["used"] == 0.3
    assert len(TraceWriter.read(tmp_path / "trace.jsonl")) == 1

    with pytest.raises(ValueError):
        budget.charge_llm_usage(5, 5, float("nan"))
    assert budget.snapshot() == snapshot


@pytest.mark.parametrize("read_only", [True, False])
def test_gateway_refuses_late_success(tmp_path: Path, read_only: bool) -> None:
    clock = Clock()
    trace = TraceWriter(tmp_path / "trace.jsonl")

    class LateTool(Spy):
        async def run(self, args: dict[str, object]) -> dict[str, object]:
            clock.now += 2
            return await super().run(args)

    spy = LateTool()
    spy.read_only = read_only
    budget = Budget(
        Settings(max_wall_time_seconds=1), clock=clock, trace=trace, run_id="run"
    )
    gateway = Gateway(trace, {"read_logs": spy}, budget=budget)
    result = asyncio.run(gateway.call(context(), "run", logs()))
    assert result.status == "failed"
    assert result.reason == ("budget_exceeded" if read_only else "outcome_unknown")
    events = TraceWriter.read(tmp_path / "trace.jsonl")
    assert [event.kind for event in events if event.type == "budget_exceeded"] == [
        "wall_time_s"
    ]


@pytest.mark.parametrize("during_backoff", [True, False])
def test_gateway_bounds_inflight_waits(tmp_path: Path, during_backoff: bool) -> None:
    from time import monotonic

    trace = TraceWriter(tmp_path / "trace.jsonl")

    class SlowTool(Spy):
        timeout_s = 5

    spy = SlowTool()
    spy.delay = 0 if during_backoff else 5
    spy.failures = int(during_backoff)
    started = monotonic()
    budget = Budget(
        Settings(max_wall_time_seconds=1),
        clock=lambda: started + (monotonic() - started) * 10,
        trace=trace,
        run_id="run",
    )

    # Sample the accelerated clock in an I/O wait so both clocks reach the deadline.
    async def run() -> str | None:
        gateway = Gateway(trace, {"read_logs": spy}, budget=budget, backoff_s=5)
        return (
            await asyncio.wait_for(gateway.call(context(), "run", logs()), 2)
        ).reason

    assert asyncio.run(run()) == "budget_exceeded"
    assert len(spy.calls) == 1


def test_llm_token_budget_precedes_cost_and_accounts_for_response(
    tmp_path: Path,
) -> None:
    path = tmp_path / "trace.jsonl"
    budget = Budget(
        Settings(max_llm_tokens=10, max_cost_usd=0.1),
        trace=TraceWriter(path),
        run_id="run",
    )
    with pytest.raises(BudgetExceeded, match="llm_tokens"):
        budget.charge_llm_usage(9, 2, 0.2)
    assert budget.snapshot()["llm_tokens"] == {"used": 11, "limit": 10}
    assert budget.snapshot()["cost_usd"]["used"] == 0.2
    assert TraceWriter.read(path)[0].kind == "llm_tokens"
