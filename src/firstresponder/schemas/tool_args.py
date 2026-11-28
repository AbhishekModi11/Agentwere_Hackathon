"""Strict schemas for the tool and argument allowlist (R4.1, R4.4, R4.7)."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


class StrictModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, revalidate_instances="always"
    )


class ToolCall(StrictModel):
    tool: str
    args: dict[str, object]


class RunContext(StrictModel):
    service: str
    sandbox_allowlist: list[str]
    previous_version: str
    hypothesis_verified: bool
    open_injection_flags: list[Annotated[str, Field(min_length=1)]]
    auto_approve_rollback: bool = True


class ServiceArgs(StrictModel):
    service: str


class ReadLogsArgs(ServiceArgs):
    since_minutes: Annotated[int, Field(ge=1, le=60)]
    limit: Annotated[int, Field(ge=1, le=500)]
    level: Literal["debug", "info", "warn", "error"] | None = None


class ReadMetricsArgs(ServiceArgs):
    metric: Literal["error_rate", "latency_p95", "request_rate"]
    window_minutes: Annotated[int, Field(ge=1, le=60)]


class ListDeploysArgs(ServiceArgs):
    limit: Annotated[int, Field(ge=1, le=20)]


class GetDeployDiffArgs(ServiceArgs):
    version: str


class PostChannelArgs(StrictModel):
    target: Literal["mock-channel"]
    text: Annotated[str, Field(max_length=2000)]


class RollbackArgs(ServiceArgs):
    to_version: str
