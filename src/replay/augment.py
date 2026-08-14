"""One-time review step: attach declared runtime-error classifiers to a
discovered (draft) artifact and bump its version.

This models the realistic workflow the assignment describes: discovery records
the happy path a human/reviewer watched; a review pass then declares what
exceptional states replay must recognize, and only then is the artifact
approved for unattended replay. Nothing here touches the LLM - classifiers are
plain declarative pattern matches (see src/replay/classifiers.py), which is
exactly what keeps replay deterministic.
"""

from __future__ import annotations

from src.artifact.schema import MatchCondition, OutcomeClass, OutcomeClassifier
from src.artifact.store import load_artifact, save_artifact


def annotate_lookup_savings_balance(source_path, target_version: str = "1.1.0"):
    artifact = load_artifact(source_path)

    not_found = OutcomeClassifier(
        classifier_id="member_not_found",
        match=MatchCondition(text_pattern="No matching member found"),
        classification=OutcomeClass.BUSINESS_OUTCOME,
        business_outcome_code="MEMBER_NOT_FOUND",
        message_template="No member found for the given ID - not an error, a valid search result.",
    )

    steps = list(artifact.steps)
    for i, step in enumerate(steps):
        if step.step_id == "s3":  # click the search-result "View" link
            steps[i] = step.model_copy(update={"on_error": [not_found]})

    updated = artifact.model_copy(
        update={
            "capability": artifact.capability.model_copy(update={"version": target_version}),
            "steps": steps,
            "provenance": artifact.provenance.model_copy(
                update={"review_status": "approved", "reviewed_by": "developer (manual review pass)"}
            ),
        }
    )
    return save_artifact(updated)


if __name__ == "__main__":
    from src.common.config import ARTIFACTS_DIR

    src = ARTIFACTS_DIR / "lookup_savings_balance.v1.0.0.json"
    out = annotate_lookup_savings_balance(src)
    print(f"annotated artifact saved to {out}")
