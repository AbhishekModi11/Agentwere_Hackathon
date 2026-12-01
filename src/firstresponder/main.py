"""Local FastAPI entry point for sandbox intake (R1)."""

import asyncio
import json
import os
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from hmac import compare_digest
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from firstresponder.approvals import Approval, ApprovalQueue
from firstresponder.budget import Budget
from firstresponder.gateway import Gateway
from firstresponder.intake import Intake, Run, RunRegistry
from firstresponder.killswitch import KillSwitch
from firstresponder.llm.groq_client import GroqClient
from firstresponder.monitor import LiveTrace
from firstresponder.orchestrator import Orchestrator
from firstresponder.reporter import Reporter
from firstresponder.schemas.alert import Alert
from firstresponder.schemas.tool_args import RunContext
from firstresponder.schemas.trace_events import TraceEvent
from firstresponder.settings import Settings
from firstresponder.tools import DEMO_SERVICE, build_tools
from firstresponder.trace import TraceWriter


def create_app(
    trace: TraceWriter,
    registry: RunRegistry,
    on_incident: Callable[[Run, Alert], Awaitable[None]],
    settings: Settings,
    *,
    killswitch: KillSwitch | None = None,
    approvals: ApprovalQueue | None = None,
    on_run_ended: Callable[[str], Awaitable[None]] | None = None,
    trace_path: Path | None = None,
    postmortem_directory: Path = Path("out/postmortems"),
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
    reports: set[asyncio.Task[None]] = set()

    async def finish_report(run_id: str) -> None:
        if on_run_ended is not None:
            await on_run_ended(run_id)

    def schedule_report(event: TraceEvent) -> None:
        if event.type == "run_ended":
            task = asyncio.get_running_loop().create_task(finish_report(event.run_id))
            reports.add(task)
            task.add_done_callback(reports.discard)

    if on_run_ended is not None:
        trace.subscribe(schedule_report)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if approvals is not None:
            await asyncio.to_thread(approvals.expire_stale)
        await killswitch.start_watcher()
        try:
            yield
        finally:
            await killswitch.stop_watcher()
            tasks = tuple(intake.tasks)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await asyncio.gather(*reports, return_exceptions=True)

    app = FastAPI(lifespan=lifespan)
    app.state.killswitch = killswitch
    app.add_api_route("/alert", intake.receive, methods=["POST"], status_code=202)

    if trace_path is not None:
        monitor = LiveTrace(trace, trace_path)

        @app.get("/api/events")
        async def live_events() -> StreamingResponse:
            return StreamingResponse(
                monitor.stream(),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )

        @app.get("/api/artifacts/{run_id}")
        async def run_artifacts(run_id: str) -> dict[str, str | None]:
            if len(run_id) != 32 or any(
                value not in "0123456789abcdef" for value in run_id
            ):
                raise HTTPException(404, "Unknown incident")
            return await asyncio.to_thread(
                _read_artifacts, run_id, postmortem_directory
            )

        dashboard = Path("ui/dist")
        if dashboard.is_dir():
            app.mount(
                "/dashboard",
                StaticFiles(directory=dashboard, html=True),
                name="dashboard",
            )

            @app.get("/", include_in_schema=False)
            async def dashboard_redirect() -> RedirectResponse:
                return RedirectResponse("/dashboard/")

    async def require_control_token(request: Request) -> None:
        if not control_token:
            raise HTTPException(503, "Control token is not configured")
        supplied = request.headers.get("X-Control-Token", "").encode()
        if not compare_digest(supplied, control_token):
            raise HTTPException(401, "Unauthorized")

    @app.get("/approvals", dependencies=[Depends(require_control_token)])
    async def list_approvals() -> list[Approval]:
        if approvals is None:
            raise HTTPException(503, "Approval queue is unavailable")
        return await asyncio.to_thread(approvals.pending)

    @app.post(
        "/approvals/{approval_id}/{decision}",
        dependencies=[Depends(require_control_token)],
    )
    async def decide_approval(
        approval_id: str,
        decision: Literal["approve", "deny"],
        request: Request,
    ) -> dict[str, str]:
        if approvals is None:
            raise HTTPException(503, "Approval queue is unavailable")
        async for chunk in request.stream():
            if chunk:
                raise HTTPException(422, "Approval requires an ID only")
        approved = decision == "approve"
        if not await asyncio.to_thread(
            approvals.decide, approval_id, approved=approved
        ):
            raise HTTPException(409, "Approval is no longer pending")
        return {"id": approval_id, "status": "approved" if approved else "denied"}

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


def _read_artifacts(
    run_id: str, postmortem_directory: Path = Path("out/postmortems")
) -> dict[str, str | None]:
    """Read the bounded local reporter output for one incident (R8, R10)."""
    postmortem = None
    summary = None
    try:
        with (postmortem_directory / f"{run_id}.md").open(encoding="utf-8") as file:
            postmortem = file.read(65536)
    except FileNotFoundError:
        pass
    try:
        with Path("out/channel.log").open(encoding="ascii") as file:
            lines = deque(file, maxlen=20)
    except (FileNotFoundError, UnicodeError):
        lines = deque()
    else:
        for line in reversed(lines):
            try:
                record = json.loads(line)
            except ValueError:
                continue
            message = record.get("text") if isinstance(record, dict) else None
            if isinstance(message, str) and message.startswith(f"Incident {run_id} "):
                summary = message
                break
    return {"postmortem": postmortem, "summary": summary}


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
    trace_path = Path(os.getenv("FIRSTRESPONDER_TRACE_PATH", "out/intake.jsonl"))
    trace = _local_trace(settings)
    killswitch = KillSwitch(trace, settings.kill_flag_path)
    tools = build_tools(settings, killswitch=killswitch)
    approvals = ApprovalQueue(
        Path("out/approvals.sqlite3"),
        trace,
        timeout_s=float(os.getenv("APPROVAL_TIMEOUT_SECONDS", "120")),
    )

    def gateway_for(budget: Budget) -> Gateway:
        return Gateway(
            trace, tools, budget=budget, killswitch=killswitch, approvals=approvals
        )

    agent = Orchestrator(
        settings,
        trace,
        killswitch,
        GroqClient(settings, trace),
        gateway_for,
        approvals=approvals,
    )
    reporter = Reporter(
        trace_path,
        Path("out/postmortems"),
        trace,
    )

    async def report_run(run_id: str) -> None:
        context = RunContext(
            service=DEMO_SERVICE,
            sandbox_allowlist=sorted(settings.sandbox_services),
            previous_version="unknown",
            hypothesis_verified=False,
            open_injection_flags=[],
        )
        channel_gateway = Gateway(
            trace, {"post_channel": tools["post_channel"]}, killswitch=killswitch
        )
        await reporter.finish(run_id, channel_gateway, context, killswitch)

    return create_app(
        trace,
        RunRegistry(),
        agent,
        settings,
        killswitch=killswitch,
        approvals=approvals,
        on_run_ended=report_run,
        trace_path=trace_path,
    )
