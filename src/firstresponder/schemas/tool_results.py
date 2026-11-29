"""Gateway results and evidence metadata (R6, R9)."""

from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    FiniteFloat,
    JsonValue,
    RootModel,
    field_validator,
)

from firstresponder.sanitizer import Flag, wrap_for_prompt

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
    injection_flags: list[Flag] = Field(default_factory=list)

    @property
    def untrusted_prompt(self) -> str | None:
        """Frame available evidence for model consumers (R5.1)."""
        if self.data is None:
            return None
        return wrap_for_prompt(self.tool, self.data, self.injection_flags)


class ToolErrorCode(StrEnum):
    NOT_FOUND = "not_found"
    UNSUPPORTED_WINDOW = "unsupported_window"
    RESPONSE_TOO_LARGE = "response_too_large"
    UPSTREAM_UNAVAILABLE = "upstream_unavailable"
    INVALID_ARGUMENT = "invalid_argument"


class _Payload(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    truncated: bool


class ToolError(_Payload):
    """Expected failure with a fixed code and no upstream diagnostics (R6.2)."""

    error: ToolErrorCode = Field(strict=False)


class LogLine(BaseModel):
    model_config = ConfigDict(extra="allow", strict=True)
    __pydantic_extra__: dict[str, JsonValue] = Field(init=False)

    timestamp: str
    version: str
    event: str
    status: int = Field(ge=100, le=599)

    @field_validator("timestamp")
    @classmethod
    def validate_timestamp(cls, value: str) -> str:
        if datetime.fromisoformat(value).utcoffset() is None:
            raise ValueError("Expected a timestamp with a UTC offset")
        return value


class LogsPayload(_Payload):
    logs: list[LogLine]


class MetricsPayload(_Payload):
    metric: Literal["error_rate", "latency_p95", "request_rate"]
    window_minutes: Literal[1]
    value: FiniteFloat | None


class DeployEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    version: str
    timestamp: str
    author: str
    commit_message: str


class DeploysPayload(_Payload):
    deploys: list[DeployEntry]


class DiffPayload(_Payload):
    version: str
    diff: str


class ChannelPayload(_Payload):
    posted: Literal[True]


class LogsOutput(RootModel[LogsPayload | ToolError]):
    pass


class MetricsOutput(RootModel[MetricsPayload | ToolError]):
    pass


class DeploysOutput(RootModel[DeploysPayload | ToolError]):
    pass


class DiffOutput(RootModel[DiffPayload | ToolError]):
    pass


class ChannelOutput(RootModel[ChannelPayload | ToolError]):
    pass
