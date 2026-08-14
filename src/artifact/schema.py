"""
Artifact schema for recorded, reusable, agent-invocable capabilities.

Contract between:
  - discovery (LLM-driven run -> emits a CapabilityArtifact)
  - replay (artifact + params -> deterministic execution, no LLM)
  - the calling AI agent (only ever sees inputs/outputs/checkpoint, never the raw transcript)

Principles:
  1. Decoupled from the raw model transcript - the artifact is a target, not a trace.
  2. Every locator is a ranked fallback stack, never a single selector.
  3. Every value that could touch customer data is a reference (param_ref), never a literal -
     the artifact stores shapes; real values are supplied at invoke time.
  4. Error/outcome detection is DECLARED (pattern classifiers) - not decided by an LLM at
     replay. This is what makes replay deterministic.
  5. Reviewable by both a human and a calling agent: names, descriptions, types, examples.
"""

from __future__ import annotations

import re
from datetime import datetime
from enum import Enum
from typing import Literal, Optional, Union
from uuid import uuid4

from pydantic import BaseModel, Field, field_validator, model_validator

SCHEMA_VERSION = "1.0.0"

# Matches a {param_name} template token, used in Locator.value and Checkpoint.pattern to
# reference a declared input at replay time (src/replay/locator.py: substitute_params).
# Kept here, not in the replay package, so validation (this file) and substitution
# (replay) share one definition of the token syntax.
PARAM_TOKEN_RE = re.compile(r"\{([a-z_][a-z0-9_]*)\}")


# ---------------------------------------------------------------- enums ----

class SurfaceType(str, Enum):
    WEB = "web"
    LEGACY_WEB = "legacy_web"      # server-rendered, tables, framesets, no test ids
    DESKTOP = "desktop"            # design-only in this project, see REPORT.md


class ActionType(str, Enum):
    NAVIGATE = "navigate"
    CLICK = "click"
    TYPE = "type"
    SELECT_OPTION = "select_option"
    CHECK = "check"
    PRESS_KEY = "press_key"
    EXTRACT_TEXT = "extract_text"
    WAIT_FOR = "wait_for"
    DISMISS_DIALOG = "dismiss_dialog"
    ASSERT_STATE = "assert_state"


class RiskClass(str, Enum):
    SAFE_REVERSIBLE = "safe_reversible"        # read-only / trivially undoable
    RISKY_IRREVERSIBLE = "risky_irreversible"  # money movement, account creation, mutation


class LocatorStrategy(str, Enum):
    ROLE_NAME = "role_name"       # a11y role + accessible name - most robust to markup change
    LABEL_TEXT = "label_text"     # <label>/aria-label association - robust for form fields
    TEXT = "text"                 # visible text - medium, breaks on copy changes
    RELATIVE = "relative"         # "Nth cell in row containing X" - for table-heavy legacy layouts
    CSS = "css"                   # fragile on legacy markup, structural fallback
    XPATH = "xpath"               # same fragility as css; sometimes the only option for framesets
    COORDINATES = "coordinates"   # last resort - breaks on any layout shift


class OutcomeClass(str, Enum):
    BUSINESS_OUTCOME = "business_outcome"  # legitimate result caller needs - not an error
    RECOVERABLE = "recoverable"            # transient/known condition - handle then continue
    HARD_FAILURE = "hard_failure"          # stop, capture evidence, surface a debuggable error


class RecoveryActionType(str, Enum):
    RETRY_STEP = "retry_step"
    WAIT_AND_RECHECK = "wait_and_recheck"
    DISMISS_AND_CONTINUE = "dismiss_and_continue"
    REFRESH_AND_RESUME = "refresh_and_resume"


class ParamType(str, Enum):
    STRING = "string"
    INTEGER = "integer"
    DECIMAL = "decimal"
    BOOLEAN = "boolean"
    DATE = "date"
    ENUM = "enum"


class RedactionPolicy(str, Enum):
    NONE = "none"   # not sensitive - e.g. a boolean flag
    MASK = "mask"   # "1***5"-style - member ids, account numbers
    HASH = "hash"   # stable one-way hash - correlate without exposing
    OMIT = "omit"   # never appears in logs/evidence - credentials, full PII


# -------------------------------------------------------------- locators ----

class Locator(BaseModel):
    strategy: LocatorStrategy
    value: str = Field(
        ...,
        description="Selector value; semantics depend on strategy. May reference a declared "
        "input via {param_name} (e.g. row_containing:\"{member_id}\" -> link), substituted at "
        "replay time - see src/replay/locator.py:substitute_params. Never a literal customer "
        "value baked in at record time.",
    )
    rationale: str = Field(..., description="One-line reasoning for why this strategy is robust here.")

    model_config = {"frozen": True}


class LocatorStack(BaseModel):
    """Ranked fallback list. Replay tries candidates in order; records which rank resolved."""

    candidates: list[Locator] = Field(..., min_length=1)

    @field_validator("candidates")
    @classmethod
    def _coordinates_last_resort_only(cls, v: list[Locator]) -> list[Locator]:
        if v[0].strategy == LocatorStrategy.COORDINATES and len(v) > 1:
            raise ValueError("coordinates must be the last-ranked candidate, not the first.")
        return v


# ------------------------------------------------------- values / params ----

class LiteralValue(BaseModel):
    kind: Literal["literal"] = "literal"
    value: Union[str, int, float, bool]


class ParamRef(BaseModel):
    kind: Literal["param_ref"] = "param_ref"
    param_name: str


ValueSource = Union[LiteralValue, ParamRef]


class ParamSpec(BaseModel):
    name: str
    type: ParamType
    required: bool = True
    description: str
    redaction: RedactionPolicy
    example: Optional[str] = Field(None, description="Illustrative only - never a real value.")
    enum_values: Optional[list[str]] = None

    @field_validator("name")
    @classmethod
    def _snake_case(cls, v: str) -> str:
        if not re.match(r"^[a-z][a-z0-9_]*$", v):
            raise ValueError("param name must be snake_case")
        return v


class OutputSpec(BaseModel):
    name: str
    type: ParamType
    produced_by_step_id: str
    description: str
    redaction: RedactionPolicy


# ---------------------------------------------------------- checkpoints ----

class CheckpointKind(str, Enum):
    ELEMENT_VISIBLE = "element_visible"
    ELEMENT_TEXT_MATCHES = "element_text_matches"
    ELEMENT_VALUE_MATCHES = "element_value_matches"  # input/select/textarea .value - confirms a
    # typed/selected value actually landed, not just that the field is present (see REPORT.md §3)
    URL_MATCHES = "url_matches"
    EXTRACTED_VALUE_MATCHES = "extracted_value_matches"


class Checkpoint(BaseModel):
    kind: CheckpointKind
    locator: Optional[LocatorStack] = None
    pattern: Optional[str] = Field(
        None,
        description="Regex; applies depending on kind. May reference a declared input via "
        "{param_name} (e.g. r'^{member_id}$'), substituted - and regex-escaped - at replay time.",
    )
    description: str

    @model_validator(mode="after")
    def _shape_matches_kind(self) -> "Checkpoint":
        if self.kind in (
            CheckpointKind.ELEMENT_VISIBLE,
            CheckpointKind.ELEMENT_TEXT_MATCHES,
            CheckpointKind.ELEMENT_VALUE_MATCHES,
        ) and not self.locator:
            raise ValueError(f"{self.kind} requires a locator")
        if self.kind in (
            CheckpointKind.ELEMENT_TEXT_MATCHES,
            CheckpointKind.ELEMENT_VALUE_MATCHES,
            CheckpointKind.URL_MATCHES,
            CheckpointKind.EXTRACTED_VALUE_MATCHES,
        ) and not self.pattern:
            raise ValueError(f"{self.kind} requires a pattern")
        return self


# --------------------------------------------- outcome classifiers (declared) --

class MatchCondition(BaseModel):
    locator: Optional[LocatorStack] = Field(None, description="Element that must be present/visible.")
    text_pattern: Optional[str] = Field(None, description="Regex on locator text, or full page text if locator omitted.")
    url_pattern: Optional[str] = None

    @model_validator(mode="after")
    def _has_a_signal(self) -> "MatchCondition":
        if not (self.locator or self.text_pattern or self.url_pattern):
            raise ValueError("needs at least one of locator/text_pattern/url_pattern")
        return self


class RecoveryAction(BaseModel):
    action: RecoveryActionType
    max_attempts: int = Field(1, ge=1, le=5)
    backoff_ms: int = Field(1000, ge=0)
    dismiss_locator: Optional[LocatorStack] = Field(None, description="Required when action=dismiss_and_continue.")


class OutcomeClassifier(BaseModel):
    classifier_id: str
    match: MatchCondition
    classification: OutcomeClass
    business_outcome_code: Optional[str] = Field(None, description="e.g. MEMBER_NOT_FOUND.")
    recovery: Optional[RecoveryAction] = None
    message_template: str

    @model_validator(mode="after")
    def _fields_match_classification(self) -> "OutcomeClassifier":
        if self.classification == OutcomeClass.BUSINESS_OUTCOME and not self.business_outcome_code:
            raise ValueError("business_outcome classifiers require business_outcome_code")
        if self.classification == OutcomeClass.RECOVERABLE and not self.recovery:
            raise ValueError("recoverable classifiers require a recovery action")
        return self


# --------------------------------------------------------------- steps ----

class Step(BaseModel):
    step_id: str
    description: str = Field(..., description="Human-readable intent, for review.")
    action: ActionType
    target: Optional[LocatorStack] = None
    value: Optional[ValueSource] = None
    checkpoint: Checkpoint
    on_error: list[OutcomeClassifier] = Field(default_factory=list)
    risk_class: RiskClass
    timeout_ms: int = Field(10_000, ge=100, le=120_000)

    @model_validator(mode="after")
    def _action_shape(self) -> "Step":
        if self.action in (ActionType.TYPE, ActionType.SELECT_OPTION) and self.value is None:
            raise ValueError(f"{self.action} requires a value")
        if self.action in (ActionType.CLICK, ActionType.EXTRACT_TEXT, ActionType.ASSERT_STATE) and self.target is None:
            raise ValueError(f"{self.action} requires a target locator")
        return self


# ----------------------------------------------------- target / provenance --

class TargetSpec(BaseModel):
    surface_type: SurfaceType
    base_url: str
    entry_path: str = "/"
    allowlist_ref: str = Field(..., description="ID of the AllowlistConfig this capability must run under.")


class ProvenanceMeta(BaseModel):
    discovery_run_id: str
    discovered_at: datetime
    discovered_by_model: str
    transcript_ref: Optional[str] = Field(
        None, description="Pointer to raw transcript in /evidence - never embedded."
    )
    reviewed_by: Optional[str] = None
    review_status: Literal["draft", "approved"] = "draft"


# ------------------------------------------------------------ top level ----

class CapabilityMeta(BaseModel):
    capability_id: str = Field(default_factory=lambda: f"cap_{uuid4().hex[:12]}")
    name: str = Field(..., description="Stable machine name, e.g. lookup_savings_balance.")
    version: str
    display_name: str
    description: str = Field(..., description="Written for the calling agent, not a human debugger.")
    tags: list[str] = Field(default_factory=list)

    @field_validator("version")
    @classmethod
    def _semver(cls, v: str) -> str:
        if not re.match(r"^\d+\.\d+\.\d+$", v):
            raise ValueError("version must be semver, e.g. 1.0.0")
        return v


class CapabilityArtifact(BaseModel):
    schema_version: str = Field(SCHEMA_VERSION, description="Version of this schema, not the capability.")
    capability: CapabilityMeta
    target: TargetSpec
    inputs: list[ParamSpec]
    outputs: list[OutputSpec]
    checkpoint: Checkpoint = Field(..., description="Top-level success condition for the whole capability.")
    steps: list[Step] = Field(..., min_length=1)
    global_error_handlers: list[OutcomeClassifier] = Field(
        default_factory=list,
        description="Checked after every step - e.g. session_timeout - instead of repeating per-step.",
    )
    provenance: ProvenanceMeta

    @model_validator(mode="after")
    def _cross_field_consistency(self) -> "CapabilityArtifact":
        step_ids = [s.step_id for s in self.steps]
        if len(set(step_ids)) != len(step_ids):
            raise ValueError("duplicate step_id")

        param_names = {p.name for p in self.inputs}

        def _check_value_refs(value: Optional[ValueSource], where: str) -> None:
            if isinstance(value, ParamRef) and value.param_name not in param_names:
                raise ValueError(f"{where} references undeclared param {value.param_name!r}")

        def _check_template_tokens(text: Optional[str], where: str) -> None:
            if not text:
                return
            for name in PARAM_TOKEN_RE.findall(text):
                if name not in param_names:
                    raise ValueError(f"{where} references undeclared param {{{name}}}")

        def _check_locator_stack(stack: Optional[LocatorStack], where: str) -> None:
            if stack is None:
                return
            for candidate in stack.candidates:
                _check_template_tokens(candidate.value, f"{where} locator candidate ({candidate.strategy.value})")

        def _check_checkpoint(cp: Checkpoint, where: str) -> None:
            _check_locator_stack(cp.locator, f"{where} checkpoint")
            _check_template_tokens(cp.pattern, f"{where} checkpoint pattern")

        def _check_classifier(clf: OutcomeClassifier, where: str) -> None:
            _check_locator_stack(clf.match.locator, f"{where} classifier {clf.classifier_id!r} match")
            _check_template_tokens(clf.match.text_pattern, f"{where} classifier {clf.classifier_id!r} text_pattern")
            _check_template_tokens(clf.match.url_pattern, f"{where} classifier {clf.classifier_id!r} url_pattern")
            if clf.recovery is not None:
                _check_locator_stack(clf.recovery.dismiss_locator, f"{where} classifier {clf.classifier_id!r} recovery")

        for step in self.steps:
            _check_value_refs(step.value, f"step {step.step_id}")
            _check_locator_stack(step.target, f"step {step.step_id}")
            _check_checkpoint(step.checkpoint, f"step {step.step_id}")
            for clf in step.on_error:
                _check_classifier(clf, f"step {step.step_id}")

        _check_checkpoint(self.checkpoint, "top-level")
        for clf in self.global_error_handlers:
            _check_classifier(clf, "global")

        step_id_set = set(step_ids)
        for out in self.outputs:
            if out.produced_by_step_id not in step_id_set:
                raise ValueError(f"output {out.name!r} references unknown step {out.produced_by_step_id!r}")

        return self
