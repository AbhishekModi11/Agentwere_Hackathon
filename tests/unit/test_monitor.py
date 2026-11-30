"""Trace replay and worker-thread delivery for the terminal and browser evidence (R8)."""

import asyncio
import json
from pathlib import Path

import pytest

from firstresponder.main import _read_artifacts
from firstresponder.monitor import LiveTrace
from firstresponder.trace import TraceWriter


def test_stream_replays_history_and_delivers_a_new_event(tmp_path: Path) -> None:
    async def exercise() -> None:
        path = tmp_path / "trace.jsonl"
        trace = TraceWriter(path)
        trace.write("run", "incident_started", state="STARTED")
        monitor = LiveTrace(trace, path)
        stream = monitor.stream()
        try:
            assert await anext(stream) == "retry: 1000\n\n"
            backfill = json.loads((await anext(stream)).removeprefix("data: "))
            assert backfill["seq"] == 1
            await asyncio.to_thread(trace.write, "run", "run_ended", state="RESOLVED")
            live = json.loads(
                (await asyncio.wait_for(anext(stream), 1)).removeprefix("data: ")
            )
            assert live["seq"] == 2 and live["state"] == "RESOLVED"
        finally:
            await stream.aclose()

    asyncio.run(exercise())


def test_report_artifacts_select_the_requested_incident(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    output = tmp_path / "out"
    reports = output / "postmortems"
    reports.mkdir(parents=True)
    assert _read_artifacts("run") == {"postmortem": None, "summary": None}
    (reports / "run.md").write_text("# Recorded postmortem", encoding="utf-8")
    (output / "channel.log").write_text(
        "\n".join(
            (
                json.dumps({"text": "Incident run resolved"}),
                json.dumps({"text": "Incident other escalated"}),
                "{",
            )
        ),
        encoding="ascii",
    )
    assert _read_artifacts("run") == {
        "postmortem": "# Recorded postmortem",
        "summary": "Incident run resolved",
    }
