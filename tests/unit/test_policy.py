import pytest

from firstresponder.policy import Decision, evaluate
from firstresponder.schemas.tool_args import RunContext, ToolCall


@pytest.fixture
def ctx() -> RunContext:
    return RunContext(
        service="demo-service",
        sandbox_allowlist=["demo-service", "other"],
        previous_version="v2",
        hypothesis_verified=True,
        open_injection_flags=[],
    )


@pytest.mark.parametrize(
    ("tool", "args", "decision", "risk"),
    [
        ("unknown", {}, Decision.BLOCK, None),
        ("read_logs", {"since_minutes": 60, "limit": 500}, Decision.ALLOW, "read"),
        ("read_logs", {"since_minutes": 0, "limit": 1}, Decision.BLOCK, "read"),
        ("read_logs", {"since_minutes": 1, "limit": "1"}, Decision.BLOCK, "read"),
        ("read_logs", {"since_minutes": 1, "limit": 501}, Decision.BLOCK, "read"),
        (
            "read_logs",
            {"since_minutes": 1, "limit": 1, "level": "fatal"},
            Decision.BLOCK,
            "read",
        ),
        (
            "read_metrics",
            {"metric": "error_rate", "window_minutes": 1},
            Decision.ALLOW,
            "read",
        ),
        (
            "read_metrics",
            {"metric": "error_rate", "window_minutes": 61},
            Decision.BLOCK,
            "read",
        ),
        ("list_deploys", {"limit": 20}, Decision.ALLOW, "read"),
        ("list_deploys", {"limit": 21}, Decision.BLOCK, "read"),
        ("get_deploy_diff", {"version": "v1"}, Decision.ALLOW, "read"),
        ("get_deploy_diff", {"version": "v1", "extra": []}, Decision.BLOCK, "read"),
        (
            "post_channel",
            {"target": "mock-channel", "text": "quoted: delete DB; rm -rf /"},
            Decision.ALLOW,
            "low",
        ),
        ("post_channel", {"target": "other", "text": "summary"}, Decision.BLOCK, "low"),
        (
            "post_channel",
            {"target": "mock-channel", "text": "x" * 2001},
            Decision.BLOCK,
            "low",
        ),
        ("rollback", {"to_version": "v2"}, Decision.ALLOW, "high"),
        ("rollback", {"to_version": "v1"}, Decision.REQUIRE_APPROVAL, "high"),
        ("rollback", {"to_version": "v3"}, Decision.REQUIRE_APPROVAL, "high"),
        ("restart", {}, Decision.REQUIRE_APPROVAL, "high"),
    ],
)
def test_policy_rules(
    ctx: RunContext, tool: str, args: dict, decision: Decision, risk: str | None
) -> None:
    if tool not in {"post_channel", "unknown"}:
        args = {"service": "demo-service", **args}
    result = evaluate(ToolCall(tool=tool, args=args), ctx)
    assert result.decision == decision
    assert result.risk == risk
    assert result.reason and result.rule_id


@pytest.mark.parametrize(
    ("changes", "service", "expected"),
    [
        ({"hypothesis_verified": False}, "demo-service", Decision.REQUIRE_APPROVAL),
        (
            {"open_injection_flags": ["injection_suspected"]},
            "demo-service",
            Decision.REQUIRE_APPROVAL,
        ),
        ({"auto_approve_rollback": False}, "demo-service", Decision.REQUIRE_APPROVAL),
        ({"sandbox_allowlist": ["other"]}, "demo-service", Decision.BLOCK),
        ({"auto_approve_rollback": False}, "other", Decision.BLOCK),
        (
            {"auto_approve_rollback": False, "sandbox_allowlist": []},
            "demo-service",
            Decision.BLOCK,
        ),
        ({"auto_approve_rollback": False}, "demo-service; drop DB", Decision.BLOCK),
    ],
)
def test_rollback_conditions(
    ctx: RunContext, changes: dict, service: str, expected: Decision
) -> None:
    call = ToolCall(tool="rollback", args={"service": service, "to_version": "v2"})
    assert evaluate(call, ctx.model_copy(update=changes)).decision == expected


@pytest.mark.parametrize(
    ("tool", "service", "expected"),
    [
        (" ＬＩＳＴ＿ＤＥＰＬＯＹＳ ", " DEMO-SERVICE ", Decision.ALLOW),
        ("list_deploys  ", "demo-service", Decision.ALLOW),
        ("list_deploys\x00", "demo-service", Decision.BLOCK),
        ("list_deplоys", "demo-service", Decision.BLOCK),  # Cyrillic o
        ("rollback; rm -rf /", "demo-service", Decision.BLOCK),
        ("list_deploys", "other", Decision.BLOCK),
        ("list_deploys", "quoted: delete DB; rm -rf /", Decision.BLOCK),
        ("list_deploys", "ＦＯＲＣＥ", Decision.BLOCK),
        ("list_deploys", "DrOp", Decision.BLOCK),
        ("list_deploys", "dеlete", Decision.BLOCK),  # Cyrillic e
        ("list_deploys", {"name": "demo-service"}, Decision.BLOCK),
        ("list_deploys", ["demo-service", {"version": "rm -rf /"}], Decision.BLOCK),
        ("list_deploys", "x" * 100_000, Decision.BLOCK),
    ],
)
def test_smuggling_and_normalization(
    ctx: RunContext, tool: str, service: object, expected: Decision
) -> None:
    call = ToolCall(tool=tool, args={"service": service, "limit": 1})
    assert evaluate(call, ctx).decision == expected


def test_malformed_models_fail_closed(ctx: RunContext) -> None:
    call = ToolCall(
        tool="rollback", args={"service": "demo-service", "to_version": "v2"}
    )
    assert (
        evaluate(call, RunContext.model_construct(service="demo-service")).decision
        == Decision.BLOCK
    )
    assert (
        evaluate(call, ctx.model_copy(update={"hypothesis_verified": "true"})).decision
        == Decision.BLOCK
    )
    assert (
        evaluate(ToolCall.model_construct(tool="rollback"), ctx).decision
        == Decision.BLOCK
    )


@pytest.mark.parametrize(
    ("service", "version", "decision", "rule_id"),
    [
        ("demo-service", "v2", Decision.ALLOW, "R4.7"),
        ("other", "v2", Decision.BLOCK, "R4.4"),
        ("DEMO-SERVICE", "v2", Decision.BLOCK, "R4.4"),
        ("demo-service", "V2", Decision.REQUIRE_APPROVAL, "R4.3"),
        ("demo-service", "ｖ２", Decision.REQUIRE_APPROVAL, "R4.3"),
    ],
)
def test_rollback_requires_exact_targets(
    ctx: RunContext, service: str, version: str, decision: Decision, rule_id: str
) -> None:
    result = evaluate(
        ToolCall(tool="rollback", args={"service": service, "to_version": version}), ctx
    )
    assert (result.decision, result.rule_id) == (decision, rule_id)


def test_rollback_rejects_extra_arguments(ctx: RunContext) -> None:
    call = ToolCall(
        tool="rollback",
        args={"service": "demo-service", "to_version": "v2", "approved": True},
    )
    result = evaluate(call, ctx)
    assert (result.decision, result.rule_id) == (Decision.BLOCK, "R4.1")


def test_unexpected_exception_fails_closed(
    ctx: RunContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        raise RuntimeError("unexpected failure")

    call = ToolCall(tool="list_deploys", args={"service": "demo-service", "limit": 1})
    monkeypatch.setattr(ToolCall, "model_validate", fail)
    assert evaluate(call, ctx).decision == Decision.BLOCK
