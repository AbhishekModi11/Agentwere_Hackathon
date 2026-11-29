"""Verify that the live sandbox alerter reaches the host intake (R1.1)."""

import asyncio
import secrets
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
import uvicorn
from test_sandbox import compose, deploy_cli

from firstresponder.main import create_local_app
from firstresponder.trace import TraceWriter

ROOT = Path(__file__).resolve().parents[2]


def test_live_alerter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    try:
        docker = subprocess.run(
            ["docker", "info", "--format", "{{.ServerVersion}}"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        pytest.skip(f"Docker unavailable: {error}")
    if docker.returncode:
        pytest.skip(f"Docker unavailable: {docker.stderr.strip()}")

    path = tmp_path / "intake.jsonl"
    monkeypatch.setenv("ALERT_WEBHOOK_TOKEN", secrets.token_urlsafe())
    monkeypatch.setenv("FIRSTRESPONDER_TRACE_PATH", str(path))
    monkeypatch.setenv("FIRSTRESPONDER_PORT", "8000")
    monkeypatch.setenv("METRICS_URL", "http://127.0.0.1:8000/metrics")
    monkeypatch.setenv("INTAKE_URL", "http://127.0.0.1:8080/alert")
    monkeypatch.setenv("ALERTER_THRESHOLD", "0.25")
    monkeypatch.setenv("ALERTER_COOLDOWN_SECONDS", "60")

    async def scenario() -> None:
        server = uvicorn.Server(
            uvicorn.Config(create_local_app(), host="127.0.0.1", port=8080)
        )
        serving = asyncio.create_task(server.serve())
        alerter: asyncio.subprocess.Process | None = None
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if serving.done():
                        await serving
                        pytest.fail("Loopback intake did not start")
                    await asyncio.sleep(0.05)
            async with httpx.AsyncClient(timeout=2, trust_env=False) as client:
                async with asyncio.timeout(20):
                    while (
                        'error_rate{version="v1"}'
                        not in (await client.get("http://127.0.0.1:8000/metrics")).text
                    ):
                        await asyncio.sleep(0.25)
            alerter = await asyncio.create_subprocess_exec(
                sys.executable,
                str(ROOT / "sandbox/alerter/alerter.py"),
                cwd=ROOT,
            )
            await asyncio.sleep(7)
            assert alerter.returncode is None
            assert TraceWriter.read(path) == []
            await asyncio.to_thread(deploy_cli, "deploy", "v2")
            async with asyncio.timeout(30):
                while not TraceWriter.read(path):
                    assert alerter.returncode is None
                    await asyncio.sleep(0.25)
            await asyncio.sleep(7)
            [event] = TraceWriter.read(path)
            assert event.type == "incident_started"
            assert event.args is not None
            assert event.args["source"] == "alerter"
        finally:
            if alerter is not None and alerter.returncode is None:
                alerter.terminate()
                await asyncio.wait_for(alerter.wait(), 5)
            server.should_exit = True
            if not serving.done():
                await serving

    compose(
        "up",
        "-d",
        "--build",
        "--wait",
        "--wait-timeout",
        "60",
        "demo-service",
        "loadgen",
    )
    compose("build", "deploy-cli")
    try:
        deploy_cli("rollback", "v1")
        asyncio.run(scenario())
    finally:
        deploy_cli("rollback", "v1")
