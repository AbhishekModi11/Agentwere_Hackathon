"""Test the exact service binding for the health read (R4.1, R4.4)."""

import pytest

from firstresponder.policy import Decision, evaluate
from firstresponder.schemas.tool_args import RunContext, ToolCall


@pytest.mark.parametrize(
    ("args", "decision"),
    [
        ({"service": "demo-service"}, Decision.ALLOW),
        ({"service": "different"}, Decision.BLOCK),
        ({"service": "DEMO-SERVICE"}, Decision.BLOCK),
        ({"service": "demo-service", "path": "/other"}, Decision.BLOCK),
        ({"service": 123}, Decision.BLOCK),
    ],
)
def test_current_version_binding(args, decision):
    context = RunContext(
        service="demo-service",
        sandbox_allowlist=["demo-service"],
        previous_version="v1",
        hypothesis_verified=False,
        open_injection_flags=[],
    )
    assert (
        evaluate(ToolCall(tool="get_current_version", args=args), context).decision
        == decision
    )
