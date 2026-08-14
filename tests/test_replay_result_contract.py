from src.artifact.schema import LiteralValue, OutputSpec, ParamRef, ParamType, RedactionPolicy
from src.replay.executor import _output_name_for_step, _resolve_value
from src.replay.result import ReplayResult, ReplayStatus


def test_success_summary():
    r = ReplayResult(
        status=ReplayStatus.SUCCESS, run_id="r1", capability_name="x", capability_version="1.0.0",
        duration_ms=10, step_count=1, evidence_dir="/tmp", outputs={"balance": "$1.00"},
    )
    assert "SUCCESS" in r.summary() and "balance" in r.summary()


def test_business_outcome_summary():
    r = ReplayResult(
        status=ReplayStatus.BUSINESS_OUTCOME, run_id="r1", capability_name="x", capability_version="1.0.0",
        duration_ms=10, step_count=1, evidence_dir="/tmp", outcome_code="MEMBER_NOT_FOUND", message="not found",
    )
    assert "BUSINESS_OUTCOME" in r.summary() and "MEMBER_NOT_FOUND" in r.summary()


def test_hard_failure_summary():
    r = ReplayResult(
        status=ReplayStatus.HARD_FAILURE, run_id="r1", capability_name="x", capability_version="1.0.0",
        duration_ms=10, step_count=1, evidence_dir="/tmp", failed_step_id="s3", expected="X", observed="Y",
    )
    assert "HARD_FAILURE" in r.summary() and "s3" in r.summary()


def test_resolve_value_literal():
    assert _resolve_value(LiteralValue(value="Youth Savings"), {}) == "Youth Savings"


def test_resolve_value_param_ref():
    assert _resolve_value(ParamRef(param_name="member_id"), {"member_id": "10234"}) == "10234"


def test_resolve_value_missing_param_raises():
    import pytest

    with pytest.raises(KeyError):
        _resolve_value(ParamRef(param_name="missing"), {})


def test_output_name_for_step_matches_produced_by():
    from datetime import datetime, timezone

    from src.artifact.schema import (
        ActionType,
        CapabilityArtifact,
        CapabilityMeta,
        Checkpoint,
        CheckpointKind,
        ProvenanceMeta,
        RiskClass,
        Step,
        SurfaceType,
        TargetSpec,
    )

    from src.artifact.schema import Locator, LocatorStack, LocatorStrategy

    step = Step(
        step_id="s4", description="extract balance", action=ActionType.EXTRACT_TEXT,
        target=LocatorStack(candidates=[Locator(strategy=LocatorStrategy.TEXT, value="x", rationale="r")]),
        checkpoint=Checkpoint(kind=CheckpointKind.EXTRACTED_VALUE_MATCHES, pattern=r".+", description="x"),
        risk_class=RiskClass.SAFE_REVERSIBLE,
    )

    artifact = CapabilityArtifact(
        capability=CapabilityMeta(name="c", version="1.0.0", display_name="C", description="d"),
        target=TargetSpec(surface_type=SurfaceType.LEGACY_WEB, base_url="http://x", allowlist_ref="a"),
        inputs=[], outputs=[OutputSpec(name="savings_balance", type=ParamType.DECIMAL, produced_by_step_id="s4", description="d", redaction=RedactionPolicy.NONE)],
        checkpoint=step.checkpoint, steps=[step],
        provenance=ProvenanceMeta(discovery_run_id="r", discovered_at=datetime.now(timezone.utc), discovered_by_model="m"),
    )
    assert _output_name_for_step(artifact, step) == "savings_balance"
