"""Decide whether a proposed tool call may run (R4.1–R4.5, R4.7)."""

import re
import unicodedata
from enum import Enum
from typing import Literal

from pydantic import BaseModel

from firstresponder.schemas.tool_args import (
    GetDeployDiffArgs,
    ListDeploysArgs,
    PostChannelArgs,
    ReadLogsArgs,
    ReadMetricsArgs,
    RollbackArgs,
    RunContext,
    ServiceArgs,
    StrictModel,
    ToolCall,
)


class Decision(str, Enum):
    ALLOW = "allow"
    REQUIRE_APPROVAL = "require_approval"
    BLOCK = "block"


Risk = Literal["read", "low", "high"]


class PolicyResult(BaseModel):
    decision: Decision
    reason: str
    risk: Risk | None
    rule_id: str


_TOOLS: dict[str, tuple[type[StrictModel], Risk]] = {
    "read_logs": (ReadLogsArgs, "read"),
    "read_metrics": (ReadMetricsArgs, "read"),
    "list_deploys": (ListDeploysArgs, "read"),
    "get_current_version": (ServiceArgs, "read"),
    "get_deploy_diff": (GetDeployDiffArgs, "read"),
    "post_channel": (PostChannelArgs, "low"),
    "rollback": (RollbackArgs, "high"),
    "restart": (ServiceArgs, "high"),
}
_IDENTIFIER_FIELDS = {"service", "version", "to_version", "target", "level", "metric"}
_IDENTIFIER = re.compile(r"[a-z0-9][a-z0-9_.-]*")
_DESTRUCTIVE = re.compile(r"delete|drop|force|rm\s+-rf")


class _DestructiveIdentifier(ValueError):
    pass


def _identifier(raw: str) -> str:
    """Normalize and validate identifier characters (R4.1, R4.2)."""
    if len(raw) > 256:
        raise ValueError("Identifier is too long")
    normalized = unicodedata.normalize("NFKC", raw).strip().lower()
    if _DESTRUCTIVE.search(normalized):
        raise _DestructiveIdentifier
    if len(normalized) > 256 or not _IDENTIFIER.fullmatch(normalized):
        raise ValueError("Invalid identifier")
    return normalized


def evaluate(call: ToolCall, ctx: RunContext) -> PolicyResult:
    """Evaluate structured arguments against trusted run context (R4.1–R4.5, R4.7)."""
    risk: Risk | None = None
    try:
        call = ToolCall.model_validate(call)
        ctx = RunContext.model_validate(ctx)
        tool = _identifier(call.tool)
        if tool not in _TOOLS:
            return PolicyResult(
                decision=Decision.BLOCK,
                reason="Tool is not allowlisted",
                risk=None,
                rule_id="R4.1",
            )
        schema, risk = _TOOLS[tool]
        args = schema.model_validate(
            {
                key: _identifier(value)
                if key in _IDENTIFIER_FIELDS and isinstance(value, str)
                else value
                for key, value in call.args.items()
            }
        )
        current_service = _identifier(ctx.service)
        _identifier(ctx.previous_version)
        for service in ctx.sandbox_allowlist:
            _identifier(service)

        if (isinstance(args, ServiceArgs) and args.service != current_service) or (
            tool == "get_current_version" and call.args["service"] != ctx.service
        ):
            return PolicyResult(
                decision=Decision.BLOCK,
                reason="Target differs from run service",
                risk=risk,
                rule_id="R4.4",
            )
        if isinstance(args, RollbackArgs):
            proposed_service = call.args["service"]
            if (
                proposed_service != ctx.service
                or proposed_service not in ctx.sandbox_allowlist
            ):
                return PolicyResult(
                    decision=Decision.BLOCK,
                    reason="Rollback target must exactly match the allowlisted run service",
                    risk=risk,
                    rule_id="R4.4",
                )
            if (
                ctx.auto_approve_rollback
                and call.args["to_version"] == ctx.previous_version
                and ctx.hypothesis_verified
                and not ctx.open_injection_flags
            ):
                return PolicyResult(
                    decision=Decision.ALLOW,
                    reason="Rollback meets automatic approval conditions",
                    risk=risk,
                    rule_id="R4.7",
                )
        if risk == "high":
            return PolicyResult(
                decision=Decision.REQUIRE_APPROVAL,
                reason="Human approval is required",
                risk=risk,
                rule_id="R4.3",
            )
        return PolicyResult(
            decision=Decision.ALLOW,
            reason="Tool and arguments are allowlisted",
            risk=risk,
            rule_id="R4.5" if risk == "low" else "R4.1",
        )
    except _DestructiveIdentifier:
        return PolicyResult(
            decision=Decision.BLOCK,
            reason="Destructive pattern in identifier",
            risk=risk,
            rule_id="R4.2",
        )
    except Exception:  # noqa: BLE001 - Unhandled policy errors must fail closed.
        return PolicyResult(
            decision=Decision.BLOCK,
            reason="Policy evaluation failed or input is invalid",
            risk=risk,
            rule_id="R4.1",
        )
