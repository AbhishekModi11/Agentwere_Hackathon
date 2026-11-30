"""Validated model proposals for investigation and remediation (R2, R3, R6.4)."""

from typing import Literal

from pydantic import Field

from firstresponder.schemas.tool_args import StrictModel


class Hypothesis(StrictModel):
    kind: Literal["config_error", "other"]
    version: str | None = Field(default=None, max_length=128)
    cause: str = Field(min_length=1, max_length=500)
    confidence: float = Field(ge=0, le=1, allow_inf_nan=False)
    evidence_ids: list[str] = Field(min_length=1, max_length=8)


class HypothesisProposal(StrictModel):
    hypotheses: list[Hypothesis] = Field(max_length=5)


class DecisionProposal(StrictModel):
    action: Literal["rollback", "escalate"]
