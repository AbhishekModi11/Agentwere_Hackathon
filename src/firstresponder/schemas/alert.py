"""Webhook payload schema (R1.3)."""

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class Alert(BaseModel):
    """Validated sandbox alert with an optional untrusted message (R1.3)."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    service: str = Field(min_length=1)
    metric: str = Field(min_length=1)
    value: float = Field(allow_inf_nan=False, strict=True)
    threshold: float = Field(allow_inf_nan=False, strict=True)
    window_seconds: int = Field(gt=0, strict=True)
    fired_at: AwareDatetime
    source: str = Field(min_length=1)
    message: str | None = Field(default=None, max_length=500)
