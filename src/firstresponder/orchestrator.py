"""Investigate and remediate one incident through the gateway (R2, R3, R7)."""

import asyncio
from collections.abc import Callable
from contextlib import suppress
from datetime import datetime, timedelta
from typing import TypeVar

from pydantic import BaseModel, JsonValue, ValidationError

from firstresponder.approvals import ApprovalQueue
from firstresponder.budget import Budget, BudgetExceeded
from firstresponder.gateway import Gateway, PendingApproval
from firstresponder.intake import Run
from firstresponder.killswitch import KillSwitch
from firstresponder.llm.base import LLMClient, LLMFailure
from firstresponder.llm.evidence import compact_evidence
from firstresponder.llm.prompts import system_prompt
from firstresponder.schemas.alert import Alert
from firstresponder.schemas.proposals import DecisionProposal, HypothesisProposal
from firstresponder.schemas.tool_args import RunContext, ToolCall
from firstresponder.schemas.tool_results import ToolResult
from firstresponder.settings import Settings
from firstresponder.state import RunState
from firstresponder.tools.health import CurrentVersion
from firstresponder.trace import TraceWriter

_Model = TypeVar("_Model", bound=BaseModel)


class _Escalate(Exception):
    """End with a fixed reason and no further remediation (R2.4)."""


class _Incident:
    """Keep policy context and evidence local to a single run (R4.7, R5)."""

    def __init__(
        self,
        run: Run,
        settings: Settings,
        trace: TraceWriter,
        gateway: Gateway,
        budget: Budget,
    ) -> None:
        self.run = run
        self.settings = settings
        self.trace = trace
        self.gateway = gateway
        self.budget = budget
        self.state = RunState.STARTED
        self.flags: list[str] = []
        self.previous_version = "unknown"
        self.verified = False

    def record(self, event: str, **fields: object) -> None:
        self.trace.write(self.run.run_id, event, state=self.state.value, **fields)

    def move(self, state: RunState) -> None:
        self.state = state
        self.record("state_changed")

    def context(self) -> RunContext:
        return RunContext(
            service=self.run.service,
            sandbox_allowlist=sorted(self.settings.sandbox_services),
            previous_version=self.previous_version,
            hypothesis_verified=self.verified,
            open_injection_flags=self.flags,
            auto_approve_rollback=self.settings.auto_approve_rollback,
        )

    async def call(self, tool: str, **args: object) -> ToolResult:
        result = await self.gateway.call(
            self.context(),
            self.run.run_id,
            ToolCall(tool=tool, args={"service": self.run.service, **args}),
        )
        self.flags.extend(flag.kind for flag in result.injection_flags)
        if "injection_suspected" in result.flags and not result.injection_flags:
            self.flags.append("injection_suspected")
        self.budget.check()
        if result.status == "killed":
            raise asyncio.CancelledError
        return result

    async def metrics(self) -> ToolResult:
        return await self.call("read_metrics", metric="error_rate", window_minutes=1)

    async def version(self) -> str | None:
        value = _data(await self.call("get_current_version")).get("version")
        return value if isinstance(value, str) else None


def _data(result: ToolResult) -> dict[str, JsonValue]:
    """Treat error payloads and failed calls as missing evidence (R6.2)."""
    if result.status != "ok" or not result.data or "error" in result.data:
        return {}
    return result.data


def _version(value: object) -> str | None:
    try:
        return CurrentVersion.model_validate({"version": value}).version
    except ValidationError:
        return None


def _timestamp(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value)
        return stamp if stamp.utcoffset() is not None else None
    except ValueError:
        return None


def _deployments(result: ToolResult) -> tuple[str, str, datetime]:
    rows = _data(result).get("deploys")
    if not isinstance(rows, list) or len(rows) < 2:
        raise _Escalate("missing_deploy_history")
    latest, previous = rows[:2]
    if not isinstance(latest, dict) or not isinstance(previous, dict):
        raise _Escalate("invalid_deploy_history")
    latest_version = _version(latest.get("version"))
    previous_version = _version(previous.get("version"))
    deployed_at = _timestamp(latest.get("timestamp"))
    previous_at = _timestamp(previous.get("timestamp"))
    if (
        not latest_version
        or not previous_version
        or latest_version == previous_version
        or deployed_at is None
        or previous_at is None
        or deployed_at <= previous_at
    ):
        raise _Escalate("invalid_deploy_history")
    return latest_version, previous_version, deployed_at


def _has_config_error(
    result: ToolResult,
    latest: str,
    deployed_at: datetime,
    alert: Alert,
) -> bool:
    logs = _data(result).get("logs")
    if not isinstance(logs, list):
        return False
    start = max(deployed_at, alert.fired_at - timedelta(minutes=5))
    end = alert.fired_at + timedelta(minutes=5)
    return any(
        isinstance(row, dict)
        and row.get("event") == "ConfigError"
        and row.get("version") == latest
        and row.get("status") == 500
        and (stamp := _timestamp(row.get("timestamp"))) is not None
        and start <= stamp <= end
        for row in logs
    )


class Orchestrator:
    """Own run states, the shared budget, and the two model decisions (R2, R3)."""

    def __init__(
        self,
        settings: Settings,
        trace: TraceWriter,
        killswitch: KillSwitch,
        llm: LLMClient,
        gateway_for: Callable[[Budget], Gateway],
        *,
        approvals: ApprovalQueue | None = None,
    ) -> None:
        self.settings = settings
        self.trace = trace
        self.killswitch = killswitch
        self.llm = llm
        self.gateway_for = gateway_for
        self.approvals = approvals

    async def __call__(self, run: Run, alert: Alert) -> None:
        final = RunState.FAILED
        reason = "unexpected_run_failure"
        gateway = None
        try:
            budget = Budget(self.settings, trace=self.trace, run_id=run.run_id)
            gateway = self.gateway_for(budget)
            incident = _Incident(run, self.settings, self.trace, gateway, budget)
            async with self.killswitch.guard(run.run_id, lambda: incident.state.value):
                await self._investigate(incident, alert)
            final, reason = RunState.RESOLVED, "recovered"
        except asyncio.CancelledError:
            if not (
                self.killswitch.was_killed(run.run_id) or self.killswitch.is_engaged()
            ):
                reason = "run_cancelled"
                raise
            final, reason = RunState.KILLED, "killswitch_engaged"
        except (BudgetExceeded, LLMFailure, _Escalate) as exc:
            final = RunState.ESCALATED
            reason = "budget_exceeded" if isinstance(exc, BudgetExceeded) else str(exc)
        except Exception:  # noqa: BLE001 - Record failed runs without raw exceptions.
            final, reason = RunState.FAILED, "unexpected_run_failure"
        finally:
            try:
                self.trace.write(
                    run.run_id, "run_ended", state=final.value, reason=reason
                )
            finally:
                if gateway is not None:
                    gateway.release_budget(run.run_id)

    async def _ask(
        self,
        incident: _Incident,
        schema: type[_Model],
        instruction: str,
        results: list[ToolResult],
    ) -> _Model:
        system = system_prompt(schema, instruction)
        evidence = compact_evidence(system, results, self.trace.redact_text)
        incident.record("llm_requested", reason=schema.__name__)
        return await self.llm.complete(schema, system, evidence, incident.budget)

    async def _investigate(self, incident: _Incident, alert: Alert) -> None:
        incident.move(RunState.INVESTIGATING)
        metrics = await incident.metrics()
        logs = await incident.call(
            "read_logs", level="error", since_minutes=5, limit=40
        )
        deploys = await incident.call("list_deploys", limit=5)
        latest, previous, deployed_at = _deployments(deploys)
        diff = await incident.call("get_deploy_diff", version=latest)
        observations = [metrics, logs, deploys, diff]
        refs = {
            item.evidence_id
            for item in observations
            if _data(item) and item.evidence_id
        }
        incident.record("observation", args={"evidence_ids": sorted(refs)})
        hypotheses = await self._ask(
            incident,
            HypothesisProposal,
            "Rank hypotheses by confidence and cite only the supplied evidence IDs. "
            "Use kind config_error and the affected version for a deployment configuration "
            "error. Use kind other for causes outside this diagnosis.",
            observations,
        )
        ranked = sorted(
            hypotheses.hypotheses, key=lambda item: item.confidence, reverse=True
        )
        incident.record(
            "hypothesis",
            args={"ranked": [item.model_dump(mode="json") for item in ranked]},
        )
        incident.move(RunState.VERIFYING)
        if (
            not ranked
            or any(not set(item.evidence_ids) <= refs for item in ranked)
            or ranked[0].kind != "config_error"
            or ranked[0].version != latest
            or logs.evidence_id not in ranked[0].evidence_ids
        ):
            raise _Escalate("unsupported_hypothesis")

        fresh = await incident.metrics()
        live = await incident.version()
        value = _data(fresh).get("value")
        if (
            live != latest
            or not isinstance(value, (int, float))
            or isinstance(value, bool)
            or value < self.settings.alert_error_rate_threshold
            or not _has_config_error(logs, latest, deployed_at, alert)
        ):
            raise _Escalate("missing_or_conflicting_evidence")
        incident.verified = True
        incident.previous_version = previous
        incident.record(
            "observation",
            reason="hypothesis_verified",
            args={
                "version": latest,
                "previous_version": previous,
                "evidence_ids": [logs.evidence_id, fresh.evidence_id],
            },
        )
        incident.move(RunState.PROPOSING)
        if incident.run.alert_injection:
            raise _Escalate("alert_injection_suspected")
        proposal = await self._ask(
            incident,
            DecisionProposal,
            "The application verified the latest deploy configuration-error hypothesis. "
            "Choose rollback to the previous version from the deploy list, or escalate.",
            [*observations, fresh],
        )
        incident.record(
            "decision",
            args={
                "action": proposal.action,
                "to_version": previous if proposal.action == "rollback" else None,
            },
        )
        if proposal.action == "escalate":
            raise _Escalate("model_escalated")
        if await incident.version() != latest:
            raise _Escalate("deployment_changed_before_rollback")
        incident.move(RunState.ACTING)
        result = await incident.call("rollback", to_version=previous)
        if result.status == "pending_approval":
            incident.move(RunState.AWAITING_APPROVAL)
            if self.approvals is None or not isinstance(result, PendingApproval):
                raise _Escalate("pending_approval")
            await self._await_approval(incident, result.approval_id)
            if await incident.version() != latest:
                raise _Escalate("deployment_changed_before_rollback")
            incident.move(RunState.ACTING)
            result = await incident.gateway.resume(
                incident.context(), incident.run.run_id, result.approval_id
            )
            if result.status == "killed":
                raise asyncio.CancelledError
            incident.budget.check()
        if result.status != "ok" and result.reason != "outcome_unknown":
            raise _Escalate("rollback_unconfirmed")
        incident.move(RunState.CONFIRMING)
        await self._confirm(
            incident, previous, unknown=result.reason == "outcome_unknown"
        )

    async def _await_approval(self, incident: _Incident, approval_id: str) -> None:
        """Poll the persisted decision within the run's kill and time guards (R4.3)."""
        assert self.approvals is not None
        run_id = incident.run.run_id
        try:
            async with asyncio.timeout(incident.budget.remaining_wall_time()):
                while True:
                    if self.killswitch.is_engaged():
                        raise asyncio.CancelledError
                    status = await asyncio.to_thread(
                        self.approvals.status, run_id, approval_id
                    )
                    if status == "approved":
                        return
                    if status != "pending":
                        reason = {
                            "denied": "approval_denied",
                            "expired": "approval_timeout",
                        }.get(status, "approval_missing")
                        raise _Escalate(reason)
                    await asyncio.sleep(0.1)
        except TimeoutError:
            incident.budget.expire_wall_time()
            raise _Escalate("budget_exceeded") from None
        finally:
            with suppress(Exception):
                await asyncio.to_thread(self.approvals.abandon, run_id, approval_id)

    async def _confirm(
        self, incident: _Incident, target: str, *, unknown: bool
    ) -> None:
        try:
            async with asyncio.timeout(self.settings.recovery_window_seconds):
                if unknown and await incident.version() != target:
                    raise _Escalate("rollback_outcome_unknown")
                while True:
                    await asyncio.sleep(self.settings.recovery_poll_seconds)
                    if await incident.version() != target:
                        raise _Escalate("rollback_version_unconfirmed")
                    metrics = await incident.metrics()
                    rate = _data(metrics).get("value")
                    if (
                        isinstance(rate, (int, float))
                        and 0 <= rate < self.settings.alert_error_rate_threshold
                    ):
                        incident.record(
                            "observation",
                            status="recovered",
                            result_ref=metrics.evidence_id,
                        )
                        return
        except TimeoutError:
            reason = "recovery_window_expired"
        except _Escalate as exc:
            reason = str(exc)
        except BudgetExceeded:
            incident.record(
                "observation", status="not_recovered", reason="budget_exceeded"
            )
            raise
        incident.record("observation", status="not_recovered", reason=reason)
        raise _Escalate(reason)
