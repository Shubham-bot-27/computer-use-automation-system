"""Hand-authors the open_sub_account capability artifact.

Scope cut (documented in REPORT.md): the assignment requires only one genuine
LLM-driven discovery run (done for lookup_savings_balance). This second
capability exists to exercise what that read-only capability cannot: a
risky_irreversible step gated on human confirmation, and a recoverable
mid-flow session-timeout classifier. It is authored by hand rather than
discovered, but it is built from the identical Pydantic schema and replayed by
the identical executor - nothing about the replay path is special-cased for
it. A real system would grow this the same way: an LLM discovers it once, a
human reviews and approves it, exactly like the annotate step already does for
lookup_savings_balance.
"""

from __future__ import annotations

from datetime import datetime, timezone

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
from src.artifact.store import save_artifact


def _role_name(role: str, name: str, unique: bool = True) -> Locator:
    return Locator(
        strategy=LocatorStrategy.ROLE_NAME, value=f"{role}|{name}",
        rationale=(
            "accessible role+name, unique on this page - survives markup changes"
            if unique else
            "accessible role+name - kept as a fallback"
        ),
    )


def _label_cell(label: str) -> Locator:
    return Locator(
        strategy=LocatorStrategy.RELATIVE, value=f'label_cell:"{label}" -> input',
        rationale="legacy table layout has no <label for> association; located via the preceding label cell's text",
    )


def _coords(x: int, y: int) -> Locator:
    return Locator(
        strategy=LocatorStrategy.COORDINATES, value=f"{x},{y}",
        rationale="last resort - breaks on any layout shift",
    )


def build_open_sub_account_artifact() -> CapabilityArtifact:
    steps = [
        Step(
            step_id="s1", description="type member id into search box", action=ActionType.TYPE,
            target=LocatorStack(candidates=[_label_cell("Member ID or Name:"), _coords(408, 66)]),
            value=ParamRef(param_name="member_id"),
            checkpoint=Checkpoint(
                kind=CheckpointKind.ELEMENT_VALUE_MATCHES,
                locator=LocatorStack(candidates=[_label_cell("Member ID or Name:"), _coords(408, 66)]),
                pattern=r"^{member_id}$",
                description="typed member_id value confirmed present in the search box's own value, "
                "not just that the field exists",
            ),
            risk_class=RiskClass.SAFE_REVERSIBLE,
        ),
        Step(
            step_id="s2", description="click Search", action=ActionType.CLICK,
            target=LocatorStack(candidates=[_role_name("button", "Search"), _coords(348, 93)]),
            checkpoint=Checkpoint(
                kind=CheckpointKind.ELEMENT_VISIBLE,
                locator=LocatorStack(candidates=[
                    Locator(
                        strategy=LocatorStrategy.TEXT, value="Results for",
                        rationale="only rendered once a search has actually executed; proves the click "
                        "produced a state change, not merely that the button survived the click",
                    )
                ]),
                description="search results state rendered (distinct from the pre-search form state)",
            ),
            risk_class=RiskClass.SAFE_REVERSIBLE,
        ),
        Step(
            step_id="s3", description="click View on the matching member row", action=ActionType.CLICK,
            target=LocatorStack(candidates=[
                _role_name("link", "View"),
                Locator(
                    strategy=LocatorStrategy.RELATIVE, value='row_containing:"{member_id}" -> link',
                    rationale="disambiguates repeated link text (e.g. multiple 'View' links) via the row's "
                    "own member_id - parameterized so this generalizes to any member_id rather than being "
                    "hardcoded to one observed at record time (see REPORT.md §2 - this closes the gap noted "
                    "in earlier revisions of this artifact, now that Locator.value supports {param} templating)",
                ),
                _coords(375, 200),
            ]),
            checkpoint=Checkpoint(kind=CheckpointKind.URL_MATCHES, pattern=r"/members/\w+$", description="landed on member detail page"),
            on_error=[
                OutcomeClassifier(
                    classifier_id="member_not_found", match=MatchCondition(text_pattern="No matching member found"),
                    classification=OutcomeClass.BUSINESS_OUTCOME, business_outcome_code="MEMBER_NOT_FOUND",
                    message_template="No member found for the given ID.",
                )
            ],
            risk_class=RiskClass.SAFE_REVERSIBLE,
        ),
        Step(
            step_id="s4", description="click Open Sub-Account", action=ActionType.CLICK,
            target=LocatorStack(candidates=[_role_name("link", "Open Sub-Account"), _coords(200, 260)]),
            checkpoint=Checkpoint(kind=CheckpointKind.URL_MATCHES, pattern=r"/open-sub-account$", description="landed on open-sub-account form"),
            risk_class=RiskClass.SAFE_REVERSIBLE,
        ),
        Step(
            step_id="s5", description="select account type", action=ActionType.SELECT_OPTION,
            target=LocatorStack(candidates=[_label_cell("Account Type:"), _coords(300, 66)]),
            value=ParamRef(param_name="account_type"),
            checkpoint=Checkpoint(
                kind=CheckpointKind.ELEMENT_VALUE_MATCHES,
                locator=LocatorStack(candidates=[_label_cell("Account Type:"), _coords(300, 66)]),
                pattern=r"^{account_type}$",
                description="selected account_type confirmed present in the select's own value, not just "
                "that the field exists",
            ),
            risk_class=RiskClass.SAFE_REVERSIBLE,
        ),
        Step(
            step_id="s6", description="type initial deposit amount", action=ActionType.TYPE,
            target=LocatorStack(candidates=[_label_cell("Initial Deposit ($):"), _coords(300, 93)]),
            value=ParamRef(param_name="initial_deposit"),
            checkpoint=Checkpoint(
                kind=CheckpointKind.ELEMENT_VALUE_MATCHES,
                locator=LocatorStack(candidates=[_label_cell("Initial Deposit ($):"), _coords(300, 93)]),
                pattern=r"^{initial_deposit}$",
                description="typed initial_deposit value confirmed present in the field's own value, not "
                "just that the field exists",
            ),
            risk_class=RiskClass.SAFE_REVERSIBLE,
        ),
        Step(
            step_id="s7", description="click Continue", action=ActionType.CLICK,
            target=LocatorStack(candidates=[_role_name("button", "Continue"), _coords(300, 120)]),
            checkpoint=Checkpoint(kind=CheckpointKind.URL_MATCHES, pattern=r"/open-sub-account/confirm$", description="landed on confirmation page"),
            on_error=[
                OutcomeClassifier(
                    classifier_id="deposit_below_minimum",
                    match=MatchCondition(text_pattern=r"deposit must be at least"),
                    classification=OutcomeClass.BUSINESS_OUTCOME, business_outcome_code="DEPOSIT_BELOW_MINIMUM",
                    message_template="The requested initial deposit is below the account minimum - a declined request, not a system error.",
                )
            ],
            risk_class=RiskClass.SAFE_REVERSIBLE,
        ),
        Step(
            step_id="s8", description="click Confirm to finalize the new account", action=ActionType.CLICK,
            target=LocatorStack(candidates=[_role_name("button", "Confirm"), _coords(300, 160)]),
            checkpoint=Checkpoint(
                kind=CheckpointKind.ELEMENT_TEXT_MATCHES,
                locator=LocatorStack(candidates=[Locator(strategy=LocatorStrategy.TEXT, value="Account opened successfully", rationale="literal success banner text")]),
                pattern="Account opened successfully", description="success banner shown after confirming",
            ),
            on_error=[
                OutcomeClassifier(
                    classifier_id="session_expired_mid_confirm",
                    match=MatchCondition(url_pattern=r"/session-expired"),
                    classification=OutcomeClass.RECOVERABLE,
                    recovery=RecoveryAction(
                        action=RecoveryActionType.REFRESH_AND_RESUME,
                        dismiss_locator=LocatorStack(candidates=[_role_name("link", "Re-authenticate")]),
                        max_attempts=1, backoff_ms=200,
                    ),
                    message_template="Session expired mid-submission; re-authenticated and resubmitted the confirmation.",
                )
            ],
            risk_class=RiskClass.RISKY_IRREVERSIBLE,  # opens a real account - gated on human confirmation
        ),
        Step(
            step_id="s9", description="extract the new account number", action=ActionType.EXTRACT_TEXT,
            target=LocatorStack(candidates=[
                Locator(strategy=LocatorStrategy.RELATIVE, value='row_containing:"New Account Number:" -> cell[2]',
                        rationale="table has no test ids; row-relative lookup survives column reordering"),
                Locator(strategy=LocatorStrategy.XPATH, value='//tr[contains(., "New Account Number:")]/td[2]',
                        rationale="structural fallback if row-relative resolution is unavailable"),
            ]),
            checkpoint=Checkpoint(kind=CheckpointKind.EXTRACTED_VALUE_MATCHES, pattern=r"^[A-Z]{2,4}-\d+-\d+$", description="account number extracted and well-formed"),
            risk_class=RiskClass.SAFE_REVERSIBLE,
        ),
    ]

    return CapabilityArtifact(
        capability=CapabilityMeta(
            name="open_sub_account", version="1.0.0", display_name="Open Sub-Account",
            description=(
                "Open a new sub-account (Youth Savings, Holiday Club, or Money Market) for an "
                "existing member and return the new account number. Mutating and irreversible - "
                "the final confirmation step requires human approval before it executes."
            ),
        ),
        target=TargetSpec(
            surface_type=SurfaceType.LEGACY_WEB, base_url="http://127.0.0.1:5055",
            entry_path="/members/search", allowlist_ref="mockapp_default",
        ),
        inputs=[
            ParamSpec(name="member_id", type=ParamType.STRING, description="Member ID to open the sub-account for.", redaction=RedactionPolicy.MASK, example="10234"),
            ParamSpec(name="account_type", type=ParamType.ENUM, description="Type of sub-account to open.", redaction=RedactionPolicy.NONE, example="Youth Savings", enum_values=["Youth Savings", "Holiday Club", "Money Market"]),
            ParamSpec(name="initial_deposit", type=ParamType.DECIMAL, description="Initial deposit amount in USD (minimum $25.00).", redaction=RedactionPolicy.NONE, example="100.00"),
        ],
        outputs=[
            OutputSpec(name="account_number", type=ParamType.STRING, produced_by_step_id="s9", description="The newly opened account's number.", redaction=RedactionPolicy.MASK),
        ],
        checkpoint=steps[-1].checkpoint,
        steps=steps,
        global_error_handlers=[],
        provenance=ProvenanceMeta(
            discovery_run_id="hand_authored_v1",
            discovered_at=datetime.now(timezone.utc),
            discovered_by_model="hand-authored (developer review pass, see build_open_sub_account_artifact.py)",
            review_status="approved",
            reviewed_by="developer (hardened: parameterized s3's row-disambiguation fallback with "
            "{member_id}, state-proving checkpoints on s1/s2/s5/s6 - see REPORT.md)",
        ),
    )


if __name__ == "__main__":
    path = save_artifact(build_open_sub_account_artifact())
    print(f"saved: {path}")
