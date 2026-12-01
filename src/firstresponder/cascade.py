"""One-service cascade response using the existing gateway, budget, and kill switch."""

import asyncio
import hmac
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from typing import Literal
from uuid import uuid4

import httpx
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, JsonValue, RootModel

from firstresponder.budget import Budget
from firstresponder.gateway import Gateway
from firstresponder.intake import RunRegistry
from firstresponder.killswitch import KillSwitch
from firstresponder.main import _intake_only, create_app
from firstresponder.reporter import Reporter
from firstresponder.schemas.tool_args import RollbackArgs, RunContext, ToolCall
from firstresponder.settings import Settings
from firstresponder.tools.channel import PostChannel
from firstresponder.trace import TraceWriter

SERVICE = "cascade-proxies"
KNOWN_GOOD = "known-good"
ORIGIN = "http://127.0.0.1:18080"
OUTPUT = Path("out/cascade")
_READS = ("read_metrics", "read_logs", "get_deploy_diff", "list_deploys")
_STEPS = ("contain", "canary", "batch", "resume")


class Snapshot(BaseModel):
    phase: str
    generation: int
    feature_count: int
    duplicate_count: int
    limit: int
    metadata_visibility: str
    last_good_valid: bool
    guardian: bool
    distribution_paused: bool
    generator_isolated: bool
    metrics: dict[str, list[int]]
    dependencies: dict[str, list[str]]
    proxy_configs: dict[str, str]
    quarantined: list[str]
    traffic: int
    events: list[dict[str, JsonValue]]


async def status(client: httpx.AsyncClient) -> Snapshot:
    response = await client.get("/status")
    response.raise_for_status()
    return Snapshot.model_validate(response.json())


@dataclass
class Read:
    name: str
    client: httpx.AsyncClient
    timeout_s: float = 3
    read_only: bool = True
    output_model = RootModel[dict[str, JsonValue]]

    async def run(self, args: dict[str, object]) -> dict[str, object]:
        """Read independent telemetry, generator diagnostics, and catalog state."""
        view = await status(self.client)
        value = view.model_dump(mode="json")
        keys = {
            "read_metrics": ("metrics", "traffic", "dependencies", "phase"),
            "read_logs": ("events",),
            "get_deploy_diff": (
                "metadata_visibility",
                "feature_count",
                "duplicate_count",
                "limit",
            ),
            "list_deploys": ("last_good_valid", "proxy_configs"),
        }[self.name]
        return {key: value[key] for key in keys}


@dataclass
class CascadeRollback:
    client: httpx.AsyncClient
    trace: TraceWriter
    run_id: str
    kill: KillSwitch
    token: str
    name = "rollback"
    timeout_s: float = 24
    read_only: bool = False
    output_model = RootModel[dict[str, JsonValue]]

    async def run(self, args: dict[str, object]) -> dict[str, object]:
        """Run the fixed safety-checked recovery sequence for one sandbox service."""
        query = RollbackArgs.model_validate(args)
        if query.service != SERVICE or query.to_version != KNOWN_GOOD or not self.token:
            raise ValueError("Unauthorized cascade rollback")
        for step in _STEPS:
            if self.kill.is_engaged():
                raise asyncio.CancelledError
            response = await self.client.post(
                f"/recovery/{step}", headers={"X-Control-Token": self.token}
            )
            if response.status_code != 200:
                self.trace.write(
                    self.run_id, "cascade_recovery_step_failed", reason=step
                )
                raise RuntimeError("Recovery controller declined transition")
            view = Snapshot.model_validate(response.json())
            self.trace.write(
                self.run_id,
                "cascade_recovery_step",
                state="ACTING",
                reason=step,
                evidence=view.model_dump(mode="json"),
            )
        return {"version": KNOWN_GOOD}


def independently_verified(evidence: dict[str, dict]) -> bool:
    metrics, diff = evidence["read_metrics"], evidence["get_deploy_diff"]
    logs, deployments = evidence["read_logs"], evidence["list_deploys"]
    rates = metrics.get("metrics") or {}
    return (
        metrics.get("phase") == "incident"
        and metrics.get("traffic", 0) > 0
        and any(
            rates.get(proxy, [0])[-1] >= 500 for proxy in ("proxy1", "proxy2", "proxy3")
        )
        and any(
            rates.get(downstream, [0])[-1] >= 500
            for downstream in ("authentication", "application")
        )
        and diff.get("metadata_visibility") == "expanded"
        and diff.get("feature_count", 0) > diff.get("limit", 200)
        and diff.get("duplicate_count", 0) > 0
        and any(
            event.get("phase") == "generated"
            and event.get("feature_count") == diff.get("feature_count")
            for event in logs.get("events", [])
        )
        and deployments.get("last_good_valid") is True
    )


async def run_incident(
    client: httpx.AsyncClient, trace: TraceWriter, kill: KillSwitch, token: str
) -> str:
    """Correlate failing proxies and dependencies into one policy-gated incident."""
    run_id = uuid4().hex
    context = RunContext(
        service=SERVICE,
        sandbox_allowlist=[SERVICE],
        previous_version=KNOWN_GOOD,
        hypothesis_verified=False,
        open_injection_flags=[],
    )
    gateway = Gateway(
        trace,
        {
            **{name: Read(name, client) for name in _READS},
            "rollback": CascadeRollback(client, trace, run_id, kill, token),
            "post_channel": PostChannel(3),
        },
        budget=Budget(Settings(), trace=trace, run_id=run_id),
        killswitch=kill,
    )
    state = "ESCALATED"
    reason = "evidence_incomplete"
    trace.write(
        run_id,
        "incident_started",
        state="STARTED",
        args={"service": SERVICE, "source": "cascade-monitor"},
    )
    try:
        async with kill.guard(run_id, lambda: "INVESTIGATING"):
            trace.write(run_id, "state_changed", state="INVESTIGATING")
            reads = {
                name: await gateway.call(
                    context,
                    run_id,
                    ToolCall(
                        tool=name,
                        args={
                            "service": SERVICE,
                            **(
                                {"metric": "error_rate", "window_minutes": 1}
                                if name == "read_metrics"
                                else {"since_minutes": 5, "limit": 20}
                                if name == "read_logs"
                                else {"version": "candidate"}
                                if name == "get_deploy_diff"
                                else {"limit": 5}
                            ),
                        },
                    ),
                )
                for name in _READS
            }
            if any(
                result.status != "ok" or result.data is None
                for result in reads.values()
            ):
                return run_id
            evidence = {name: result.data for name, result in reads.items()}
            context.open_injection_flags = [
                flag for result in reads.values() for flag in result.flags
            ]
            verified = independently_verified(evidence)
            trace.write(
                run_id,
                "hypothesis",
                state="VERIFYING",
                args={
                    "ranked": [
                        {
                            "kind": "config_error",
                            "cause": "Oversized configuration produced by expanded metadata visibility",
                            "confidence": 1 if verified else 0,
                            "evidence_ids": [
                                result.evidence_id for result in reads.values()
                            ],
                        }
                    ],
                    "alternatives": [
                        "traffic anomaly",
                        "network failure",
                        "resource exhaustion",
                        "deployment regression",
                    ],
                },
            )
            if not verified or context.open_injection_flags:
                reason = (
                    "injection_suspected"
                    if context.open_injection_flags
                    else "evidence_incomplete"
                )
                return run_id
            trace.write(
                run_id,
                "observation",
                state="VERIFYING",
                reason="hypothesis_verified",
                args={
                    "version": "candidate",
                    "evidence_ids": [result.evidence_id for result in reads.values()],
                },
            )
            context.hypothesis_verified = True
            context.auto_approve_rollback = Settings().auto_approve_rollback
            result = await gateway.call(
                context,
                run_id,
                ToolCall(
                    tool="rollback",
                    args={
                        "service": SERVICE,
                        "to_version": KNOWN_GOOD,
                    },
                ),
            )
            if result.status != "ok":
                reason = "recovery_not_authorized_or_unverified"
                return run_id
            trace.write(run_id, "state_changed", state="CONFIRMING")
            deadline = monotonic() + 8
            while monotonic() < deadline:
                measured = await gateway.call(
                    context,
                    run_id,
                    ToolCall(
                        tool="read_metrics",
                        args={
                            "service": SERVICE,
                            "metric": "error_rate",
                            "window_minutes": 1,
                        },
                    ),
                )
                samples = (measured.data or {}).get("metrics", {})
                if isinstance(samples, dict) and all(
                    isinstance(codes := samples.get(name), list)
                    and len(codes) >= 3
                    and codes[-3:] == [200, 200, 200]
                    for name in (
                        "proxy1",
                        "proxy2",
                        "proxy3",
                        "authentication",
                        "application",
                    )
                ):
                    trace.write(
                        run_id,
                        "observation",
                        state="CONFIRMING",
                        status="recovered",
                        result_ref=measured.evidence_id,
                    )
                    state, reason = "RESOLVED", "recovered"
                    break
                await asyncio.sleep(1)
            else:
                reason = "recovery_not_stable"
    except asyncio.CancelledError:
        if not kill.was_killed(run_id) and not kill.is_engaged():
            raise
        state, reason = "KILLED", "killswitch_engaged"
    finally:
        trace.write(run_id, "run_ended", state=state, reason=reason)
        report_gateway = Gateway(
            trace, {"post_channel": PostChannel(3)}, killswitch=kill
        )
        await Reporter(OUTPUT / "trace.jsonl", OUTPUT / "postmortems", trace).finish(
            run_id,
            report_gateway,
            context,
            kill,
        )
    return run_id


async def watch(
    trace: TraceWriter | None = None, kill: KillSwitch | None = None
) -> None:
    """Automatically respond once per isolated fault after HTTP failures are observed."""
    OUTPUT.mkdir(parents=True, exist_ok=True)
    trace = trace or TraceWriter(OUTPUT / "trace.jsonl")
    owns_switch = kill is None
    kill = kill or KillSwitch(trace, OUTPUT / "KILL")
    token = os.getenv("CASCADE_RECOVERY_TOKEN", "")
    if not token:
        raise RuntimeError("Set CASCADE_RECOVERY_TOKEN for sandbox recovery")
    if owns_switch:
        await kill.start_watcher()
    attempted_generation = -1
    try:
        async with httpx.AsyncClient(
            base_url=ORIGIN, timeout=4, trust_env=False
        ) as client:
            while True:
                try:
                    view = await status(client)
                    if (
                        attempted_generation != view.generation
                        and view.phase == "incident"
                        and not kill.is_engaged()
                        and view.metrics.get("application", [0])[-1] >= 500
                        and any(
                            view.metrics.get(name, [0])[-1] >= 500
                            for name in ("proxy1", "proxy2", "proxy3")
                        )
                    ):
                        attempted_generation = view.generation
                        print(
                            await run_incident(client, trace, kill, token), flush=True
                        )
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(1)
    finally:
        if owns_switch:
            await kill.stop_watcher()


def create_cascade_app() -> FastAPI:
    """Serve the existing dashboard and authenticated sandbox-only demo controls."""
    operator_token = os.getenv("CASCADE_CONTROL_TOKEN", "")
    if not operator_token or not os.getenv("CASCADE_RECOVERY_TOKEN"):
        raise RuntimeError("Configure both cascade tokens before starting the sandbox")
    OUTPUT.mkdir(parents=True, exist_ok=True)
    path = OUTPUT / "trace.jsonl"
    trace = TraceWriter(
        path, secrets=[operator_token, os.environ["CASCADE_RECOVERY_TOKEN"]]
    )
    kill = KillSwitch(trace, OUTPUT / "KILL")
    app = create_app(
        trace,
        RunRegistry(),
        _intake_only,
        Settings(control_token=operator_token, alert_webhook_token=None),
        killswitch=kill,
        trace_path=path,
        postmortem_directory=OUTPUT / "postmortems",
    )
    original_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        async with original_lifespan(application):
            task = asyncio.create_task(watch(trace, kill))
            try:
                yield
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    app.router.lifespan_context = lifespan

    @app.get("/cascade", include_in_schema=False)
    async def dashboard() -> RedirectResponse:
        return RedirectResponse("/dashboard/?scenario=cascade")

    @app.get("/api/cascade/status")
    async def cascade_status() -> Snapshot:
        try:
            async with httpx.AsyncClient(
                base_url=ORIGIN, timeout=4, trust_env=False
            ) as client:
                return await status(client)
        except httpx.HTTPError as exc:
            raise HTTPException(503, "Cascade sandbox unavailable") from exc

    @app.post("/api/cascade/{operation}")
    async def cascade_control(
        operation: Literal["inject", "inject-fault", "inject-failed-canary", "reset"],
        x_control_token: str = Header(default=""),
    ) -> Snapshot:
        if not hmac.compare_digest(operator_token.encode(), x_control_token.encode()):
            raise HTTPException(401, "Unauthorized")
        if kill.is_engaged() and operation != "reset":
            raise HTTPException(409, "Emergency stop is engaged")
        try:
            async with httpx.AsyncClient(
                base_url=ORIGIN, timeout=6, trust_env=False
            ) as client:
                response = await client.post(
                    f"/scenario/{operation}",
                    headers={"X-Control-Token": operator_token},
                )
                if response.status_code == 409:
                    raise HTTPException(409, response.json().get("error"))
                response.raise_for_status()
                return Snapshot.model_validate(response.json())
        except httpx.HTTPError as exc:
            raise HTTPException(503, "Cascade sandbox unavailable") from exc

    return app


if __name__ == "__main__":
    asyncio.run(watch())
