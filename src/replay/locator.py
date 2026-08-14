"""Resolves a recorded LocatorStack against a live page, trying ranked candidates
in order. Used by replay (always) and by discovery's evidence/sanity checks.

RELATIVE strategy grammar (deliberately small - a purpose-built DSL for the
label/table patterns common in legacy banking UIs, not a general query language):

    label_cell:"<text>" -> input          nearest input/select/textarea in the cell
                                           after the one containing <text> (no
                                           <label for> in legacy table layouts)
    row_containing:"<text>" -> link        first link in the table row containing
                                           <text> (disambiguates repeated link text)
    row_containing:"<text>" -> cell[N]     the Nth cell (1-indexed) in the row
                                           containing <text>

Any locator value (and any Checkpoint.pattern) may reference a declared input via
{param_name} - e.g. row_containing:"{member_id}" -> link - resolved against the real
input for this run at the last possible moment, in resolve_locator_stack /
substitute_params below. Never bake a concrete customer value into a locator at
record time; that's what made the discovered artifact's row-disambiguation fallback
non-generic before this was added (see REPORT.md §2).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Union

from playwright.sync_api import Locator as PWLocator
from playwright.sync_api import Page

from src.artifact.schema import PARAM_TOKEN_RE, Locator, LocatorStack, LocatorStrategy

_LABEL_CELL_RE = re.compile(r'^label_cell:"(?P<text>.*)"\s*->\s*input$')
_ROW_LINK_RE = re.compile(r'^row_containing:"(?P<text>.*)"\s*->\s*link$')
_ROW_CELL_RE = re.compile(r'^row_containing:"(?P<text>.*)"\s*->\s*cell\[(?P<index>\d+)\]$')


def substitute_params(value: str, params: dict[str, Any], escape_for_regex: bool = False) -> str:
    """Replaces every {param_name} token in `value` with the real input value.

    Used for two different kinds of text with two different escaping needs:
    - Locator.value (a DSL string or literal text matched by Playwright) -> substitute
      the raw value as-is (escape_for_regex=False, the default).
    - Checkpoint.pattern (a regex matched with re.search) -> the substituted value must
      itself be regex-escaped so a param value containing regex metacharacters can't
      corrupt the pattern (escape_for_regex=True).

    Raises KeyError if the template references a param that isn't in `params` - this
    should only happen if the artifact schema's own validation (which checks every
    {param} token against declared inputs) was bypassed, so it's a real bug either way.
    """

    def _replace(m: re.Match) -> str:
        name = m.group(1)
        if name not in params:
            raise KeyError(f"locator/checkpoint template references undeclared or missing param {name!r}")
        text = str(params[name])
        return re.escape(text) if escape_for_regex else text

    return PARAM_TOKEN_RE.sub(_replace, value)


@dataclass
class ResolvedTarget:
    """What replay needs to act: either a resolvable Playwright locator, or a
    last-resort coordinate pair when every element-based candidate failed."""

    locator: PWLocator | None
    coordinates: tuple[float, float] | None
    resolved_by: Locator
    candidate_rank: int  # 0-indexed position in the stack that resolved


class LocatorResolutionError(Exception):
    def __init__(self, stack: LocatorStack):
        self.stack = stack
        super().__init__(f"no candidate in the locator stack resolved: {[c.strategy for c in stack.candidates]}")


def _resolve_one(page: Page, strategy: LocatorStrategy, value: str) -> Union[PWLocator, None]:
    if strategy == LocatorStrategy.ROLE_NAME:
        role, _, name = value.partition("|")
        return page.get_by_role(role, name=name)  # type: ignore[arg-type]

    if strategy == LocatorStrategy.LABEL_TEXT:
        return page.get_by_label(value)

    if strategy == LocatorStrategy.TEXT:
        return page.get_by_text(value, exact=False)

    if strategy == LocatorStrategy.RELATIVE:
        # get_by_text matches the innermost element containing the text, which is
        # what makes these resolutions safe on nested-table (framesety) layouts -
        # a plain `tr:has-text()` / `td:has-text()` filter also matches outer
        # ancestor containers that happen to contain the same text somewhere
        # inside their nested markup, and `.first` would then grab the wrong,
        # too-broad element.
        m = _LABEL_CELL_RE.match(value)
        if m:
            cell = page.get_by_text(m.group("text"), exact=False).first
            return cell.locator(
                "xpath=following-sibling::td[1]//input | "
                "following-sibling::td[1]//select | "
                "following-sibling::td[1]//textarea"
            )
        m = _ROW_LINK_RE.match(value)
        if m:
            anchor = page.get_by_text(m.group("text"), exact=False).first
            row = anchor.locator("xpath=ancestor::tr[1]")
            return row.locator(":scope > td a, :scope > td button").first
        m = _ROW_CELL_RE.match(value)
        if m:
            anchor = page.get_by_text(m.group("text"), exact=False).first
            row = anchor.locator("xpath=ancestor::tr[1]")
            return row.locator(":scope > td").nth(int(m.group("index")) - 1)
        raise ValueError(f"unparseable RELATIVE locator value: {value!r}")

    if strategy == LocatorStrategy.CSS:
        return page.locator(value)

    if strategy == LocatorStrategy.XPATH:
        return page.locator(f"xpath={value}")

    if strategy == LocatorStrategy.COORDINATES:
        return None  # handled by caller via coordinates, not a Locator

    raise ValueError(f"unknown locator strategy: {strategy}")


def resolve_locator_stack(
    page: Page, stack: LocatorStack, timeout_ms: int = 3000, params: dict[str, Any] | None = None,
) -> ResolvedTarget:
    """Try candidates in rank order. An element-based candidate is accepted only
    if it resolves to exactly one visible element within timeout_ms; coordinates
    are always accepted as the final fallback.

    `params` resolves any {param_name} template in a candidate's value against the
    real input for this run - substitution happens here, at the last possible
    moment, so the concrete value only ever exists transiently in memory. Callers
    must use `resolved_by` (the original, unsubstituted candidate) rather than the
    substituted value when logging which locator resolved - see substitute_params.
    """
    for rank, candidate in enumerate(stack.candidates):
        try:
            value = substitute_params(candidate.value, params or {})
        except KeyError:
            continue  # template references a param this call didn't supply - try the next candidate

        if candidate.strategy == LocatorStrategy.COORDINATES:
            x_str, _, y_str = value.partition(",")
            return ResolvedTarget(
                locator=None, coordinates=(float(x_str), float(y_str)),
                resolved_by=candidate, candidate_rank=rank,
            )
        try:
            loc = _resolve_one(page, candidate.strategy, value)
            loc.first.wait_for(state="visible", timeout=timeout_ms)
            if loc.count() >= 1:
                return ResolvedTarget(locator=loc.first, coordinates=None, resolved_by=candidate, candidate_rank=rank)
        except Exception:
            continue
    raise LocatorResolutionError(stack)
