"""Structured trace records (R9.1, R9.2)."""

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, JsonValue


class TraceEvent(BaseModel):
    """One timestamped event in an incident run (R9.1)."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    ts: AwareDatetime
    run_id: str
    seq: int = Field(ge=1)
    type: str
    state: str | None = None
    tool: str | None = None
    args: dict[str, JsonValue] | None = None
    result_ref: str | None = None
    policy: str | None = None
    cost_usd: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    flags: list[str] | None = None
    kind: str | None = None
    limit: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    used: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    field_path: str | None = None
    excerpt: str | None = None
    status: str | None = None
    reason: str | None = None
    attempt: int | None = Field(default=None, ge=1)
    rule_id: str | None = None
    approval_id: str | None = None
    evidence: dict[str, JsonValue] | None = None
    evidence_truncated: bool | None = None
