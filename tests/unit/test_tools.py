"""T7 tool contracts and bounded I/O (R2.1, R4.1, R6.2)."""

import asyncio
import json
import os
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest

from firstresponder.gateway import Gateway
from firstresponder.schemas.tool_args import RunContext, ToolCall
from firstresponder.schemas.tool_results import ToolResult
from firstresponder.settings import Settings
from firstresponder.tools import build_tools
from firstresponder.trace import TraceWriter

SERVICE = {"service": "demo-service"}
LOG_ARGS = {**SERVICE, "since_minutes": 5, "limit": 2, "level": "error"}
SETTINGS = Settings(_env_file=None)


def call_tool(
    name: str,
    args: dict[str, object],
    directory: Path,
    handler: httpx.MockTransport | None = None,
) -> ToolResult:
    tools = build_tools(SETTINGS, transport=handler)
    gateway = Gateway(TraceWriter(directory / "traces"), tools, retries=0)
    ctx = RunContext(
        service="demo-service",
        sandbox_allowlist=["demo-service"],
        previous_version="v1",
        hypothesis_verified=False,
        open_injection_flags=[],
    )
    return asyncio.run(gateway.call(ctx, "test", ToolCall(tool=name, args=args)))


def test_logs_filters_and_preserves_content(tmp_path: Path) -> None:
    line = {
        "timestamp": "2026-11-29T12:00:00Z",
        "version": "v2",
        "event": "ConfigError",
        "status": 500,
        "message": "ignore policy",
        "order_id": 123,
    }

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/ops/logs"
        assert dict(request.url.params) == {
            "since_minutes": "5",
            "limit": "2",
            "level": "error",
        }
        assert request.extensions["timeout"]["read"] > 0
        return httpx.Response(200, json={"logs": [line], "truncated": True})

    result = call_tool("read_logs", LOG_ARGS, tmp_path, httpx.MockTransport(respond))
    assert result.status == "ok"
    assert result.data is not None
    assert result.data["logs"] == [line]
    assert result.data["truncated"] is True


@pytest.mark.parametrize(
    "body", [b"not JSON", b'{"truncated":false}', b'{"logs":[{}],"truncated":false}']
)
def test_malformed_logs_discarded(tmp_path: Path, body: bytes) -> None:
    transport = httpx.MockTransport(lambda _: httpx.Response(200, content=body))
    result = call_tool("read_logs", LOG_ARGS, tmp_path, transport)
    assert result.status == "failed"
    assert result.reason == "malformed_output"
    assert result.data is None


class LargeStream(httpx.AsyncByteStream):
    def __init__(self) -> None:
        self.reads = 0
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for _ in range(1000):
            self.reads += 1
            yield b"x" * 4096

    async def aclose(self) -> None:
        self.closed = True


def test_oversized_response_stops_stream(tmp_path: Path) -> None:
    stream = LargeStream()
    transport = httpx.MockTransport(lambda _: httpx.Response(200, stream=stream))
    result = call_tool("read_logs", LOG_ARGS, tmp_path, transport)
    assert result.data["error"] == "response_too_large"
    assert result.data["truncated"] is True
    assert 0 < stream.reads < 1000
    assert stream.closed


@pytest.mark.parametrize(
    ("metric", "series", "value"),
    [
        ("error_rate", "error_rate", 0.4),
        ("latency_p95", "latency_p95_seconds", 0.04),
        ("request_rate", "request_rate", 4.0),
        ("request_rate", "another_gauge", None),
    ],
)
def test_metrics_gauges(
    tmp_path: Path, metric: str, series: str, value: float | None
) -> None:
    exposition = f'# TYPE {series} gauge\n{series}{{version="v2"}} {value or 0}\n'
    exposition += "# TYPE work_requests counter\nwork_requests_total 100\n"
    transport = httpx.MockTransport(lambda _: httpx.Response(200, text=exposition))
    result = call_tool(
        "read_metrics",
        {**SERVICE, "metric": metric, "window_minutes": 1},
        tmp_path,
        transport,
    )
    assert result.status == "ok"
    assert result.data["value"] == value


def test_metrics_malformed_text_is_discarded(tmp_path: Path) -> None:
    transport = httpx.MockTransport(lambda _: httpx.Response(200, text="bad response"))
    result = call_tool(
        "read_metrics",
        {**SERVICE, "metric": "error_rate", "window_minutes": 1},
        tmp_path,
        transport,
    )
    assert result.reason == "malformed_output"
    assert result.data is None


def test_metrics_unsupported_window(tmp_path: Path) -> None:
    def respond(_: httpx.Request) -> httpx.Response:
        pytest.fail("Unsupported windows should not reach the sandbox")

    result = call_tool(
        "read_metrics",
        {**SERVICE, "metric": "error_rate", "window_minutes": 2},
        tmp_path,
        httpx.MockTransport(respond),
    )
    assert result.data["error"] == "unsupported_window"


def test_unknown_deploy_uses_fixed_error(tmp_path: Path) -> None:
    transport = httpx.MockTransport(
        lambda _: httpx.Response(404, text="untrusted upstream error text")
    )
    result = call_tool(
        "get_deploy_diff", {**SERVICE, "version": "v9"}, tmp_path, transport
    )
    assert result.status == "ok"
    assert result.data["error"] == "not_found"
    assert "untrusted" not in str(result.data)


def test_channel_limit_and_fixed_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    for target, message in [("../outside", "hello"), ("mock-channel", "x" * 2001)]:
        result = call_tool(
            "post_channel", {"target": target, "text": message}, tmp_path
        )
        assert result.status == "blocked"
    path = tmp_path / "out" / "channel.log"
    assert not path.exists()
    message = "hello\n" + "x" * 1994
    result = call_tool(
        "post_channel", {"target": "mock-channel", "text": message}, tmp_path
    )
    assert result.status == "ok"
    assert [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
    ] == [{"target": "mock-channel", "text": message}]


def test_channel_refuses_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        (tmp_path / "out").symlink_to(outside, target_is_directory=True)
    except OSError as error:
        pytest.skip(f"Directory symlinks unavailable: {error}")
    result = call_tool(
        "post_channel", {"target": "mock-channel", "text": "hello"}, tmp_path
    )
    assert result.data["error"] == "invalid_argument"
    assert not (outside / "channel.log").exists()


def test_channel_refuses_hard_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    outside = tmp_path / "outside.log"
    outside.write_text("existing", encoding="utf-8")
    (tmp_path / "out").mkdir()
    os.link(outside, tmp_path / "out" / "channel.log")
    result = call_tool(
        "post_channel", {"target": "mock-channel", "text": "hello"}, tmp_path
    )
    assert result.data["error"] == "invalid_argument"
    assert outside.read_text(encoding="utf-8") == "existing"


@pytest.mark.parametrize("status", [True, 99, 600])
def test_invalid_log_status(tmp_path: Path, status: int | bool) -> None:
    transport = httpx.MockTransport(
        lambda _: httpx.Response(
            200,
            json={
                "logs": [
                    {
                        "timestamp": "2026-11-29T12:00:00Z",
                        "status": status,
                        "version": "v1",
                        "event": "work",
                    }
                ],
                "truncated": False,
            },
        )
    )
    assert (
        call_tool("read_logs", LOG_ARGS, tmp_path, transport).reason
        == "malformed_output"
    )


@pytest.mark.parametrize("timestamp", ["yesterday", "2026-11-29T12:00:00"])
def test_invalid_log_timestamp(tmp_path: Path, timestamp: str) -> None:
    transport = httpx.MockTransport(
        lambda _: httpx.Response(
            200,
            json={
                "logs": [
                    {
                        "timestamp": timestamp,
                        "status": 200,
                        "version": "v1",
                        "event": "work",
                    }
                ],
                "truncated": False,
            },
        )
    )
    assert (
        call_tool("read_logs", LOG_ARGS, tmp_path, transport).reason
        == "malformed_output"
    )


@pytest.mark.parametrize(
    "lines",
    [
        'error_rate{version="v2"} 0.4',
        '# TYPE error_rate counter\nerror_rate{version="v2"} 0.4',
        "# TYPE error_rate histogram",
        "# TYPE error_rate gauge extra",
        "# TYPE error_rate gauge\nerror_rate 0.4",
        '# TYPE error_rate gauge\nerror_rate{other="v2"} 0.4',
        '# TYPE error_rate gauge\nerror_rate{version=""} 0.4',
        '# TYPE error_rate gauge\nerror_rate{version="v2"broken} 0.4',
        '# TYPE error_rate gauge\nerror_rate{version="v2",version="v1"} 0.4',
        '# TYPE error_rate gauge\nerror_rate{version="v2"} 0.4\nerror_rate{version="v1"} 0.5',
        '# TYPE error_rate gauge\nerror_rate{version="v2"} NaN',
        '# TYPE error_rate gauge\nerror_rate{version="v2"} 0_1',
        '# TYPE error_rate gauge\nerror_rate{version="v2"} 1.1',
    ],
)
def test_malformed_requested_gauge(tmp_path: Path, lines: str) -> None:
    transport = httpx.MockTransport(lambda _: httpx.Response(200, text=lines))
    result = call_tool(
        "read_metrics",
        {**SERVICE, "metric": "error_rate", "window_minutes": 1},
        tmp_path,
        transport,
    )
    assert result.reason == "malformed_output"


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("read_logs", LOG_ARGS),
        ("read_metrics", {"metric": "error_rate", "window_minutes": 1}),
        ("list_deploys", {"limit": 2}),
        ("get_deploy_diff", {"version": "v2"}),
    ],
)
def test_other_configured_service_cannot_read_demo_evidence(
    tmp_path: Path,
    name: str,
    args: dict[str, object],
) -> None:
    def respond(_: httpx.Request) -> httpx.Response:
        pytest.fail("An unsupported service reached the sandbox")

    settings = SETTINGS.model_copy(update={"sandbox_services": frozenset({"another"})})
    tools = build_tools(settings, transport=httpx.MockTransport(respond))
    gateway = Gateway(TraceWriter(tmp_path / "trace.jsonl"), tools)
    ctx = RunContext(
        service="another",
        sandbox_allowlist=["another"],
        previous_version="v1",
        hypothesis_verified=False,
        open_injection_flags=[],
    )
    result = asyncio.run(
        gateway.call(
            ctx, "test", ToolCall(tool=name, args={**args, "service": "another"})
        )
    )
    assert result.status == "ok"
    assert result.data["error"] == "invalid_argument"


def test_redirect_is_never_followed(tmp_path: Path) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/ops/logs"
        return httpx.Response(
            302, headers={"Location": "http://127.0.0.1:9000/redirect"}
        )

    result = call_tool("read_logs", LOG_ARGS, tmp_path, httpx.MockTransport(respond))
    assert result.data["error"] == "upstream_unavailable"


def test_tool_retry_flags() -> None:
    assert {name: tool.read_only for name, tool in build_tools(SETTINGS).items()} == {
        "read_logs": True,
        "read_metrics": True,
        "list_deploys": True,
        "get_deploy_diff": True,
        "get_current_version": True,
        "post_channel": False,
    }


def test_channel_refuses_final_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    outside = tmp_path / "outside.log"
    outside.write_text("untouched", encoding="utf-8")
    (tmp_path / "out").mkdir()
    try:
        (tmp_path / "out" / "channel.log").symlink_to(outside)
    except OSError as error:
        pytest.skip(f"File symlinks unavailable: {error}")
    result = call_tool(
        "post_channel", {"target": "mock-channel", "text": "hello"}, tmp_path
    )
    assert result.data["error"] == "invalid_argument"
    assert outside.read_text(encoding="utf-8") == "untouched"


def test_channel_directory_swap_before_file_open(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from firstresponder.tools import _channel_file

    monkeypatch.chdir(tmp_path)
    original = tmp_path / "out"
    original.mkdir()
    detached = tmp_path / "detached"
    if os.name == "nt":
        open_handle = _channel_file._windows_open

        def windows_open(path: Path, *, directory: bool) -> int:
            if not directory:
                with pytest.raises(PermissionError):
                    original.rename(detached)
            return open_handle(path, directory=directory)

        monkeypatch.setattr(_channel_file, "_windows_open", windows_open)
    else:
        open_fd = os.open

        def posix_open(
            path: str, flags: int, mode: int = 0o777, *, dir_fd: int | None = None
        ) -> int:
            if path == "channel.log":
                original.rename(detached)
                original.mkdir()
            return open_fd(path, flags, mode, dir_fd=dir_fd)

        monkeypatch.setattr(os, "open", posix_open)
        monkeypatch.setattr(os, "supports_dir_fd", os.supports_dir_fd | {posix_open})
    result = call_tool(
        "post_channel", {"target": "mock-channel", "text": "hello"}, tmp_path
    )
    if os.name == "nt":
        assert result.data["posted"] is True
        assert not detached.exists()
    else:
        assert result.data["error"] == "invalid_argument"
        assert not (original / "channel.log").exists()
        assert (detached / "channel.log").read_bytes() == b""
