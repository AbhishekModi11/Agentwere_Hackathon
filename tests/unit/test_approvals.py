"""Exercise persistent approval decisions and exact gateway dispatch (R4.3)."""

from pathlib import Path

from firstresponder.approvals import ApprovalQueue
from firstresponder.policy import Decision, PolicyResult
from firstresponder.schemas.tool_args import ToolCall
from firstresponder.trace import TraceWriter


def test_grant_is_single_use_and_run_bound(tmp_path: Path) -> None:
    trace = TraceWriter(tmp_path / "events.jsonl")
    queue = ApprovalQueue(tmp_path / "approvals.db", trace)
    call = ToolCall(
        tool="rollback", args={"service": "demo-service", "to_version": "v1"}
    )
    checked = PolicyResult(
        decision=Decision.REQUIRE_APPROVAL, reason="test", risk="high", rule_id="R4.3"
    )
    approval_id = queue.request("run", call, checked)
    assert queue.decide(approval_id, approved=True)
    assert not queue.decide(approval_id, approved=True)
    assert queue.consume("other-run", approval_id) is None
    assert queue.consume("run", approval_id) == call
    assert queue.consume("run", approval_id) is None


def test_deny_and_startup_expiry(tmp_path: Path) -> None:
    trace = TraceWriter(tmp_path / "events.jsonl")
    queue = ApprovalQueue(tmp_path / "approvals.db", trace)
    call = ToolCall(
        tool="rollback", args={"service": "demo-service", "to_version": "v1"}
    )
    checked = PolicyResult(
        decision=Decision.REQUIRE_APPROVAL, reason="test", risk="high", rule_id="R4.3"
    )
    denied = queue.request("run", call, checked)
    pending = queue.request("run", call, checked)
    assert queue.decide(denied, approved=False)
    queue.expire_stale()
    assert queue.status("run", denied) == "denied"
    assert queue.status("run", pending) == "expired"
    assert not queue.decide(pending, approved=True)


def test_routes_only_accept_authenticated_id(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from firstresponder.intake import RunRegistry
    from firstresponder.main import create_app
    from firstresponder.settings import Settings

    async def ignore_incident(*_args: object) -> None:
        return None

    trace = TraceWriter(tmp_path / "events.jsonl")
    queue = ApprovalQueue(tmp_path / "approvals.db", trace)
    settings = Settings(
        control_token="test-control-value", kill_flag_path=tmp_path / "KILL"
    )
    app = create_app(trace, RunRegistry(), ignore_incident, settings, approvals=queue)
    with TestClient(app) as client:
        call = ToolCall(
            tool="rollback", args={"service": "demo-service", "to_version": "v1"}
        )
        checked = PolicyResult(
            decision=Decision.REQUIRE_APPROVAL,
            reason="test",
            risk="high",
            rule_id="R4.3",
        )
        approval_id = queue.request("run", call, checked)
        route = f"/approvals/{approval_id}/approve"
        assert (
            client.post(route, headers={"X-Control-Token": "wrong"}).status_code == 401
        )
        headers = {"X-Control-Token": "test-control-value"}
        assert (
            client.post(route, headers=headers, json={"to_version": "v3"}).status_code
            == 422
        )
        assert client.get("/approvals", headers=headers).json()[0]["args"] == call.args
        assert client.post(route, headers=headers).status_code == 200
        assert client.post(route, headers=headers).status_code == 409
        assert queue.consume("run", approval_id) == call
