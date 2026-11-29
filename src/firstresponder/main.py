"""Local FastAPI entry point for sandbox intake (R1)."""

import asyncio
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI

from firstresponder.intake import Intake, Run, RunRegistry
from firstresponder.schemas.alert import Alert
from firstresponder.settings import Settings
from firstresponder.trace import TraceWriter


def create_app(
    trace: TraceWriter,
    registry: RunRegistry,
    on_incident: Callable[[Run, Alert], Awaitable[None]],
    settings: Settings,
) -> FastAPI:
    """Wire the intake routes and manage callback tasks (R1)."""
    intake = Intake(trace, registry, on_incident, settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        tasks = tuple(intake.tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    app = FastAPI(lifespan=lifespan)
    app.add_api_route("/alert", intake.receive, methods=["POST"], status_code=202)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


async def _intake_only(run: Run, alert: Alert) -> None:
    """Complete the standalone intake run before orchestration is available (R1)."""


def create_local_app() -> FastAPI:
    """Build the standalone API used to verify the local webhook (R1)."""
    settings = Settings()
    if settings.alert_webhook_token is None:
        raise RuntimeError("Set ALERT_WEBHOOK_TOKEN before starting intake")
    path = Path(os.getenv("FIRSTRESPONDER_TRACE_PATH", "out/intake.jsonl"))
    trace = TraceWriter(path, secrets=[settings.alert_webhook_token.get_secret_value()])
    return create_app(trace, RunRegistry(), _intake_only, settings)
