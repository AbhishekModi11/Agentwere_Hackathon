"""Gateway results and evidence metadata (R6, R9)."""

from typing import Literal

from pydantic import BaseModel, Field, JsonValue

ToolStatus = Literal["ok", "blocked", "pending_approval", "failed", "killed"]


class ToolResult(BaseModel):
    """Outcome of one gateway request (R6, R9)."""

    status: ToolStatus
    tool: str
    data: dict[str, JsonValue] | None = None
    reason: str | None = None
    evidence_id: str | None = None
    policy_rule_id: str | None = None
    flags: list[str] = Field(default_factory=list)
