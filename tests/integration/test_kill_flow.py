import asyncio
import secrets
from pathlib import Path
from time import monotonic

import httpx
import pytest
from pydantic import BaseModel

from firstresponder.gateway import Gateway
from firstresponder.intake import RunRegistry
from firstresponder.main import create_app
from firstresponder.schemas.tool_args import RunContext, ToolCall
from firstresponder.settings import Settings
from firstresponder.trace import TraceWriter


class Output(BaseModel):
    count: int


class Spy:
    name = "read_logs"
    read_only = True
    timeout_s = 40
    output_model = Output

    def __init__(self, mode: str) -> None:
        self.mode = mode
        self.calls = 0
        self.entered = asyncio.Event()
        self.exited = asyncio.Event()

    async def run(self, args: dict[str, object]) -> dict[str, int]:
        self.calls += 1
        self.entered.set()
        if self.mode == "retry":
            raise OSError("retry")
        try:
            await asyncio.sleep(30)
        finally:
            self.exited.set()
        return {"count": 1}


@pytest.mark.parametrize("mode", ["slow", "retry", "approval"])
def test_kill_flow(tmp_path: Path, mode: str) -> None:
    async def scenario() -> None:
        trace_path = tmp_path / "trace"
        trace = TraceWriter(trace_path)
        token = secrets.token_urlsafe()
        alert_token = secrets.token_urlsafe()
        settings = Settings(
            control_token=token,
            alert_webhook_token=alert_token,
            kill_flag_path=tmp_path / "KILL",
        )
        spy = Spy(mode)
        retrying = asyncio.Event()
        pending = asyncio.Event()
        context = RunContext(
            service="demo-service",
            sandbox_allowlist=["demo-service"],
            previous_version="v1",
            hypothesis_verified=True,
            open_injection_flags=[],
        )
        call = ToolCall(
            tool="read_logs",
            args={"service": "demo-service", "since_minutes": 1, "limit": 1},
        )

        class ApprovalQueue:
            def request(self, *_: object) -> str:
                return "approval-pending"

        def observe(event: object) -> None:
            if getattr(event, "type", None) == "tool_retry":
                retrying.set()

        trace.subscribe(observe)

        async def incident(run: object, alert: object) -> None:
            if mode == "approval":
                result = await gateway.call(context, run.run_id, proposal)
                assert result.status == "pending_approval"
                pending.set()
                await asyncio.Event().wait()
            else:
                await gateway.call(context, run.run_id, call)

        registry = RunRegistry()
        app = create_app(trace, registry, incident, settings)
        switch = app.state.killswitch
        if mode == "approval":
            spy.name = "restart"
        proposal = ToolCall(tool="restart", args={"service": "demo-service"})
        gateway = Gateway(
            trace,
            {spy.name: spy},
            killswitch=switch,
            backoff_s=30,
            approvals=ApprovalQueue(),
        )
        alert_headers = {"X-Alert-Token": alert_token}
        headers = {"X-Control-Token": token}
        payload = {
            "service": "demo-service",
            "metric": "error_rate",
            "value": 0.4,
            "threshold": 0.25,
            "window_seconds": 6,
            "fired_at": "2026-11-28T00:00:00Z",
            "source": "alerter",
        }
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client,
        ):
            assert (await client.get("/kill/status")).json() == {
                "engaged": False,
                "since": None,
            }
            for url in ("/kill", "/kill/reset"):
                for wrong in ({}, {"X-Control-Token": secrets.token_urlsafe()}):
                    assert (await client.post(url, headers=wrong)).status_code == 401
            assert not switch.is_engaged()
            response = await client.post("/alert", json=payload, headers=alert_headers)
            assert response.status_code == 202
            run_id = response.json()["run_id"]
            ready = {"slow": spy.entered, "retry": retrying, "approval": pending}[mode]
            await asyncio.wait_for(ready.wait(), 2)
            started = monotonic()
            assert (await client.post("/kill", headers=headers)).status_code == 200
            async with asyncio.timeout(2):
                while await registry.active("demo-service"):
                    await asyncio.sleep(0.01)
            elapsed = monotonic() - started
            assert elapsed < 2
            print(f"{mode} work cancelled in {elapsed:.3f}s")
            assert spy.exited.is_set() == (mode == "slow")
            assert switch.was_killed(run_id) and not switch.accepting_runs()
            status = (await client.get("/kill/status")).json()
            assert status["engaged"] and status["since"]
            assert (await client.post("/kill", headers=headers)).status_code == 200
            assert (await client.post("/kill/reset")).status_code == 401
            rejected = await client.post("/alert", json=payload, headers=alert_headers)
            assert rejected.status_code == 503
            assert (await gateway.call(context, "blocked", call)).status == "killed"
            assert spy.calls == (0 if mode == "approval" else 1)
            assert (
                await client.post("/kill/reset", headers=headers)
            ).status_code == 200
            assert (
                await client.post("/alert", json=payload, headers=alert_headers)
            ).status_code == 202

        events = TraceWriter.read(trace_path)
        assert (
            sum(event.type == "killed" and event.tool is None for event in events) == 1
        )
        assert any(
            event.type == "alert_rejected"
            and event.args
            == {
                "reason": "kill_switch_engaged",
            }
            for event in events
        )
        assert token not in trace_path.read_text()

    asyncio.run(scenario())


@pytest.mark.parametrize("token", [None, ""])
def test_control_routes_fail_closed(tmp_path: Path, token: str | None) -> None:
    async def incident(*_: object) -> None:
        pytest.fail("unexpected incident")

    async def scenario() -> None:
        flag = tmp_path / "KILL"
        app = create_app(
            TraceWriter(tmp_path / "trace"),
            RunRegistry(),
            incident,
            Settings(control_token=token, kill_flag_path=flag),
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            headers = {"X-Control-Token": secrets.token_urlsafe()}
            assert (await client.post("/kill", headers=headers)).status_code == 503
            assert not flag.exists()
            flag.touch()
            assert (
                await client.post("/kill/reset", headers=headers)
            ).status_code == 503
            assert flag.exists()

    asyncio.run(scenario())


def test_cli_offline_flag_and_reset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    from firstresponder import cli

    flag = tmp_path / "cli path" / "KILL"
    token = secrets.token_urlsafe()
    monkeypatch.setenv("KILL_FLAG_PATH", str(flag))
    monkeypatch.setenv("CONTROL_TOKEN", token)

    def unavailable(*args: object, **kwargs: object) -> httpx.Response:
        raise httpx.ConnectError(token)

    monkeypatch.setattr(httpx.Client, "post", unavailable)
    runner = CliRunner()
    kill = runner.invoke(cli.app, ["kill"])
    assert kill.exit_code == 0
    assert flag.exists()
    assert token not in kill.output

    reset = runner.invoke(cli.app, ["kill-reset"])
    assert reset.exit_code == 1
    assert flag.exists()
    assert "stop the process" in reset.output.lower()
    assert "delete the flag" in reset.output.lower()
    assert "restart" in reset.output.lower()
    assert token not in reset.output
