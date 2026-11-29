"""Authenticated alert intake and active-run tracking (R1, R7.2)."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from hmac import compare_digest
from uuid import uuid4

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from firstresponder.schemas.alert import Alert
from firstresponder.settings import Settings
from firstresponder.trace import TraceWriter

_MAX_BODY_BYTES = 8192


@dataclass(frozen=True)
class Run:
    """Identity of an accepted incident (R1.1)."""

    run_id: str
    service: str


class RunRegistry:
    """Keep at most one active run per service (R1.2)."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._runs: dict[str, Run] = {}

    async def claim(self, service: str) -> tuple[Run, bool]:
        """Return the active run and whether this call created it (R1.2)."""
        async with self._lock:
            if existing := self._runs.get(service):
                return existing, False
            run = Run(uuid4().hex, service)
            self._runs[service] = run
            return run, True

    async def start(self, service: str) -> Run | None:
        """Start a new run if the service is idle (R1.1, R1.2)."""
        run, started = await self.claim(service)
        return run if started else None

    async def finish(self, run_id: str) -> None:
        """Release only the slot belonging to this run (R1.2)."""
        async with self._lock:
            for service, run in self._runs.items():
                if run.run_id == run_id:
                    del self._runs[service]
                    break

    async def active(self, service: str) -> bool:
        """Report whether the service already has an active run (R1.2)."""
        async with self._lock:
            return service in self._runs


def accepting_runs() -> bool:
    """Provide the future kill-switch admission hook (R7.2)."""
    return True


class Intake:
    """Validate, audit, and dispatch incoming alerts (R1)."""

    def __init__(
        self,
        trace: TraceWriter,
        registry: RunRegistry,
        on_incident: Callable[[Run, Alert], Awaitable[None]],
        settings: Settings,
    ) -> None:
        self.trace = trace
        self.registry = registry
        self.on_incident = on_incident
        self.services = settings.sandbox_services
        secret = settings.alert_webhook_token
        self.token = secret.get_secret_value() if secret is not None else ""
        self.tasks: set[asyncio.Task[None]] = set()

    async def receive(self, request: Request) -> JSONResponse:
        """Authorize and validate a streamed body before reserving a run (R1)."""
        supplied = request.headers.get("X-Alert-Token", "")
        if not self.token or not compare_digest(supplied.encode(), self.token.encode()):
            return await self._reject(401, "unauthorized")

        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > _MAX_BODY_BYTES:
                return await self._reject(413, "body_too_large")
            body.extend(chunk)

        try:
            alert = Alert.model_validate_json(body)
        except ValidationError:
            return await self._reject(422, "invalid_alert")
        if alert.service not in self.services:
            return await self._reject(422, "unknown_service")
        if not accepting_runs():
            return await self._reject(503, "runs_paused")

        run, started = await self.registry.claim(alert.service)
        if not started:
            await asyncio.to_thread(
                self.trace.write,
                run.run_id,
                "alert_deduplicated",
                args={"reason": "service_already_active"},
            )
            return JSONResponse({"status": "deduplicated", "run_id": run.run_id})

        fields = alert.model_dump(mode="json", exclude={"message"})
        fields = {
            key: value.replace(self.token, "[REDACTED]")
            if isinstance(value, str)
            else value
            for key, value in fields.items()
        }
        if alert.message is not None:
            fields["untrusted_data"] = {
                "message": alert.message.replace(self.token, "[REDACTED]")[:500]
            }
        try:
            await asyncio.to_thread(
                self.trace.write,
                run.run_id,
                "incident_started",
                state="STARTED",
                args=fields,
            )
        except (Exception, asyncio.CancelledError):
            await self.registry.finish(run.run_id)
            raise

        task = asyncio.create_task(
            self._dispatch(run, alert.model_copy(update={"message": None}))
        )
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return JSONResponse({"run_id": run.run_id}, status_code=202)

    async def _reject(self, status: int, reason: str) -> JSONResponse:
        """Audit a rejection using a correlation ID and fixed reason (R1.3)."""
        await asyncio.to_thread(
            self.trace.write, uuid4().hex, "alert_rejected", args={"reason": reason}
        )
        return JSONResponse({"detail": reason}, status_code=status)

    async def _dispatch(self, run: Run, alert: Alert) -> None:
        """Audit callback failure and release the run on completion (R1.2)."""
        try:
            await self.on_incident(run, alert)
        # Callback failures are audited without logging exception text.
        except Exception:  # noqa: BLE001
            await asyncio.to_thread(
                self.trace.write,
                run.run_id,
                "incident_callback_failed",
                state="FAILED",
                args={"reason": "callback_raised"},
            )
        finally:
            await self.registry.finish(run.run_id)
