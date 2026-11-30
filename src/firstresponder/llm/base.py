"""Model boundary for structured incident proposals (R6.4)."""

from typing import Protocol, TypeVar

from pydantic import BaseModel

from firstresponder.budget import Budget

Proposal = TypeVar("Proposal", bound=BaseModel)


class LLMFailure(Exception):
    """Report a fixed diagnostic suitable for the incident trace (R6.4)."""


class LLMClient(Protocol):
    async def complete(
        self,
        schema: type[Proposal],
        system: str,
        evidence: str,
        budget: Budget,
    ) -> Proposal: ...
