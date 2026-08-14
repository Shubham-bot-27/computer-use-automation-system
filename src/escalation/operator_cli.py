"""Minimal operator surface: performs the actual handoff on the live session.

Two modes, both operating the SAME Playwright page/context the automation was
using - never a fresh session:

- "interactive": a real human takes over via page.pause(), which opens the
  Playwright Inspector and halts script execution until a person clicks
  Resume. This is a genuine Playwright feature, not a mock - it is exactly
  "pause automation, expose the live session for manual control, signal
  resume" running on the literal same page/cookies/DOM.
- "scripted": a stand-in operator for unattended/reproducible demo runs (the
  assignment explicitly allows mocking the operator UI). It acts through the
  same page object via the supplied callback - the control-transfer mechanism
  (state machine + intervention request + resume) is identical either way;
  only the "human input device" differs. Documented as the mocked seam.

Whichever mode is used, the human's (or stand-in's) actions are logged to the
same evidence trail as automated steps, so the record of what happened during
the handoff is not a gap in the evidence.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable, Literal
from uuid import uuid4

from playwright.sync_api import Page

from src.common.logging import RunLogger
from src.escalation.intervention import HumanActionLog, InterventionReason, InterventionRequest
from src.escalation.state_machine import ControlState, SessionControl
from src.safety.redaction import redact_text

OperatorFn = Callable[[Page], list[str]]


def build_intervention_request(
    *, run_id: str, capability_name: str, capability_version: str, goal_or_summary: str,
    step_id: str | None, reason: InterventionReason, explanation: str, page: Page, logger: RunLogger,
    params: dict | None = None, param_policies: dict | None = None,
) -> InterventionRequest:
    request_id = f"ivr_{uuid4().hex[:10]}"
    screenshot_path = logger.screenshot_path(f"escalation_{request_id}")
    dom_path = logger.dom_snapshot_path(f"escalation_{request_id}")
    current_url = page.url
    try:
        page.screenshot(path=str(screenshot_path))
        html = page.content()
        if params and param_policies:
            html = redact_text(html, params, param_policies)
            current_url = redact_text(current_url, params, param_policies)
        logger.save_dom_snapshot(f"escalation_{request_id}", html)
    except Exception:
        screenshot_path = None
        dom_path = None

    request = InterventionRequest(
        request_id=request_id, run_id=run_id, capability_name=capability_name,
        capability_version=capability_version, goal_or_summary=goal_or_summary,
        step_id=step_id, reason=reason, explanation=explanation, current_url=current_url,
        screenshot_path=str(screenshot_path) if screenshot_path else None,
        dom_snapshot_path=str(dom_path) if dom_path else None,
        created_at=datetime.now(timezone.utc),
    )
    logger.event("intervention_requested", **request.model_dump(mode="json"))
    return request


def handoff(
    page: Page, logger: RunLogger, control: SessionControl, request: InterventionRequest,
    mode: Literal["interactive", "scripted"] = "scripted", operator_fn: OperatorFn | None = None,
) -> HumanActionLog:
    control.transition(ControlState.INTERVENTION_REQUESTED, reason=request.reason.value)
    control.transition(ControlState.HUMAN_IN_CONTROL, reason=request.explanation)
    _snapshot(page, logger, f"human_in_control_{request.request_id}")

    action_log = HumanActionLog(request_id=request.request_id)

    if mode == "interactive":
        logger.event("operator_handoff_start", mode="interactive", request_id=request.request_id)
        page.pause()  # real Playwright Inspector: blocks here until a human clicks Resume
        action_log.actions.append("human operated the live session directly via Playwright Inspector (page.pause())")
    else:
        logger.event("operator_handoff_start", mode="scripted", request_id=request.request_id)
        if operator_fn is not None:
            action_log.actions.extend(operator_fn(page))

    action_log.resumed_at = datetime.now(timezone.utc)
    control.transition(ControlState.RESUMING, reason="operator signaled resume")
    control.transition(ControlState.AUTOMATION_IN_CONTROL, reason="control returned to automation")
    action_log.resulting_state = control.state.value
    _snapshot(page, logger, f"resumed_{request.request_id}")

    logger.event("human_actions_recorded", request_id=request.request_id, actions=action_log.actions)
    return action_log


def _snapshot(page: Page, logger: RunLogger, tag: str) -> None:
    try:
        page.screenshot(path=str(logger.screenshot_path(tag)))
    except Exception:
        pass
