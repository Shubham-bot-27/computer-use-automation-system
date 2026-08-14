import pytest

from src.artifact.schema import ActionType, RiskClass
from src.safety.allowlist import (
    AllowlistViolation,
    check_action,
    check_navigation,
    check_risk,
    default_mockapp_allowlist,
)

CFG = default_mockapp_allowlist("http://127.0.0.1:5055")


@pytest.mark.parametrize("path", [
    "/", "/members/search", "/members/10234",
    "/members/10234/open-sub-account", "/members/10234/open-sub-account/confirm",
    "/session-expired", "/reauth",
])
def test_allowed_routes_pass(path):
    check_navigation(CFG, f"http://127.0.0.1:5055{path}")


def test_disallowed_domain_rejected():
    with pytest.raises(AllowlistViolation, match="not in allowlist"):
        check_navigation(CFG, "http://evil.example.com/members/10234")


def test_disallowed_route_rejected():
    with pytest.raises(AllowlistViolation, match="does not match"):
        check_navigation(CFG, "http://127.0.0.1:5055/admin/wipe-database")


def test_action_type_gate():
    check_action(CFG, ActionType.CLICK)


def test_safe_action_proceeds_without_confirmation():
    assert check_risk(CFG, RiskClass.SAFE_REVERSIBLE) == "proceed"


def test_risky_action_requires_confirmation_by_default():
    assert check_risk(CFG, RiskClass.RISKY_IRREVERSIBLE) == "requires_confirmation"


def test_risky_action_blocked_when_policy_is_block():
    from src.safety.allowlist import AllowlistConfig
    blocking_cfg = AllowlistConfig(
        allowlist_id="strict", allowed_domains=["127.0.0.1:5055"], risky_action_policy="block",
    )
    with pytest.raises(AllowlistViolation, match="blocked by policy"):
        check_risk(blocking_cfg, RiskClass.RISKY_IRREVERSIBLE)
