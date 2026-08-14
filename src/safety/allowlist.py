"""Explicit, configurable allowlist - a hard gate on every action, both in
discovery (LLM proposes an action) and replay (artifact declares one).

Enforcement point: every navigate/click/type/etc. must pass `check()` before the
surface executes it. A denial is not a soft warning - the caller must treat it as
a hard stop or an escalation trigger, never as an ignorable log line.
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

from pydantic import BaseModel, Field

from src.artifact.schema import ActionType, RiskClass


class AllowlistViolation(Exception):
    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


class AllowlistConfig(BaseModel):
    allowlist_id: str
    allowed_domains: list[str] = Field(..., description="Exact host:port or host entries. No wildcards - explicit list.")
    allowed_route_patterns: list[str] = Field(
        default_factory=lambda: [r"^/.*$"], description="Regex patterns applied to the URL path."
    )
    allowed_actions: list[ActionType] = Field(default_factory=lambda: list(ActionType))
    risky_action_policy: str = Field(
        "confirm", description="How risky_irreversible steps are handled: 'block' | 'confirm'."
    )


def check_navigation(cfg: AllowlistConfig, url: str) -> None:
    parsed = urlparse(url)
    host = parsed.netloc
    if host not in cfg.allowed_domains:
        raise AllowlistViolation(f"domain {host!r} not in allowlist {cfg.allowed_domains}")
    if not any(re.match(p, parsed.path or "/") for p in cfg.allowed_route_patterns):
        raise AllowlistViolation(f"path {parsed.path!r} does not match any allowed route pattern")


def check_action(cfg: AllowlistConfig, action: ActionType) -> None:
    if action not in cfg.allowed_actions:
        raise AllowlistViolation(f"action type {action!r} not in allowlist {cfg.allowed_actions}")


def check_risk(cfg: AllowlistConfig, risk_class: RiskClass) -> str:
    """Returns 'proceed' or 'requires_confirmation'. Never silently allows risky
    actions to proceed unattended - that is a deliberate, conservative default."""
    if risk_class != RiskClass.RISKY_IRREVERSIBLE:
        return "proceed"
    if cfg.risky_action_policy == "block":
        raise AllowlistViolation("risky_irreversible actions are blocked by policy for this allowlist")
    return "requires_confirmation"


def default_mockapp_allowlist(base_url: str) -> AllowlistConfig:
    host = urlparse(base_url).netloc
    return AllowlistConfig(
        allowlist_id="mockapp_default",
        allowed_domains=[host],
        allowed_route_patterns=[r"^/(members(/.*)?|session-expired|reauth)?$"],
        allowed_actions=list(ActionType),
        risky_action_policy="confirm",
    )
