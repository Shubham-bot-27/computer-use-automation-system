from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from src.artifact.schema import (
    ActionType,
    CapabilityArtifact,
    CapabilityMeta,
    Checkpoint,
    CheckpointKind,
    Locator,
    LocatorStack,
    LocatorStrategy,
    MatchCondition,
    OutcomeClass,
    OutcomeClassifier,
    OutputSpec,
    ParamRef,
    ParamSpec,
    ParamType,
    ProvenanceMeta,
    RecoveryAction,
    RecoveryActionType,
    RedactionPolicy,
    RiskClass,
    Step,
    SurfaceType,
    TargetSpec,
)


def _locator(strategy=LocatorStrategy.ROLE_NAME, value="role=link[name='View']", rationale="stable role+name") -> LocatorStack:
    return LocatorStack(candidates=[Locator(strategy=strategy, value=value, rationale=rationale)])


def _checkpoint() -> Checkpoint:
    return Checkpoint(
        kind=CheckpointKind.URL_MATCHES,
        pattern=r"/members/\d+$",
        description="landed on member detail page",
    )


def _provenance() -> ProvenanceMeta:
    return ProvenanceMeta(
        discovery_run_id="run_abc123",
        discovered_at=datetime.now(timezone.utc),
        discovered_by_model="claude-sonnet-4-5",
    )


def _minimal_step(step_id="s1", action=ActionType.CLICK, target=True) -> Step:
    return Step(
        step_id=step_id,
        description="click view",
        action=action,
        target=_locator() if target else None,
        checkpoint=_checkpoint(),
        risk_class=RiskClass.SAFE_REVERSIBLE,
    )


def _artifact(**overrides) -> CapabilityArtifact:
    defaults = dict(
        capability=CapabilityMeta(name="lookup_balance", version="1.0.0", display_name="Lookup Balance", description="desc"),
        target=TargetSpec(surface_type=SurfaceType.LEGACY_WEB, base_url="http://127.0.0.1:5055", allowlist_ref="default"),
        inputs=[ParamSpec(name="member_id", type=ParamType.STRING, description="member id", redaction=RedactionPolicy.MASK)],
        outputs=[OutputSpec(name="balance", type=ParamType.DECIMAL, produced_by_step_id="s1", description="balance", redaction=RedactionPolicy.NONE)],
        checkpoint=_checkpoint(),
        steps=[_minimal_step()],
        provenance=_provenance(),
    )
    defaults.update(overrides)
    return CapabilityArtifact(**defaults)


def test_minimal_valid_artifact_round_trips_through_json():
    artifact = _artifact()
    dumped = artifact.model_dump_json()
    restored = CapabilityArtifact.model_validate_json(dumped)
    assert restored == artifact


def test_duplicate_step_id_rejected():
    with pytest.raises(ValidationError, match="duplicate step_id"):
        _artifact(steps=[_minimal_step("s1"), _minimal_step("s1")])


def test_undeclared_param_ref_rejected():
    step = Step(
        step_id="s1",
        description="type member id",
        action=ActionType.TYPE,
        target=_locator(LocatorStrategy.RELATIVE, "cell after 'Member ID:'", "no label association in legacy markup"),
        value=ParamRef(param_name="does_not_exist"),
        checkpoint=_checkpoint(),
        risk_class=RiskClass.SAFE_REVERSIBLE,
    )
    with pytest.raises(ValidationError, match="undeclared param"):
        _artifact(steps=[step])


def test_output_referencing_unknown_step_rejected():
    with pytest.raises(ValidationError, match="unknown step"):
        _artifact(outputs=[OutputSpec(name="balance", type=ParamType.DECIMAL, produced_by_step_id="nope", description="x", redaction=RedactionPolicy.NONE)])


def test_coordinates_must_be_last_resort_not_first():
    with pytest.raises(ValidationError, match="last-ranked"):
        LocatorStack(candidates=[
            Locator(strategy=LocatorStrategy.COORDINATES, value="120,340", rationale="bad: coords first"),
            Locator(strategy=LocatorStrategy.ROLE_NAME, value="role=button", rationale="fallback"),
        ])


def test_type_action_requires_value():
    with pytest.raises(ValidationError, match="requires a value"):
        Step(
            step_id="s1", description="type something", action=ActionType.TYPE,
            target=_locator(), checkpoint=_checkpoint(), risk_class=RiskClass.SAFE_REVERSIBLE,
        )


def test_click_action_requires_target():
    with pytest.raises(ValidationError, match="requires a target"):
        Step(
            step_id="s1", description="click something", action=ActionType.CLICK,
            checkpoint=_checkpoint(), risk_class=RiskClass.SAFE_REVERSIBLE,
        )


def test_business_outcome_classifier_requires_code():
    with pytest.raises(ValidationError, match="business_outcome_code"):
        OutcomeClassifier(
            classifier_id="not_found",
            match=MatchCondition(text_pattern="No matching member"),
            classification=OutcomeClass.BUSINESS_OUTCOME,
            message_template="member not found",
        )


def test_recoverable_classifier_requires_recovery_action():
    with pytest.raises(ValidationError, match="recovery action"):
        OutcomeClassifier(
            classifier_id="slow_load",
            match=MatchCondition(text_pattern="Loading"),
            classification=OutcomeClass.RECOVERABLE,
            message_template="transient slowness",
        )


def test_valid_recoverable_classifier():
    classifier = OutcomeClassifier(
        classifier_id="session_timeout",
        match=MatchCondition(url_pattern=r"/session-expired"),
        classification=OutcomeClass.RECOVERABLE,
        recovery=RecoveryAction(action=RecoveryActionType.REFRESH_AND_RESUME, max_attempts=1),
        message_template="session expired mid-flow, re-authenticated and resumed",
    )
    assert classifier.classification == OutcomeClass.RECOVERABLE


def test_param_name_must_be_snake_case():
    with pytest.raises(ValidationError, match="snake_case"):
        ParamSpec(name="MemberID", type=ParamType.STRING, description="x", redaction=RedactionPolicy.MASK)


def test_semver_enforced_on_capability_version():
    with pytest.raises(ValidationError, match="semver"):
        CapabilityMeta(name="x", version="v1", display_name="X", description="d")


# --------------------------------------------------- {param} templating (Fix 1) --

def test_locator_template_token_against_declared_param_is_valid():
    step = Step(
        step_id="s1",
        description="click the row for this member",
        action=ActionType.CLICK,
        target=LocatorStack(candidates=[
            Locator(strategy=LocatorStrategy.RELATIVE, value='row_containing:"{member_id}" -> link', rationale="parameterized"),
        ]),
        checkpoint=_checkpoint(),
        risk_class=RiskClass.SAFE_REVERSIBLE,
    )
    artifact = _artifact(steps=[step], outputs=[])
    assert "{member_id}" in artifact.steps[0].target.candidates[0].value


def test_locator_template_token_undeclared_param_rejected():
    step = Step(
        step_id="s1",
        description="click the row for this member",
        action=ActionType.CLICK,
        target=LocatorStack(candidates=[
            Locator(strategy=LocatorStrategy.RELATIVE, value='row_containing:"{account_number}" -> link', rationale="typo'd param"),
        ]),
        checkpoint=_checkpoint(),
        risk_class=RiskClass.SAFE_REVERSIBLE,
    )
    with pytest.raises(ValidationError, match=r"undeclared param \{account_number\}"):
        _artifact(steps=[step], outputs=[])


def test_checkpoint_pattern_template_token_undeclared_param_rejected():
    step = _minimal_step(
        step_id="s1",
        action=ActionType.CLICK,
    )
    step = step.model_copy(update={
        "checkpoint": Checkpoint(kind=CheckpointKind.URL_MATCHES, pattern=r"/members/{typo_param}$", description="x"),
    })
    with pytest.raises(ValidationError, match=r"undeclared param \{typo_param\}"):
        _artifact(steps=[step], outputs=[])


def test_element_value_matches_checkpoint_requires_locator_and_pattern():
    with pytest.raises(ValidationError, match="requires a locator"):
        Checkpoint(kind=CheckpointKind.ELEMENT_VALUE_MATCHES, pattern=r"^{member_id}$", description="x")
    with pytest.raises(ValidationError, match="requires a pattern"):
        Checkpoint(kind=CheckpointKind.ELEMENT_VALUE_MATCHES, locator=_locator(), description="x")


def test_element_value_matches_checkpoint_valid():
    cp = Checkpoint(kind=CheckpointKind.ELEMENT_VALUE_MATCHES, locator=_locator(), pattern=r"^{member_id}$", description="x")
    assert cp.kind == CheckpointKind.ELEMENT_VALUE_MATCHES
