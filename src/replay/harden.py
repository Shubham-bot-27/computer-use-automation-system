"""Builds lookup_savings_balance.v1.2.0.json - the hardened, parameterized
replay target - from v1.1.0.

Three changes, all documented in REPORT.md §2/§3/§4/§6/§7:

1. Parameterized locator: step s3's row-disambiguation fallback and its own
   URL checkpoint stop hardcoding the literal member id observed at discovery
   time and instead reference the declared input via {member_id} templating,
   substituted at replay time (src/replay/locator.py:substitute_params). This
   is also the canonicalization seam for the multi-tenant story (REPORT.md
   §4) - the same mechanism generalizes to /members/:id-style patterns.
2. Real checkpoints: s1 and s2 previously re-asserted the element just acted
   on ("input field present after typing", "clicked element still present"),
   which proves nothing about whether the action actually took effect. s1 now
   confirms the typed value actually landed (element_value_matches); s2 now
   confirms the search RESULT state rendered, not just that the button is
   still on the page.
3. savings_balance is regulated financial data: redaction flips to `mask` so
   it's masked in logs/evidence while the executor still returns the real
   value to the calling agent (the two-axis redaction model, REPORT.md §6).

v1.0.0 (the authentic discovered draft) and v1.1.0 (the first reviewed pass,
which only added the not_found classifier) are untouched by this script.
"""

from __future__ import annotations

from src.artifact.schema import (
    Checkpoint,
    CheckpointKind,
    Locator,
    LocatorStack,
    LocatorStrategy,
    RedactionPolicy,
)
from src.artifact.store import load_artifact, save_artifact


def harden_lookup_savings_balance(source_path, target_version: str = "1.2.0"):
    artifact = load_artifact(source_path)
    steps = list(artifact.steps)

    for i, step in enumerate(steps):
        if step.step_id == "s1":
            # element_visible -> element_value_matches: prove the typed value
            # actually landed in the field, not just that the field exists.
            steps[i] = step.model_copy(
                update={
                    "checkpoint": Checkpoint(
                        kind=CheckpointKind.ELEMENT_VALUE_MATCHES,
                        locator=step.target,
                        pattern=r"^{member_id}$",
                        description="typed member_id value confirmed present in the search box's own value, "
                        "not just that the field exists",
                    )
                }
            )
        elif step.step_id == "s2":
            # element_visible(button) -> element_visible(results heading): prove the
            # search actually rendered a results state, not just that the button used
            # to trigger it is still on screen (which is true whether or not it worked).
            results_locator = LocatorStack(
                candidates=[
                    Locator(
                        strategy=LocatorStrategy.TEXT, value="Results for",
                        rationale="only rendered once a search has actually executed; proves the click "
                        "produced a state change, not merely that the button survived the click",
                    )
                ]
            )
            steps[i] = step.model_copy(
                update={
                    "checkpoint": Checkpoint(
                        kind=CheckpointKind.ELEMENT_VISIBLE,
                        locator=results_locator,
                        description="search results state rendered (distinct from the pre-search form state)",
                    )
                }
            )
        elif step.step_id == "s3":
            candidates = list(step.target.candidates)
            for j, c in enumerate(candidates):
                if c.strategy == LocatorStrategy.RELATIVE:
                    candidates[j] = Locator(
                        strategy=LocatorStrategy.RELATIVE,
                        value='row_containing:"{member_id}" -> link',
                        rationale="disambiguates repeated link text (e.g. multiple 'View' links) via the "
                        "row's own member_id - parameterized so this generalizes to any member_id and any "
                        "tenant's row layout, rather than being hardcoded to the id seen at discovery time",
                    )
            steps[i] = step.model_copy(
                update={
                    "target": step.target.model_copy(update={"candidates": candidates}),
                    "checkpoint": Checkpoint(
                        kind=CheckpointKind.URL_MATCHES,
                        pattern=r"/members/{member_id}$",
                        description="navigated to the detail page for the specific member that was searched, "
                        "not just any /members/* page",
                    ),
                }
            )

    bound_outputs = [
        out.model_copy(update={"redaction": RedactionPolicy.MASK}) if out.name == "savings_balance" else out
        for out in artifact.outputs
    ]

    updated = artifact.model_copy(
        update={
            "capability": artifact.capability.model_copy(update={"version": target_version}),
            "steps": steps,
            "outputs": bound_outputs,
            "provenance": artifact.provenance.model_copy(
                update={
                    "review_status": "approved",
                    "reviewed_by": "developer (hardening pass: parameterized locator, "
                    "state-proving checkpoints, mask-redacted savings_balance - see REPORT.md)",
                }
            ),
        }
    )
    return save_artifact(updated)


if __name__ == "__main__":
    from src.common.config import ARTIFACTS_DIR

    src = ARTIFACTS_DIR / "lookup_savings_balance.v1.1.0.json"
    out = harden_lookup_savings_balance(src)
    print(f"hardened artifact saved to {out}")
