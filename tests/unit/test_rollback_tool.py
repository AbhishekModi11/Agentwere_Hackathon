"""Exercise the gateway-to-Compose boundary without launching Docker (R3.2)."""

import asyncio
from pathlib import Path
from typing import Any, cast

import pytest

from firstresponder.gateway import Gateway
from firstresponder.killswitch import KillSwitch
from firstresponder.schemas.tool_args import RunContext, ToolCall
from firstresponder.settings import Settings
from firstresponder.tools import build_tools
from firstresponder.tools import rollback as rollback_module
from firstresponder.trace import TraceWriter


@pytest.mark.parametrize(
    ("version", "flags", "exit_code", "status", "reason"),
    [
        ("v1", [], 0, "ok", None),
        ("v1", [], 2, "failed", "outcome_unknown"),
        ("v1", [], -1, "failed", "outcome_unknown"),
        ("v1", ["instruction"], 0, "pending_approval", None),
        ("v1 --invalid", [], 0, "blocked", "policy_denied"),
        ("-v1", [], 0, "blocked", "policy_denied"),
    ],
)
def test_gateway_rollback_command(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    version: str,
    flags: list[str],
    exit_code: int,
    status: str,
    reason: str | None,
) -> None:
    trace = TraceWriter(tmp_path / "trace.jsonl")
    killswitch = KillSwitch(trace, tmp_path / "kill")
    gateway = Gateway(
        trace,
        build_tools(Settings(tool_timeout_seconds=0.1), killswitch=killswitch),
        killswitch=killswitch,
        retries=2,
    )
    commands: list[tuple[str, ...]] = []
    stopped: list[asyncio.subprocess.Process] = []

    class Process:
        returncode: int | None = None

        async def wait(self) -> int:
            if exit_code == -1:
                await asyncio.Event().wait()
            self.returncode = exit_code
            return exit_code

    async def launch(*args: str, **options: Any) -> asyncio.subprocess.Process:
        commands.append(args)
        assert Path(options["cwd"], "docker-compose.yml").is_file()
        assert "DOCKER_HOST" not in options["env"]
        return cast(asyncio.subprocess.Process, Process())

    async def terminate(proc: asyncio.subprocess.Process) -> None:
        stopped.append(proc)
        cast(Process, proc).returncode = -9

    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    monkeypatch.setattr(rollback_module, "_kill_process", terminate)
    monkeypatch.setenv("DOCKER_HOST", "remote-endpoint-for-test")
    context = RunContext(
        service="demo-service",
        sandbox_allowlist=["demo-service"],
        previous_version="v1",
        hypothesis_verified=True,
        open_injection_flags=flags,
    )
    result = asyncio.run(
        gateway.call(
            context,
            "run",
            ToolCall(
                tool="rollback",
                args={
                    "service": "demo-service",
                    "to_version": version,
                },
            ),
        )
    )
    assert (result.status, result.reason) == (status, reason)
    assert len(stopped) == int(exit_code == -1)
    if status in {"ok", "failed"}:
        assert len(commands) == 1
        assert commands[0][6:] == (
            "-p",
            "firstresponder-sandbox",
            "run",
            "--rm",
            "--no-deps",
            "-T",
            "deploy-cli",
            "rollback",
            "v1",
        )
    else:
        assert commands == []
