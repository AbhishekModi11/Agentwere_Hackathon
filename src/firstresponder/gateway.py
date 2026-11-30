"""Gate sandbox tool calls through policy, execution and tracing (R4, R6, R9)."""

import asyncio
from collections.abc import Callable
from contextlib import suppress
from typing import Protocol
from uuid import uuid4

from httpx import TransportError
from pydantic import BaseModel, JsonValue, TypeAdapter

from firstresponder import policy
from firstresponder.budget import Budget as RunBudget
from firstresponder.budget import BudgetExceeded
from firstresponder.policy import Decision, PolicyResult
from firstresponder.sanitizer import Flag
from firstresponder.sanitizer import Sanitizer as EvidenceSanitizer
from firstresponder.schemas.tool_args import RunContext, ServiceArgs, ToolCall
from firstresponder.schemas.tool_results import ToolResult, ToolStatus
from firstresponder.settings import Settings
from firstresponder.trace import TraceWriter

_SANITIZED_OUTPUT = TypeAdapter(tuple[dict[str, JsonValue], list[Flag | str]])


class Tool(Protocol):
    """Sandbox tool registered by trusted code (R4.1, R6.2)."""

    name: str
    timeout_s: float
    output_model: type[BaseModel]
    read_only: bool = False

    async def run(self, args: dict[str, object]) -> dict[str, object]: ...


class Sanitizer(Protocol):
    """Wrap evidence before it leaves the gateway (R5, R6.2)."""

    def wrap(
        self, tool: str, data: dict[str, JsonValue]
    ) -> (
        tuple[dict[str, JsonValue], list[Flag]] | tuple[dict[str, JsonValue], list[str]]
    ): ...


class Budget(Protocol):
    """Refuse work by raising from either budget hook (R6.3)."""

    def charge(self, kind: str, amount: float) -> None: ...

    def check(self) -> None: ...


class KillSwitch(Protocol):
    """Gate new work when engaged (R7.2)."""

    def is_engaged(self) -> bool: ...


class Approvals(Protocol):
    """Request approval for the exact call bound by policy (R4.3)."""

    def request(
        self, run_id: str, call: ToolCall, policy_result: PolicyResult
    ) -> str: ...

    def consume(self, run_id: str, approval_id: str) -> ToolCall | None: ...


class PendingApproval(ToolResult):
    """Return the persisted request ID to the trusted run owner (R4.3)."""

    approval_id: str


class _DefaultKillSwitch:
    def is_engaged(self) -> bool:
        return False


class _DefaultApprovals:
    def request(self, run_id: str, call: ToolCall, policy_result: PolicyResult) -> str:
        return uuid4().hex

    def consume(self, run_id: str, approval_id: str) -> ToolCall | None:
        return None


def _prepare_call(name: str, call: ToolCall, ctx: RunContext) -> ToolCall:
    """Dispatch the selectors checked by policy and preserve rollback binding (R4.1)."""
    schema, _ = policy._TOOLS[name]
    args = schema.model_validate(
        {
            key: policy._identifier(value)
            if key in policy._IDENTIFIER_FIELDS and isinstance(value, str)
            else value
            for key, value in call.args.items()
        }
    )
    dispatch_args = args.model_dump(mode="json", exclude_none=True)
    if isinstance(args, ServiceArgs):
        if args.service != policy._identifier(ctx.service):
            raise ValueError("Invalid service binding")
        dispatch_args["service"] = ctx.service
    if name == "rollback":
        if (
            call.args["service"] != ctx.service
            or ctx.service not in ctx.sandbox_allowlist
        ):
            raise ValueError("Invalid rollback binding")
        dispatch_args["to_version"] = call.args["to_version"]
    return ToolCall(tool=name, args=dispatch_args)


class Gateway:
    """Run only registered, policy-checked sandbox tools (R4, R6, R9)."""

    def __init__(
        self,
        trace: TraceWriter,
        tools: dict[str, Tool],
        evaluate: Callable[[ToolCall, RunContext], PolicyResult] = policy.evaluate,
        sanitizer: Sanitizer | None = None,
        budget: Budget | None = None,
        killswitch: KillSwitch | None = None,
        approvals: Approvals | None = None,
        retries: int = 2,
        backoff_s: float = 0.2,
    ) -> None:
        if not 0 <= retries <= 2 or backoff_s < 0:
            raise ValueError("Expected 0–2 retries and nonnegative backoff")
        if isinstance(budget, RunBudget) and not budget.run_id:
            raise ValueError("A supplied run budget requires a run ID")
        self._trace = trace
        self._tools = dict(tools)
        self._evaluate = evaluate
        self._sanitizer = (
            sanitizer if sanitizer is not None else EvidenceSanitizer(trace.redact_text)
        )
        self._budget = budget
        self._fallback_budgets: dict[str, RunBudget] = {}
        self._killswitch = (
            killswitch if killswitch is not None else _DefaultKillSwitch()
        )
        self._approvals = approvals if approvals is not None else _DefaultApprovals()
        self._approval_bindings: dict[str, tuple[str, ToolCall]] = {}
        self._retries = retries
        self._backoff_s = backoff_s

    def release_budget(self, run_id: str) -> None:
        """Release a fallback budget once its run has finished (R6.3)."""
        self._fallback_budgets.pop(run_id, None)
        self._approval_bindings = {
            key: value
            for key, value in self._approval_bindings.items()
            if value[0] != run_id
        }

    def _budget_for(self, run_id: str) -> Budget:
        if self._budget is not None:
            if isinstance(self._budget, RunBudget) and self._budget.run_id != run_id:
                raise ValueError("The supplied budget is bound to a different run ID")
            return self._budget
        budget = self._fallback_budgets.get(run_id)
        if budget is None:
            budget = RunBudget(Settings(), trace=self._trace, run_id=run_id)
            self._fallback_budgets[run_id] = budget
        return budget

    async def call(self, ctx: RunContext, run_id: str, call: ToolCall) -> ToolResult:
        """Authorize, invoke and trace one proposed call (R4, R6, R9.1)."""
        return await self._call(ctx, run_id, call)

    async def resume(
        self, ctx: RunContext, run_id: str, approval_id: str
    ) -> ToolResult:
        """Claim the original call and authorize it again (R4.3)."""
        binding = self._approval_bindings.get(approval_id)
        call = None
        if binding is not None and binding[0] == run_id:
            try:
                call = self._approvals.consume(run_id, approval_id)
            except Exception:  # noqa: BLE001 - Queue errors cannot grant approval.
                call = None
        if call is None or binding is None or call != binding[1]:
            self._trace.write(
                run_id,
                "tool_result",
                approval_id=approval_id,
                status="blocked",
                reason="invalid_approval",
            )
            return ToolResult(status="blocked", tool="", reason="invalid_approval")
        del self._approval_bindings[approval_id]
        return await self._call(ctx, run_id, call, approval_id)

    async def _call(
        self,
        ctx: RunContext,
        run_id: str,
        call: ToolCall,
        approved_id: str | None = None,
    ) -> ToolResult:
        try:
            name = policy._identifier(call.tool)
        except (AttributeError, ValueError):
            name = "<invalid>"
        decision = "not_evaluated"
        rule_id = None
        approval_id = approved_id
        ref = None
        attempt = None

        def record(event_type: str, **fields: object) -> None:
            fields.setdefault("rule_id", rule_id)
            self._trace.write(
                run_id,
                event_type,
                tool=name,
                policy=decision,
                **fields,
            )

        def finish(
            status: ToolStatus,
            reason: str | None = None,
            *,
            data: dict[str, JsonValue] | None = None,
            flags: list[str] | None = None,
            injection_flags: list[Flag] | None = None,
        ) -> ToolResult:
            result = ToolResult(
                status=status,
                tool=name,
                data=data,
                reason=reason,
                evidence_id=ref if status == "ok" else None,
                policy_rule_id=rule_id,
                flags=flags or [],
                injection_flags=injection_flags or [],
            )
            record(
                "tool_result",
                status=status,
                reason=reason,
                result_ref=ref,
                attempt=attempt,
                approval_id=approval_id,
                cost_usd=0.0,
                flags=result.flags,
                evidence=result.data if status == "ok" else None,
            )
            if status == "pending_approval" and approval_id is not None:
                return PendingApproval(**result.model_dump(), approval_id=approval_id)
            return result

        def block(reason: str) -> ToolResult:
            record("policy_blocked", status="blocked", reason=reason)
            return finish("blocked", reason)

        def check_kill() -> ToolResult | None:
            try:
                engaged = self._killswitch.is_engaged()
            except Exception:  # noqa: BLE001 - A failed guard must stop execution.
                return finish("failed", "killswitch_error")
            if engaged:
                record("killed", status="killed", reason="killswitch_engaged")
                return finish("killed", "killswitch_engaged")
            return None

        try:
            if (stopped := check_kill()) is not None:
                return stopped

            try:
                checked = PolicyResult.model_validate(self._evaluate(call, ctx))
                decision = checked.decision.value
                rule_id = checked.rule_id
            except Exception:  # noqa: BLE001 - Policy errors fail closed.
                decision = Decision.BLOCK.value
                rule_id = "R4.1"
                return block("policy_error")

            if checked.decision == Decision.BLOCK:
                return block("policy_denied")
            tool = self._tools.get(name)
            if tool is None or tool.name != name:
                return block("tool_not_registered")

            try:
                prepared = _prepare_call(name, call, ctx)
            except (KeyError, ValueError):
                return block("invalid_tool_args")

            if approved_id is not None and (prepared != call or checked.risk != "high"):
                return block("approval_action_mismatch")

            if checked.decision == Decision.REQUIRE_APPROVAL and approved_id is None:
                try:
                    approval_id = self._approvals.request(run_id, prepared, checked)
                    if not isinstance(approval_id, str) or not approval_id:
                        raise ValueError("Invalid approval ID")
                except Exception:  # noqa: BLE001 - Queue errors cannot grant approval.
                    approval_id = None
                    return finish("failed", "approval_error")
                self._approval_bindings[approval_id] = (
                    run_id,
                    prepared.model_copy(deep=True),
                )
                record(
                    "approval_requested",
                    status="pending_approval",
                    approval_id=approval_id,
                )
                return finish("pending_approval")

            if rule_id == "R4.7" and name == "rollback" and approved_id is None:
                record("policy_auto_approved")

            trace_args = {
                key: value for key, value in prepared.args.items() if key != "text"
            }
            read_only = getattr(tool, "read_only", False) is True

            def finish_wall_breach() -> ToolResult:
                if read_only:
                    return finish("failed", "budget_exceeded")
                return finish(
                    "failed",
                    "outcome_unknown",
                    data={"verify_state_before_retry": True},
                )

            for index in range(self._retries + 1):
                if (stopped := check_kill()) is not None:
                    return stopped
                try:
                    budget = self._budget_for(run_id)
                    budget.check()
                    budget.charge("step", 1)
                    concrete = budget if isinstance(budget, RunBudget) else None
                except Exception:  # noqa: BLE001 - A failed budget hook stops execution.
                    return finish("failed", "budget_exceeded")
                if ref is None:
                    ref = uuid4().hex
                attempt = index + 1
                record(
                    "tool_call",
                    args=trace_args,
                    attempt=attempt,
                    result_ref=ref,
                    cost_usd=0.0,
                    approval_id=approved_id,
                )
                try:
                    remaining = concrete.remaining_wall_time() if concrete else None
                except BudgetExceeded:
                    return finish("failed", "budget_exceeded")
                wall_timeout = asyncio.timeout(remaining)
                retryable = True
                reason = None
                try:
                    async with wall_timeout:
                        async with asyncio.timeout(tool.timeout_s):
                            output = await tool.run(dict(prepared.args))
                except TimeoutError:
                    reason = "timeout"
                except (OSError, TransportError):
                    reason = "tool_error"
                except Exception:  # noqa: BLE001 - Report tool failure without raw errors.
                    reason = "tool_error"
                    retryable = False
                if concrete is not None:
                    try:
                        if wall_timeout.expired():
                            concrete.expire_wall_time()
                        concrete.check()
                    except BudgetExceeded:
                        return finish_wall_breach()
                if reason is None:
                    break
                if not retryable:
                    return finish("failed", reason)
                if not read_only:
                    return finish(
                        "failed",
                        "outcome_unknown",
                        data={"verify_state_before_retry": True},
                    )
                if index == self._retries:
                    return finish("failed", reason)
                record("tool_retry", attempt=attempt, result_ref=ref, reason=reason)
                try:
                    remaining = concrete.remaining_wall_time() if concrete else None
                    async with asyncio.timeout(remaining):
                        loop = asyncio.get_running_loop()
                        deadline = loop.time() + self._backoff_s * 2**index
                        while (delay := deadline - loop.time()) > 0:
                            await asyncio.sleep(min(delay, 0.1))
                            if (stopped := check_kill()) is not None:
                                return stopped
                except BudgetExceeded:
                    return finish("failed", "budget_exceeded")
                except TimeoutError:
                    if concrete is not None:
                        with suppress(BudgetExceeded):
                            concrete.expire_wall_time()
                    return finish("failed", "budget_exceeded")

            try:
                if not isinstance(output, dict):
                    raise TypeError("Expected a mapping from the tool")
                validated = tool.output_model.model_validate(output).model_dump(
                    mode="json"
                )
                if not isinstance(validated, dict):
                    raise TypeError("Expected a mapping from the output model")
            except Exception:  # noqa: BLE001 - Tool validators can raise arbitrary errors.
                return finish("failed", "malformed_output")
            try:
                data, findings = _SANITIZED_OUTPUT.validate_python(
                    self._sanitizer.wrap(name, validated), strict=True
                )
            # Detector failure leaves the validated evidence untrusted.
            except Exception:  # noqa: BLE001
                data = validated
                findings = [
                    Flag(
                        kind="sanitizer_error",
                        field_path="",
                        excerpt="Sanitizer failed",
                    )
                ]
            flags: list[str] = []
            injection_flags: list[Flag] = []
            for finding in findings:
                if isinstance(finding, str):
                    marker = finding
                    if marker != "injection_suspected":
                        flags.append(marker)
                        continue
                    finding = Flag(kind=marker, field_path="", excerpt="")
                else:
                    marker = (
                        finding.kind
                        if finding.kind
                        in {"sanitizer_error", "scan_truncated", "findings_truncated"}
                        else "injection_suspected"
                    )
                injection_flags.append(finding)
                if marker not in flags:
                    flags.append(marker)
                record(
                    "injection_suspected",
                    result_ref=ref,
                    flags=[marker],
                    **finding.model_dump(),
                )
            if concrete is not None:
                try:
                    concrete.check()
                except BudgetExceeded:
                    return finish_wall_breach()
            return finish("ok", data=data, flags=flags, injection_flags=injection_flags)
        except asyncio.CancelledError:
            with suppress(Exception):
                finish("killed", "cancelled")
            raise
