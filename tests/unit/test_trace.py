import asyncio
import json
from datetime import timedelta
from pathlib import Path

from pytest import MonkeyPatch

from firstresponder.schemas.trace_events import TraceEvent
from firstresponder.trace import TraceWriter


def test_redacts_nested_strings_and_keys(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    path = tmp_path / "trace.jsonl"
    explicit = "example-explicit-value"
    env_values = ["example-env-key", "example-env-token", "example-env-secret"]
    for name, value in zip(
        ("TRACE_TEST_KEY", "TRACE_TEST_TOKEN", "TRACE_TEST_SECRET"), env_values
    ):
        monkeypatch.setenv(name, value)
    shaped = ["gsk_FAKE_test", "AIzaFAKE_test", "sk-FAKE-test"]
    writer = TraceWriter(path, secrets=[explicit])
    event = writer.write(
        "run",
        "observation",
        args={
            explicit: [{"values": [*env_values, *shaped, f"before {explicit} after"]}]
        },
        flags=[shaped[0]],
    )

    assert event.args == {
        "[REDACTED]": [{"values": ["[REDACTED]"] * 6 + ["before [REDACTED] after"]}]
    }
    assert event.flags == ["[REDACTED]"]
    assert TraceWriter.read(path) == [event]
    contents = path.read_text(encoding="utf-8")
    for secret in [explicit, *env_values, *shaped]:
        assert secret not in contents


def test_skips_short_env_secrets_without_corrupting_text(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    monkeypatch.setenv("DEBUG_KEY", "1")
    monkeypatch.setenv("TRACE_EMPTY_TOKEN", "")
    monkeypatch.setenv("TRACE_SHORT_SECRET", "seven77")
    monkeypatch.setenv("TRACE_LONG_SECRET", "eight888")
    path = tmp_path / "trace.jsonl"
    writer = TraceWriter(path, secrets=["abc"])

    event = writer.write(
        "run-1",
        "observation",
        args={"message": "HTTP 201 seven77 eight888 abc"},
    )

    assert event.run_id == "run-1"
    assert TraceWriter.read(path)[0].args == {
        "message": "HTTP 201 seven77 [REDACTED] [REDACTED]"
    }


def test_append_and_resume_sequences_per_run(tmp_path: Path) -> None:
    path = tmp_path / "trace.jsonl"
    writer = TraceWriter(path)
    first = writer.write("a", "incident_started")
    original = path.read_bytes()
    second = writer.write("b", "incident_started")
    third = TraceWriter(path).write("a", "observation")

    assert [first.seq, second.seq, third.seq] == [1, 1, 2]
    assert path.read_bytes().startswith(original)
    assert len(path.read_bytes().splitlines()) == 3
    assert TraceWriter.read(path, run_id="a") == [first, third]
    assert TraceWriter.read(path, run_id="unknown") == []


def test_concurrent_async_tasks_append_fifty_valid_lines(tmp_path: Path) -> None:
    path = tmp_path / "trace.jsonl"
    writer = TraceWriter(path)

    async def record(index: int) -> TraceEvent:
        return await asyncio.to_thread(
            writer.write, "run", "observation", args={"i": index}
        )

    async def run() -> list[TraceEvent]:
        return await asyncio.gather(*(record(index) for index in range(50)))

    events = asyncio.run(run())
    lines = [json.loads(line) for line in path.read_bytes().splitlines()]
    assert len(lines) == len(events) == 50
    assert [line["seq"] for line in lines] == list(range(1, 51))
    assert {line["args"]["i"] for line in lines} == set(range(50))


def test_subscribers_see_persisted_events_despite_callback_failure(
    tmp_path: Path,
) -> None:
    path = tmp_path / "trace.jsonl"
    writer = TraceWriter(path)
    received: list[TraceEvent] = []

    def broken(event: TraceEvent) -> None:
        raise RuntimeError("subscriber failed")

    def receive(event: TraceEvent) -> None:
        assert TraceWriter.read(path)[-1] == event
        received.append(event)

    writer.subscribe(broken)
    writer.subscribe(receive)
    events = [writer.write("run", "observation"), writer.write("run", "run_ended")]
    assert received == events == TraceWriter.read(path)


def test_reconstructs_run_from_file(tmp_path: Path) -> None:
    path = tmp_path / "trace.jsonl"
    writer = TraceWriter(path)
    writer.write("run", "incident_started", state="STARTED", args={"service": "demo"})
    writer.write("run", "observation", args={"error_rate": 0.30})
    writer.write("run", "decision", policy="allow")
    writer.write("run", "approval_granted", args={"approval_id": "approval-1"})
    writer.write("run", "tool_call", tool="rollback", args={"version": "v1"})
    writer.write("run", "tool_result", result_ref="result-1", cost_usd=0.01)
    writer.write("run", "run_ended", state="RESOLVED")

    events = TraceWriter.read(path, "run")
    assert [event.type for event in events] == [
        "incident_started",
        "observation",
        "decision",
        "approval_granted",
        "tool_call",
        "tool_result",
        "run_ended",
    ]
    assert all(event.ts.utcoffset() == timedelta(0) for event in events)
    assert events[1].args == {"error_rate": 0.30}
    assert events[3].args == {"approval_id": "approval-1"}
    assert events[5].result_ref == "result-1"
    assert events[-1].state == "RESOLVED"


def test_read_recovers_complete_events_before_malformed_tail(tmp_path: Path) -> None:
    path = tmp_path / "trace.jsonl"
    event = TraceWriter(path).write("run", "incident_started")
    with path.open("ab") as stream:
        stream.write(b'{"ts":"\xff')
    assert TraceWriter.read(path) == [event]
