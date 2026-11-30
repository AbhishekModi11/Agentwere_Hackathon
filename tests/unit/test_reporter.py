"""Verify postmortems can be reconstructed using only the JSONL trace (R9, R10)."""

import asyncio
from pathlib import Path

import pytest

from firstresponder.gateway import Gateway
from firstresponder.killswitch import KillSwitch, write_kill_flag
from firstresponder.reporter import Reporter
from firstresponder.schemas.tool_args import RunContext
from firstresponder.tools.channel import PostChannel
from firstresponder.trace import TraceWriter


@pytest.mark.parametrize("outcome", ["RESOLVED", "ESCALATED", "KILLED", "FAILED"])
def test_trace_only_postmortem(tmp_path: Path, outcome: str) -> None:
    source = tmp_path / "trace.jsonl"
    trace = TraceWriter(source)
    trace.write(
        "run",
        "observation",
        reason="hypothesis_verified",
        args={
            "version": "v2",
            "evidence_ids": ["logs-1", "metrics-1"],
        },
    )
    trace.write("run", "approval_granted", tool="rollback", approval_id="id")
    trace.write("run", "tool_call", tool="rollback", args={"to_version": "v1"})
    trace.write("run", "tool_result", tool="rollback", status="ok")
    trace.write(
        "run",
        "llm_usage",
        args={
            "tokens_in": 300,
            "tokens_out": 12,
            "total_tokens": 312,
        },
        cost_usd=0.01,
    )
    trace.write(
        "run",
        "injection_suspected",
        tool="read_logs",
        flags=["injection_suspected"],
        excerpt="hostile excerpt containing ```",
    )
    trace.write("run", "run_ended", state=outcome, reason="test_reason")
    reporter = Reporter(source, tmp_path / "postmortems", trace)
    report = reporter.reconstruct("run")
    report_path = reporter.write("run", report)
    content = report_path.read_text(encoding="utf-8")
    for text in (
        outcome,
        r"test\_reason",
        "logs-1",
        "metrics-1",
        "v1",
        "Human approval",
        "300 input",
        "12 output",
        "312 total",
        "0.010000",
        "Open questions",
        r"injection\_suspected",
        "````text",
        "hostile excerpt containing ```",
    ):
        assert text in content
    assert 3 <= len(report.summary.splitlines()) <= 5
    assert "hostile excerpt" not in report.summary


@pytest.mark.parametrize("mode", ["kill", "failure", "success"])
def test_summary_preserves_final_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    source = tmp_path / "trace.jsonl"
    trace = TraceWriter(source)
    flag = tmp_path / "KILL"
    kill = KillSwitch(trace, flag)
    state = "KILLED" if mode == "kill" else "FAILED"
    trace.write("run", "run_ended", state=state)
    if mode == "kill":
        write_kill_flag(flag)
    reporter = Reporter(source, tmp_path / "postmortems", trace)
    context = RunContext(
        service="demo-service",
        sandbox_allowlist=["demo-service"],
        previous_version="unknown",
        hypothesis_verified=False,
        open_injection_flags=[],
    )
    monkeypatch.chdir(tmp_path)
    tools = {"post_channel": PostChannel(1)} if mode != "failure" else {}
    gateway = Gateway(trace, tools, killswitch=kill)
    asyncio.run(reporter.finish("run", gateway, context, kill))
    assert (tmp_path / "postmortems" / "run.md").exists()
    events = trace.read(source, "run")
    assert events[0].state == state
    channel_path = tmp_path / "out" / "channel.log"
    if mode == "kill":
        assert [event.type for event in events] == ["run_ended", "summary_skipped"]
        assert events[-1].reason == "kill_switch_engaged"
        assert not channel_path.exists()
    elif mode == "failure":
        assert events[-1].type == "report_channel_failed"
    else:
        import json

        [line] = channel_path.read_text(encoding="utf-8").splitlines()
        assert 3 <= len(json.loads(line)["text"].splitlines()) <= 5
        assert events[-1].type == "tool_result" and events[-1].status == "ok"
