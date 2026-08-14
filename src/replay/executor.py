"""Deterministic replay executor: given a CapabilityArtifact and input params,
replays it with no LLM in the decision loop. Every branch point (business
outcome vs. recoverable vs. hard failure) is driven by declared classifiers and
declared checkpoints - never by asking a model what happened.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Union
from urllib.parse import urlparse

from playwright.sync_api import Page, sync_playwright
from playwright.sync_api import TimeoutError as PWTimeoutError

from src.artifact.schema import (
    ActionType,
    CapabilityArtifact,
    Checkpoint,
    CheckpointKind,
    LiteralValue,
    OutcomeClassifier,
    ParamRef,
    RecoveryAction,
    RecoveryActionType,
    Step,
)
from src.common.logging import RunLogger, new_run_id
from src.escalation.intervention import InterventionReason
from src.escalation.operator_cli import build_intervention_request, handoff
from src.escalation.state_machine import ControlState, SessionControl
from src.replay.classifiers import find_matching_classifier
from src.replay.locator import LocatorResolutionError, resolve_locator_stack, substitute_params
from src.replay.result import ReplayResult, ReplayStatus
from src.safety.allowlist import AllowlistConfig, AllowlistViolation, check_action, check_navigation, check_risk
from src.safety.redaction import redact_params, redact_text

MAX_RECOVERY_ATTEMPTS_PER_STEP = 5


class EscalationContext:
    """Bundles what's needed to raise and hand off an intervention mid-replay.
    Optional: a replay with no escalation_ctx simply hard-fails on a risky step
    that would otherwise require confirmation, rather than escalating - useful
    for non-interactive CI runs that must never pause."""

    def __init__(self, allowlist: AllowlistConfig, control: SessionControl, run_id: str,
                 goal_or_summary: str, logger: RunLogger, operator_mode: str = "scripted"):
        self.allowlist = allowlist
        self.control = control
        self.run_id = run_id
        self.goal_or_summary = goal_or_summary
        self.logger = logger
        self.operator_mode = operator_mode


class _Stop(Exception):
    """Internal control-flow signal carrying a terminal ReplayResult-in-progress."""

    def __init__(self, **fields: Any):
        self.fields = fields
        super().__init__(fields)


def _resolve_value(value_source, params: dict[str, Any]) -> Any:
    if value_source is None:
        return None
    if isinstance(value_source, LiteralValue):
        return value_source.value
    if isinstance(value_source, ParamRef):
        if value_source.param_name not in params:
            raise KeyError(f"missing required input param {value_source.param_name!r}")
        return params[value_source.param_name]
    raise TypeError(f"unknown value source: {value_source!r}")


def _output_name_for_step(artifact: CapabilityArtifact, step: Step) -> str | None:
    for out in artifact.outputs:
        if out.produced_by_step_id == step.step_id:
            return out.name
    return None


def _perform_action(page: Page, step: Step, params: dict[str, Any], outputs: dict[str, Any],
                     artifact: CapabilityArtifact, timeout_ms: int) -> None:
    if step.action == ActionType.NAVIGATE:
        url = _resolve_value(step.value, params)
        page.goto(url, timeout=timeout_ms)
        return

    if step.action in (ActionType.CLICK, ActionType.TYPE, ActionType.SELECT_OPTION, ActionType.EXTRACT_TEXT, ActionType.ASSERT_STATE):
        resolved = resolve_locator_stack(page, step.target, timeout_ms=timeout_ms, params=params)
        if resolved.locator is None:
            x, y = resolved.coordinates
            if step.action == ActionType.CLICK:
                page.mouse.click(x, y)
            else:
                raise RuntimeError(f"action {step.action} cannot be performed via coordinates-only fallback")
        else:
            if step.action == ActionType.CLICK:
                resolved.locator.click(timeout=timeout_ms)
                try:
                    page.wait_for_load_state("domcontentloaded", timeout=timeout_ms)
                except PWTimeoutError:
                    pass
            elif step.action == ActionType.TYPE:
                text = _resolve_value(step.value, params)
                resolved.locator.fill(str(text), timeout=timeout_ms)
            elif step.action == ActionType.SELECT_OPTION:
                value = _resolve_value(step.value, params)
                resolved.locator.select_option(str(value), timeout=timeout_ms)
            elif step.action == ActionType.EXTRACT_TEXT:
                text = resolved.locator.inner_text(timeout=timeout_ms).strip()
                output_name = _output_name_for_step(artifact, step)
                if output_name:
                    outputs[output_name] = text
        return

    if step.action == ActionType.WAIT_FOR:
        page.wait_for_timeout(timeout_ms)
        return

    if step.action == ActionType.DISMISS_DIALOG:
        return  # dialogs are handled by the page's dialog handler, not a locator action

    raise ValueError(f"unsupported action for replay: {step.action}")


def _checkpoint_pattern(checkpoint: Checkpoint, params: dict[str, Any]) -> str:
    """A checkpoint's pattern may reference {param_name}; substituted here with the
    value regex-escaped, since the pattern is matched via re.search."""
    return substitute_params(checkpoint.pattern, params, escape_for_regex=True)


def _check_checkpoint(page: Page, checkpoint: Checkpoint, extracted_value: str | None,
                       params: dict[str, Any]) -> bool:
    if checkpoint.kind == CheckpointKind.URL_MATCHES:
        import re

        # Match against the path only, not the full URL - query strings (e.g.
        # our own ?inject= fault-injection flags) are incidental and patterns
        # like r"/confirm$" are written assuming a bare path.
        return bool(re.search(_checkpoint_pattern(checkpoint, params), urlparse(page.url).path))
    if checkpoint.kind == CheckpointKind.ELEMENT_VISIBLE:
        try:
            resolve_locator_stack(page, checkpoint.locator, timeout_ms=3000, params=params)
            return True
        except LocatorResolutionError:
            return False
    if checkpoint.kind == CheckpointKind.ELEMENT_TEXT_MATCHES:
        import re

        try:
            resolved = resolve_locator_stack(page, checkpoint.locator, timeout_ms=3000, params=params)
        except LocatorResolutionError:
            return False
        text = resolved.locator.inner_text() if resolved.locator else ""
        return bool(re.search(_checkpoint_pattern(checkpoint, params), text))
    if checkpoint.kind == CheckpointKind.ELEMENT_VALUE_MATCHES:
        # Confirms an input/select/textarea's current *value* - i.e. that a typed or
        # selected value actually landed - not just that the field is present. See
        # REPORT.md §3: "element_visible on the field you just filled" only proves
        # the field exists, not that the fill succeeded.
        import re

        try:
            resolved = resolve_locator_stack(page, checkpoint.locator, timeout_ms=3000, params=params)
        except LocatorResolutionError:
            return False
        if resolved.locator is None:
            return False
        try:
            value = resolved.locator.input_value()
        except Exception:
            return False
        return bool(re.search(_checkpoint_pattern(checkpoint, params), value))
    if checkpoint.kind == CheckpointKind.EXTRACTED_VALUE_MATCHES:
        import re

        return extracted_value is not None and bool(re.search(_checkpoint_pattern(checkpoint, params), extracted_value))
    return False


def _perform_recovery(page: Page, recovery: RecoveryAction, step: Step, params: dict[str, Any],
                       outputs: dict[str, Any], artifact: CapabilityArtifact, timeout_ms: int) -> None:
    if recovery.action == RecoveryActionType.WAIT_AND_RECHECK:
        page.wait_for_timeout(recovery.backoff_ms)
        return
    if recovery.action == RecoveryActionType.DISMISS_AND_CONTINUE:
        if recovery.dismiss_locator:
            resolved = resolve_locator_stack(page, recovery.dismiss_locator, timeout_ms=timeout_ms, params=params)
            if resolved.locator:
                resolved.locator.click(timeout=timeout_ms)
        return
    if recovery.action == RecoveryActionType.REFRESH_AND_RESUME:
        if recovery.dismiss_locator:
            resolved = resolve_locator_stack(page, recovery.dismiss_locator, timeout_ms=timeout_ms, params=params)
            if resolved.locator:
                resolved.locator.click(timeout=timeout_ms)
        else:
            page.reload(timeout=timeout_ms)
        # the interstitial consumed the original submission - resubmit it
        _perform_action(page, step, params, outputs, artifact, timeout_ms)
        return
    if recovery.action == RecoveryActionType.RETRY_STEP:
        time.sleep(recovery.backoff_ms / 1000)
        _perform_action(page, step, params, outputs, artifact, timeout_ms)
        return


def _drain_classifiers(page: Page, classifiers: list[OutcomeClassifier], step: Step,
                        params: dict[str, Any], outputs: dict[str, Any], artifact: CapabilityArtifact,
                        logger: RunLogger, attempts_used: dict[str, int], timeout_ms: int,
                        param_policies: dict[str, Any]) -> None:
    """Repeatedly checks declared classifiers against current state. Raises _Stop
    with a terminal outcome for business_outcome/hard_failure classifications, or
    for a recoverable classifier whose max_attempts is exhausted. Returns normally
    (possibly after performing one or more recoveries) once nothing matches."""
    while True:
        hit = find_matching_classifier(page, classifiers, params=params)
        if hit is None:
            return

        logger.event(
            "classifier_matched", classifier_id=hit.classifier_id, classification=hit.classification.value,
            url=redact_text(page.url, params, param_policies),
        )
        _capture_evidence_screenshot(page, logger, f"classifier_{hit.classifier_id}")

        if hit.classification.value == "business_outcome":
            raise _Stop(
                status=ReplayStatus.BUSINESS_OUTCOME, outcome_code=hit.business_outcome_code,
                message=hit.message_template,
            )
        if hit.classification.value == "hard_failure":
            raise _Stop(
                status=ReplayStatus.HARD_FAILURE, failed_step_id=step.step_id,
                expected="no declared hard-failure condition", observed=hit.message_template,
            )

        used = attempts_used.get(hit.classifier_id, 0)
        if used >= hit.recovery.max_attempts:
            raise _Stop(
                status=ReplayStatus.HARD_FAILURE, failed_step_id=step.step_id,
                expected=f"recoverable condition {hit.classifier_id!r} to resolve within {hit.recovery.max_attempts} attempt(s)",
                observed=f"condition still present after {used} attempt(s): {hit.message_template}",
            )
        attempts_used[hit.classifier_id] = used + 1
        logger.event("recovery_action", classifier_id=hit.classifier_id, action=hit.recovery.action.value, attempt=used + 1)
        _perform_recovery(page, hit.recovery, step, params, outputs, artifact, timeout_ms)


def _operator_performs_step(page, step, params, outputs, artifact, timeout_ms) -> list[str]:
    """Stand-in for what a human operator does after reviewing the on-screen
    state during a scripted handoff: perform the same action automation was
    about to take, now attributed as human-approved rather than automated."""
    _perform_action(page, step, params, outputs, artifact, timeout_ms)
    return [f"reviewed the on-screen state and approved step {step.step_id} ({step.description})"]


def _execute_step(page: Page, step: Step, artifact: CapabilityArtifact, params: dict[str, Any],
                   outputs: dict[str, Any], logger: RunLogger, timeout_override_ms: int | None,
                   escalation_ctx: "EscalationContext | None" = None) -> None:
    all_classifiers = step.on_error + artifact.global_error_handlers
    timeout_ms = timeout_override_ms or step.timeout_ms
    attempts_used: dict[str, int] = {}
    param_policies = {p.name: p.redaction for p in artifact.inputs}

    _drain_classifiers(page, all_classifiers, step, params, outputs, artifact, logger, attempts_used, timeout_ms, param_policies)

    action_already_performed = False
    if escalation_ctx is not None:
        try:
            risk_decision = check_risk(escalation_ctx.allowlist, step.risk_class)
        except AllowlistViolation as e:
            raise _Stop(
                status=ReplayStatus.HARD_FAILURE, failed_step_id=step.step_id,
                expected="risky action permitted by allowlist policy", observed=str(e),
            )
        if risk_decision == "requires_confirmation":
            logger.event("risky_step_requires_confirmation", step_id=step.step_id, risk_class=step.risk_class.value)
            request = build_intervention_request(
                run_id=escalation_ctx.run_id, capability_name=artifact.capability.name,
                capability_version=artifact.capability.version, goal_or_summary=escalation_ctx.goal_or_summary,
                step_id=step.step_id, reason=InterventionReason.RISKY_ACTION_CONFIRMATION,
                explanation=f"step {step.step_id} ({step.description}) is risk_class=risky_irreversible and "
                f"the allowlist policy requires human confirmation before it executes.",
                page=page, logger=logger, params=params, param_policies=param_policies,
            )
            handoff(
                page, logger, escalation_ctx.control, request, mode=escalation_ctx.operator_mode,
                operator_fn=lambda p: _operator_performs_step(p, step, params, outputs, artifact, timeout_ms),
            )
            action_already_performed = True

    try:
        if not action_already_performed:
            _perform_action(page, step, params, outputs, artifact, timeout_ms)
    except _Stop:
        raise
    except Exception as e:
        _drain_classifiers(page, all_classifiers, step, params, outputs, artifact, logger, attempts_used, timeout_ms, param_policies)
        raise _Stop(
            status=ReplayStatus.HARD_FAILURE, failed_step_id=step.step_id,
            expected=f"perform {step.action.value}",
            observed=redact_text(f"{type(e).__name__}: {e}", params, param_policies),
        ) from e

    extracted = outputs.get(_output_name_for_step(artifact, step) or "")
    if not _check_checkpoint(page, step.checkpoint, extracted, params):
        _drain_classifiers(page, all_classifiers, step, params, outputs, artifact, logger, attempts_used, timeout_ms, param_policies)
        # a classifier may have recovered state; re-verify before giving up
        extracted = outputs.get(_output_name_for_step(artifact, step) or "")
        if not _check_checkpoint(page, step.checkpoint, extracted, params):
            raise _Stop(
                status=ReplayStatus.HARD_FAILURE, failed_step_id=step.step_id,
                expected=step.checkpoint.description,
                observed=redact_text(f"checkpoint not satisfied; url={page.url}", params, param_policies),
            )


def replay_capability(
    artifact: CapabilityArtifact,
    params: dict[str, Any],
    allowlist: AllowlistConfig,
    headed: bool = False,
    timeout_override_ms: int | None = None,
    allow_escalation: bool = False,
    operator_mode: str = "scripted",
) -> ReplayResult:
    run_id = new_run_id("replay")
    logger = RunLogger(run_id=run_id, run_type="replay")
    control = SessionControl(logger, run_id)

    param_policies = {p.name: p.redaction for p in artifact.inputs}
    output_policies = {o.name: o.redaction for o in artifact.outputs}
    logger.event(
        "run_start", capability=artifact.capability.name, version=artifact.capability.version,
        params=redact_params(params, param_policies),
    )

    started = datetime.now(timezone.utc)
    entry_url = artifact.target.base_url + artifact.target.entry_path

    def _finish(**fields: Any) -> ReplayResult:
        duration_ms = int((datetime.now(timezone.utc) - started).total_seconds() * 1000)
        # Two-axis redaction (REPORT.md §6): the RETURNED result always carries the
        # real values - that's the point of the capability, the calling agent needs
        # them. The LOGGED copy is a different boundary and is redacted per each
        # field's declared policy: outputs by their OutputSpec.redaction, and any
        # free-text expected/observed/URL content by the input params it might
        # embed (a Playwright error or a failed-checkpoint message can quote the
        # page URL, which can contain a masked param's raw value). This second
        # redact_text() pass is a safety net on top of the redaction already done
        # at each raise site (_execute_step) - idempotent, since redacting
        # already-redacted text is a no-op once the raw substring is gone.
        result = ReplayResult(
            run_id=run_id, capability_name=artifact.capability.name, capability_version=artifact.capability.version,
            duration_ms=duration_ms, step_count=len(artifact.steps), evidence_dir=str(logger.run_dir), **fields,
        )
        log_fields = result.model_dump(exclude={"run_id", "capability_name", "capability_version", "evidence_dir"})
        if log_fields.get("outputs"):
            log_fields["outputs"] = redact_params(log_fields["outputs"], output_policies)
        for text_field in ("expected", "observed"):
            if log_fields.get(text_field):
                log_fields[text_field] = redact_text(log_fields[text_field], params, param_policies)
        logger.event("run_end", **log_fields)
        return result

    try:
        check_navigation(allowlist, entry_url)
    except AllowlistViolation as e:
        return _finish(
            status=ReplayStatus.HARD_FAILURE, failed_step_id="__entry__", expected="entry URL within allowlist",
            observed=redact_text(str(e), params, param_policies),
        )

    for step in artifact.steps:
        try:
            check_action(allowlist, step.action)
        except AllowlistViolation as e:
            return _finish(
                status=ReplayStatus.HARD_FAILURE, failed_step_id=step.step_id, expected="action type within allowlist",
                observed=redact_text(str(e), params, param_policies),
            )

    outputs: dict[str, Any] = {}
    escalation_ctx = (
        EscalationContext(
            allowlist=allowlist, control=control, run_id=run_id,
            goal_or_summary=f"replay {artifact.capability.name} v{artifact.capability.version}",
            logger=logger, operator_mode=operator_mode,
        )
        if allow_escalation else None
    )

    # headed is required for the interactive (page.pause()) handoff - there is
    # no Inspector window to show a human in headless mode.
    run_headed = headed or (allow_escalation and operator_mode == "interactive")

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=not run_headed)
        page = browser.new_page()
        try:
            page.goto(entry_url, timeout=timeout_override_ms or 15000)

            for step in artifact.steps:
                logger.event("step_start", step_id=step.step_id, action=step.action.value)
                try:
                    _execute_step(page, step, artifact, params, outputs, logger, timeout_override_ms, escalation_ctx)
                except _Stop as stop:
                    if stop.fields.get("status") == ReplayStatus.HARD_FAILURE:
                        _capture_failure_evidence(page, logger, step.step_id, params, param_policies)
                        control.transition(ControlState.ABORTED, reason="hard failure")
                    return _finish(**stop.fields)
                logger.event("step_end", step_id=step.step_id)

            extracted = outputs.get(next(iter(outputs), ""))
            if not _check_checkpoint(page, artifact.checkpoint, extracted, params):
                _capture_failure_evidence(page, logger, "__checkpoint__", params, param_policies)
                control.transition(ControlState.ABORTED, reason="top-level checkpoint not satisfied")
                return _finish(
                    status=ReplayStatus.HARD_FAILURE, failed_step_id="__checkpoint__",
                    expected=artifact.checkpoint.description,
                    observed=redact_text(f"top-level checkpoint not satisfied; url={page.url}", params, param_policies),
                )

            _capture_evidence_screenshot(page, logger, "success_checkpoint")
            control.transition(ControlState.COMPLETED, reason="all steps and checkpoints satisfied")
            return _finish(status=ReplayStatus.SUCCESS, outputs=outputs)
        finally:
            browser.close()


def _capture_failure_evidence(page: Page, logger: RunLogger, step_id: str,
                               params: dict[str, Any] | None = None,
                               param_policies: dict | None = None) -> None:
    try:
        page.screenshot(path=str(logger.screenshot_path(f"failure_{step_id}")))
        html = page.content()
        url = page.url
        if params and param_policies:
            html = redact_text(html, params, param_policies)
            url = redact_text(url, params, param_policies)
        logger.save_dom_snapshot(f"failure_{step_id}", html)
        logger.event("failure_evidence_captured", step_id=step_id, url=url)
    except Exception:
        pass


def _capture_evidence_screenshot(page: Page, logger: RunLogger, tag: str) -> None:
    """Best-effort screenshot at a moment worth having evidence of (a classifier
    firing, a successful checkpoint) - never raises, since a missed screenshot
    should not turn a real result into a failure."""
    try:
        page.screenshot(path=str(logger.screenshot_path(tag)))
    except Exception:
        pass
