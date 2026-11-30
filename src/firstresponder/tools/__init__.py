"""Shared bounded sandbox HTTP transport and tool registration (R4.1, R6.2)."""

from collections.abc import Mapping

import httpx
from pydantic import BaseModel, ValidationError

from firstresponder.gateway import Tool
from firstresponder.killswitch import KillSwitch
from firstresponder.schemas.tool_results import ToolError, ToolErrorCode
from firstresponder.settings import Settings

_MAX_BODY = 8 * 1024
DEMO_SERVICE = "demo-service"


def error_payload(code: ToolErrorCode, *, truncated: bool = False) -> dict[str, object]:
    return ToolError(error=code, truncated=truncated).model_dump(mode="json")


class SandboxTool:
    """Keep requests on the configured local sandbox origin (R4.1)."""

    name: str
    output_model: type[BaseModel]
    read_only: bool = True

    def __init__(
        self, settings: Settings, transport: httpx.AsyncBaseTransport | None
    ) -> None:
        self.base_url = settings.sandbox_base_url
        self.timeout_s = settings.tool_timeout_seconds
        self.transport = transport

    async def get(
        self,
        path: str,
        params: Mapping[str, str | int] | None = None,
    ) -> bytes | dict[str, object]:
        """Read only a bounded identity-encoded response (R6.2)."""
        async with (
            httpx.AsyncClient(
                base_url=self.base_url,
                timeout=self.timeout_s,
                transport=self.transport,
                trust_env=False,
                follow_redirects=False,
                headers={"Accept-Encoding": "identity"},
            ) as client,
            client.stream("GET", path, params=params) as response,
        ):
            if response.status_code == 404:
                return error_payload(ToolErrorCode.NOT_FOUND)
            if response.status_code == 422:
                return {}
            if response.status_code != 200:
                return error_payload(ToolErrorCode.UPSTREAM_UNAVAILABLE)
            if (
                response.headers.get("Content-Encoding", "identity").lower()
                != "identity"
            ):
                return {}
            if response.is_stream_consumed:
                # In-memory transports can supply an already-buffered response.
                if len(response.content) > _MAX_BODY:
                    return error_payload(
                        ToolErrorCode.RESPONSE_TOO_LARGE, truncated=True
                    )
                return response.content
            body = bytearray()
            async for chunk in response.aiter_raw():
                if len(chunk) > _MAX_BODY - len(body):
                    return error_payload(
                        ToolErrorCode.RESPONSE_TOO_LARGE, truncated=True
                    )
                body.extend(chunk)
            return bytes(body)

    async def get_json(
        self,
        path: str,
        params: Mapping[str, str | int] | None = None,
    ) -> dict[str, object]:
        """Use the gateway's malformed-output path for invalid upstream data (R6.2)."""
        body = await self.get(path, params)
        if isinstance(body, dict):
            return body
        try:
            return self.output_model.model_validate_json(body).model_dump(mode="json")
        except ValidationError:
            return {}


def build_tools(
    settings: Settings,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    killswitch: KillSwitch | None = None,
) -> dict[str, Tool]:
    """Register sandbox operations for gateway dispatch (R4.1)."""
    from firstresponder.tools.channel import PostChannel
    from firstresponder.tools.deploys import GetDeployDiff, ListDeploys
    from firstresponder.tools.health import GetCurrentVersion
    from firstresponder.tools.logs import ReadLogs
    from firstresponder.tools.metrics import ReadMetrics

    tools: tuple[Tool, ...] = (
        ReadLogs(settings, transport),
        ReadMetrics(settings, transport),
        ListDeploys(settings, transport),
        GetDeployDiff(settings, transport),
        GetCurrentVersion(settings, transport),
        PostChannel(settings.tool_timeout_seconds),
    )
    registered = {tool.name: tool for tool in tools}
    if killswitch is not None:
        from firstresponder.tools.rollback import Rollback

        registered["rollback"] = Rollback(settings.tool_timeout_seconds, killswitch)
    return registered
