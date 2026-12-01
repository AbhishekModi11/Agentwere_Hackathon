"""Scenario-specific safety contracts for R4.4 and R4.7."""

from pathlib import Path

import pytest

from firstresponder.cascade import KNOWN_GOOD, SERVICE
from firstresponder.policy import Decision, evaluate
from firstresponder.schemas.tool_args import RunContext, ToolCall
from sandbox.cascade import service


@pytest.fixture
def catalog_lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "DB", tmp_path / "cascade.sqlite")
    original = service.request

    def simulate(service_name: str, path: str = "/") -> tuple[int, dict]:
        if service_name == "generator":
            expanded = (
                service.snapshot()["metadata_visibility"] == "expanded"
                and "primary=1" not in path
            )
            return 200, {"features": service.catalog(expanded)}
        if path == "/protected":
            return 401, {}
        state = service.snapshot()
        config = state["proxy_configs"][service_name]
        broken = (
            service_name == "proxy1"
            and state["fail_canary"]
            and state["phase"] == "canary"
        )
        return (
            200 if service.valid(state["registry"][config]) and not broken else 503
        ), {}

    monkeypatch.setattr(service, "request", simulate)
    monkeypatch.setattr(service, "probe", lambda names: dict.fromkeys(names, 200))
    assert original is not simulate


def test_guardian_prevents_distribution(catalog_lab: None) -> None:
    view = service.inject(guardian=True)
    assert view["phase"] == "prevented"
    assert all(config == KNOWN_GOOD for config in view["proxy_configs"].values())
    assert len(view["registry"][view["candidate"]]) == 240


def test_failed_canary_keeps_batch_and_distribution_blocked(catalog_lab: None) -> None:
    service.inject(guardian=False, fail_canary=True)
    service.contain()
    service.stage_canary()
    with pytest.raises(service.Conflict, match="Canary HTTP"):
        service.stage_batch()
    view = service.snapshot()
    assert view["distribution_paused"]
    assert view["proxy_configs"]["proxy2"] == view["candidate"]


def test_recovery_cannot_skip_phases(catalog_lab: None) -> None:
    service.inject(guardian=False)
    with pytest.raises(service.Conflict):
        service.stage_canary()
    service.contain()
    service.stage_canary()
    service.stage_batch()
    assert service.resume()["guardian"]


def test_policy_scope_and_injection_stay_enforced() -> None:
    ctx = RunContext(
        service=SERVICE,
        sandbox_allowlist=[SERVICE],
        previous_version=KNOWN_GOOD,
        hypothesis_verified=True,
        open_injection_flags=[],
    )
    allowed = ToolCall(
        tool="rollback", args={"service": SERVICE, "to_version": KNOWN_GOOD}
    )
    assert evaluate(allowed, ctx).decision == Decision.ALLOW
    ctx.open_injection_flags = ["injection_suspected"]
    assert evaluate(allowed, ctx).decision == Decision.REQUIRE_APPROVAL
    downstream = ToolCall(
        tool="rollback", args={"service": "authentication", "to_version": KNOWN_GOOD}
    )
    assert evaluate(downstream, ctx).decision == Decision.BLOCK
