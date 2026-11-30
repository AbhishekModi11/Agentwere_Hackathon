"""Local FastAPI entry point for sandbox intake (R1)."""

import asyncio
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from hmac import compare_digest
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request

from firstresponder.budget import Budget
from firstresponder.gateway import Gateway
from firstresponder.intake import Intake, Run, RunRegistry
from firstresponder.killswitch import KillSwitch
from firstresponder.llm.groq_client import GroqClient
from firstresponder.orchestrator import Orchestrator
from firstresponder.schemas.alert import Alert
from firstresponder.settings import Settings
from firstresponder.tools import build_tools
from firstresponder.trace import TraceWriter


def create_app(
    trace: TraceWriter,
    registry: RunRegistry,
    on_incident: Callable[[Run, Alert], Awaitable[None]],
    settings: Settings,
    *,
    killswitch: KillSwitch | None = None,
) -> FastAPI:
    """Wire the intake routes and manage callback tasks (R1)."""
    killswitch = (
        killswitch
        if killswitch is not None
        else KillSwitch(trace, settings.kill_flag_path)
    )
    intake = Intake(trace, registry, on_incident, settings, killswitch)
    control_secret = settings.control_token
    control_token = (
        control_secret.get_secret_value().encode() if control_secret else b""
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await killswitch.start_watcher()
        try:
            yield
        finally:
            await killswitch.stop_watcher()
            tasks = tuple(intake.tasks)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    app = FastAPI(lifespan=lifespan)
    app.state.killswitch = killswitch
    app.add_api_route("/alert", intake.receive, methods=["POST"], status_code=202)

    async def require_control_token(request: Request) -> None:
        if not control_token:
            raise HTTPException(503, "Control token is not configured")
        supplied = request.headers.get("X-Control-Token", "").encode()
        if not compare_digest(supplied, control_token):
            raise HTTPException(401, "Unauthorized")

    @app.get("/kill/status")
    async def kill_status() -> dict[str, bool | str | None]:
        since = killswitch.since
        return {
            "engaged": since is not None,
            "since": since.isoformat() if since else None,
        }

    @app.post("/kill", dependencies=[Depends(require_control_token)])
    async def kill() -> dict[str, bool | str | None]:
        try:
            await killswitch.trigger("api")
        except (OSError, RuntimeError, TimeoutError) as exc:
            raise HTTPException(503, "Shutdown could not be confirmed") from exc
        return await kill_status()

    @app.post("/kill/reset", dependencies=[Depends(require_control_token)])
    async def kill_reset() -> dict[str, bool | str | None]:
        try:
            killswitch.reset("api")
        except RuntimeError as exc:
            raise HTTPException(409, "Shutdown is still pending") from exc
        except OSError as exc:
            raise HTTPException(503, "Reset could not be completed") from exc
        return await kill_status()

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


async def _intake_only(run: Run, alert: Alert) -> None:
    """Complete the standalone intake run before orchestration is available (R1)."""


def _local_trace(settings: Settings) -> TraceWriter:
    """Build the standalone API used to verify the local webhook (R1)."""
    settings = Settings()
    if settings.alert_webhook_token is None:
        raise RuntimeError("Set ALERT_WEBHOOK_TOKEN before starting intake")
    path = Path(os.getenv("FIRSTRESPONDER_TRACE_PATH", "out/intake.jsonl"))
    secrets = [settings.alert_webhook_token.get_secret_value()]
    if settings.control_token:
        secrets.append(settings.control_token.get_secret_value())
    if settings.groq_api_key:
        secrets.append(settings.groq_api_key.get_secret_value())
    return TraceWriter(path, secrets=secrets)


def create_local_app() -> FastAPI:
    """Build the standalone API used to verify the local webhook (R1)."""
    settings = Settings()
    trace = _local_trace(settings)
    return create_app(trace, RunRegistry(), _intake_only, settings)


def create_agent_app() -> FastAPI:
    """Wire host intake to the gateway-backed incident runner (R1, R2, R3)."""
    settings = Settings()
    trace = _local_trace(settings)
    killswitch = KillSwitch(trace, settings.kill_flag_path)
    tools = build_tools(settings, killswitch=killswitch)

    def gateway_for(budget: Budget) -> Gateway:
        return Gateway(trace, tools, budget=budget, killswitch=killswitch)

    agent = Orchestrator(
        settings,
        trace,
        killswitch,
        GroqClient(settings, trace),
        gateway_for,
    )
    return create_app(trace, RunRegistry(), agent, settings, killswitch=killswitch)
