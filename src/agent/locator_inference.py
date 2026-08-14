"""Builds ranked LocatorStacks for a recorded artifact from what discovery observed.

This is the record-time counterpart to src/replay/locator.py's resolver: given
the element metadata captured at the moment an action was taken, decide which
locator strategy should be rank 1 and which are fallbacks, with an honest
rationale for each. Ranking is uniqueness-aware - a role+name pair is only
promoted to rank 1 when it is unique among the elements observed on that page;
otherwise a row/label-relative locator (robust on hostile table markup) takes
priority and role+name is kept as a demoted fallback rather than dropped.
"""

from __future__ import annotations

from typing import Any

from src.artifact.schema import Locator, LocatorStack, LocatorStrategy


def infer_locator_stack_for_ref(meta: dict[str, Any], page_elements: list[dict[str, Any]]) -> LocatorStack:
    role = meta["role"]
    name = meta.get("name") or ""

    role_name_candidate: Locator | None = None
    if name:
        same_role_name = [e for e in page_elements if e["role"] == role and (e.get("name") or "") == name]
        unique = len(same_role_name) == 1
        role_name_candidate = Locator(
            strategy=LocatorStrategy.ROLE_NAME,
            value=f"{role}|{name}",
            rationale=(
                "accessible role+name, unique on this page - survives markup changes"
                if unique
                else "accessible role+name, NOT unique on this page (e.g. repeated link text) - "
                "kept as a fallback, demoted below a disambiguating locator"
            ),
        )
        role_name_unique = unique
    else:
        role_name_unique = False

    form_field_roles = {"textbox", "combobox", "checkbox"}

    relative_candidate: Locator | None = None
    if meta.get("label_cell_text") and role in form_field_roles:
        relative_candidate = Locator(
            strategy=LocatorStrategy.RELATIVE,
            value=f'label_cell:"{meta["label_cell_text"]}" -> input',
            rationale="legacy table layout has no <label for> association; located via the preceding label cell's text",
        )
    elif meta.get("row_text") and role == "link":
        relative_candidate = Locator(
            strategy=LocatorStrategy.RELATIVE,
            value=f'row_containing:"{meta["row_text"]}" -> link',
            rationale="disambiguates repeated link text (e.g. multiple 'View' links) via row context",
        )

    candidates: list[Locator] = []
    if role_name_candidate and role_name_unique:
        candidates.append(role_name_candidate)
        if relative_candidate:
            candidates.append(relative_candidate)
    else:
        if relative_candidate:
            candidates.append(relative_candidate)
        if role_name_candidate:
            candidates.append(role_name_candidate)

    if meta.get("html_name"):
        candidates.append(
            Locator(
                strategy=LocatorStrategy.CSS,
                value=f'{meta["tag"]}[name="{meta["html_name"]}"]',
                rationale="structural fallback via the form field's name attribute - required for form "
                "submission, so unlikely to change even when visible markup does",
            )
        )

    candidates.append(
        Locator(
            strategy=LocatorStrategy.COORDINATES,
            value=f'{meta["x"]},{meta["y"]}',
            rationale="last resort from this observation - breaks on any layout shift",
        )
    )
    return LocatorStack(candidates=candidates)


def build_relative_cell_locator(row_containing: str, cell_index: int) -> LocatorStack:
    """cell_index is 0-indexed (as supplied by the extract_cell tool call); the
    RELATIVE grammar's cell[N] is documented as 1-indexed (src/replay/locator.py),
    so it is converted here."""
    return LocatorStack(
        candidates=[
            Locator(
                strategy=LocatorStrategy.RELATIVE,
                value=f'row_containing:"{row_containing}" -> cell[{cell_index + 1}]',
                rationale="table has no test ids; row-relative lookup survives column reordering "
                "better than an nth-child css selector would",
            ),
            Locator(
                strategy=LocatorStrategy.XPATH,
                value=f'//tr[contains(., "{row_containing}")]/td[{cell_index + 1}]',
                rationale="structural fallback if row-relative resolution is unavailable",
            ),
        ]
    )
