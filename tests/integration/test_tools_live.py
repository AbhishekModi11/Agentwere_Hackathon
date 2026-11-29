"""T7 end-to-end checks against the dedicated Compose sandbox."""

import asyncio
import json
import os
import subprocess
import time
from pathlib import Path

import httpx
import pytest
from pydantic import JsonValue
from test_sandbox import ROOT, compose, deploy_cli

from firstresponder.budget import Budget
from firstresponder.gateway import Gateway
from firstresponder.schemas.tool_args import RunContext, ToolCall
from firstresponder.settings import Settings
from firstresponder.tools import build_tools
from firstresponder.trace import TraceWriter


def test_tools_live(tmp_path: Path) -> None:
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

    port = int(os.environ.get("FIRSTRESPONDER_PORT", "8000"))
    url = f"http://127.0.0.1:{port}"
    # Mount the app under test over a local sandbox image so existing images
    # can be reused offline. A fresh sandbox can build its images normally.
    for service in ("demo-service", "deploy-cli"):
        image = subprocess.run(
            ["docker", "image", "inspect", f"firstresponder-sandbox-{service}"],
            capture_output=True,
            timeout=15,
            check=False,
        )
        if image.returncode:
            compose("build", service)
    override = tmp_path / "compose-tools.json"
    override.write_text(
        json.dumps(
            {
                "services": {
                    "demo-service": {
                        "volumes": [
                            {
                                "type": "bind",
                                "source": str(
                                    ROOT / "sandbox" / "demo-service" / "app.py"
                                ),
                                "target": "/app/app.py",
                                "read_only": True,
                            },
                            {
                                "type": "bind",
                                "source": str(
                                    ROOT
                                    / "src"
                                    / "firstresponder"
                                    / "tools"
                                    / "_channel_file.py"
                                ),
                                "target": "/app/_channel_file.py",
                                "read_only": True,
                            },
                        ]
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    loadgen_running = bool(
        compose("ps", "--status", "running", "-q", "loadgen").stdout.strip()
    )
    if loadgen_running:
        compose("pause", "loadgen")
    try:
        compose(
            "-f",
            str(override),
            "up",
            "-d",
            "--no-build",
            "--pull",
            "never",
            "--wait",
            "--wait-timeout",
            "60",
            "demo-service",
        )
        try:
            check_sandbox_validation(override)
            deploy_cli("deploy", "v2")
            with httpx.Client(base_url=url, timeout=2, trust_env=False) as client:
                deadline = time.monotonic() + 10
                while client.get("/health").json()["version"] != "v2":
                    assert time.monotonic() < deadline
                    time.sleep(0.1)
                paths = client.get("/openapi.json").json()["paths"]
                assert {
                    path: set(methods)
                    for path, methods in paths.items()
                    if path.startswith("/ops/")
                } == {
                    "/ops/logs": {"get"},
                    "/ops/deploys": {"get"},
                    "/ops/deploys/{version}/diff": {"get"},
                }
                for path in ("/ops/logs", "/ops/deploys", "/ops/deploys/v2/diff"):
                    for method in ("POST", "PUT", "DELETE"):
                        assert client.request(method, path).status_code == 405

            asyncio.run(check_tools(url, tmp_path))
        finally:
            deploy_cli("rollback", "v1")
    finally:
        if loadgen_running:
            compose("unpause", "loadgen")


async def check_tools(url: str, directory: Path) -> None:
    trace = TraceWriter(directory / "traces")
    # This harness samples three metrics at three traffic levels before reading deploys.
    settings = Settings(_env_file=None, sandbox_base_url=url, max_steps=20)
    gateway = Gateway(
        trace,
        build_tools(settings),
        budget=Budget(settings, trace=trace, run_id="live"),
    )
    context = RunContext(
        service="demo-service",
        sandbox_allowlist=["demo-service"],
        previous_version="v1",
        hypothesis_verified=False,
        open_injection_flags=[],
    )

    async def read(name: str, **args: object) -> dict[str, JsonValue]:
        result = await gateway.call(
            context,
            "live",
            ToolCall(
                tool=name,
                args={"service": "demo-service", **args},
            ),
        )
        assert result.status == "ok"
        assert result.data is not None
        return result.data

    async with httpx.AsyncClient(base_url=url, timeout=2, trust_env=False) as client:
        metrics = ("error_rate", "latency_p95", "request_rate")
        for metric in metrics:
            assert (await read("read_metrics", metric=metric, window_minutes=1))[
                "value"
            ] is None
        for _ in range(19):
            await client.get("/work")
        for metric in metrics:
            assert (await read("read_metrics", metric=metric, window_minutes=1))[
                "value"
            ] is None
        await client.get("/work")
        values = {
            metric: (await read("read_metrics", metric=metric, window_minutes=1))[
                "value"
            ]
            for metric in metrics
        }
        assert 0 < values["error_rate"] < 1
        assert values["latency_p95"] > 0
        assert values["request_rate"] == pytest.approx(20 / 60)
        for _ in range(70):
            await client.get("/work")
        capped = await client.get(
            "/ops/logs", params={"since_minutes": 1, "limit": 500}
        )
        assert capped.status_code == 200
        assert len(capped.content) <= 6 * 1024
        assert capped.json()["truncated"] is True
        assert 0 < len(capped.json()["logs"]) < 90

    logs = await read("read_logs", since_minutes=1, limit=20, level="error")
    assert any(
        line["event"] == "ConfigError" and line["version"] == "v2"
        for line in logs["logs"]
    )
    deploys = await read("list_deploys", limit=2)
    assert {item["version"] for item in deploys["deploys"]} == {"v1", "v2"}
    assert all(
        item["timestamp"] and item["author"] and item["commit_message"]
        for item in deploys["deploys"]
    )
    assert (
        "EXPRESS_SURCHARGE_CENTS"
        in (await read("get_deploy_diff", version="v2"))["diff"]
    )
    assert (await read("get_deploy_diff", version="v9"))["error"] == "not_found"


def check_sandbox_validation(override: Path) -> None:
    """Exercise endpoint validation against temporary local fixture files."""
    script = """
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import app
from _channel_file import append_message

with TemporaryDirectory() as temp:
    app.DATA = Path(temp)
    app.LOG_FILE = app.DATA / "app.log"
    for timestamp, status in (
        ("yesterday", 200),
        ("2026-11-29T12:00:00", 200),
        (datetime.now(UTC).isoformat(), True),
        (datetime.now(UTC).isoformat(), 99),
        (datetime.now(UTC).isoformat(), 600),
    ):
        row = dict(timestamp=timestamp, status=status, event="work", version="v1")
        app.LOG_FILE.write_text(json.dumps(row) + "\\n", encoding="utf-8")
        assert app.ops_logs(1, 5).status_code == 422

    version = "v" * 128
    diff = "\\x00" * 5000
    manifest = app.DATA / "deploys.json"
    manifest.write_text(json.dumps([dict(version=version, diff=diff)]), encoding="utf-8")
    response = app.ops_deploy_diff(version)
    payload = json.loads(response.body)
    assert response.status_code == 200 and len(response.body) <= app.OPS_RESPONSE_BYTES
    assert payload["truncated"] and 0 < len(payload["diff"]) < len(diff)
    assert diff.startswith(payload["diff"])

    oversized = "v" * 10000
    manifest.write_text(json.dumps([dict(version=oversized, diff="x")]), encoding="utf-8")
    response = app.ops_deploy_diff(oversized)
    assert len(response.body) <= app.OPS_RESPONSE_BYTES
    assert response.status_code != 200

    out = app.DATA / "out"
    path = out / "channel.log"
    assert append_message(out, b"first\\n")
    assert path.read_bytes() == b"first\\n"
    path.unlink()
    outside = app.DATA / "outside.log"
    outside.write_bytes(b"untouched")
    path.symlink_to(outside)
    assert not append_message(out, b"no")
    path.unlink()
    path.hardlink_to(outside)
    assert not append_message(out, b"no")
    assert outside.read_bytes() == b"untouched"
    path.unlink()

    detached = app.DATA / "detached"
    real_open = os.open

    def swap_directory(name, flags, mode=0o777, *, dir_fd=None):
        if name == "channel.log":
            out.rename(detached)
            out.mkdir()
        return real_open(name, flags, mode, dir_fd=dir_fd)

    with patch.object(os, "open", swap_directory), patch.object(
        os, "supports_dir_fd", os.supports_dir_fd | {swap_directory}
    ):
        assert not append_message(out, b"no")
    assert not path.exists()
    assert (detached / "channel.log").read_bytes() == b""

    path.write_bytes(b"original")
    moved = app.DATA / "moved.log"

    def swap_file(name, flags, mode=0o777, *, dir_fd=None):
        fd = real_open(name, flags, mode, dir_fd=dir_fd)
        if name == "channel.log":
            path.rename(moved)
            path.symlink_to(outside)
        return fd

    with patch.object(os, "open", swap_file), patch.object(
        os, "supports_dir_fd", os.supports_dir_fd | {swap_file}
    ):
        assert not append_message(out, b"no")
    assert moved.read_bytes() == b"original"
    assert outside.read_bytes() == b"untouched"
"""
    compose(
        "-f",
        str(override),
        "run",
        "--no-deps",
        "--rm",
        "-T",
        "--entrypoint",
        "python",
        "demo-service",
        "-c",
        script,
    )
