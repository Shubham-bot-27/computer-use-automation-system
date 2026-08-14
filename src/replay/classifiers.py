"""Evaluates declared OutcomeClassifiers against live page state.

Detection is entirely declarative - a classifier's MatchCondition is checked
against observable page state (URL, element presence, element/page text). This
module never asks an LLM to decide what state the page is in; that is exactly
what would make replay non-deterministic.
"""

from __future__ import annotations

import re
from typing import Any

from playwright.sync_api import Page

from src.artifact.schema import MatchCondition, OutcomeClassifier
from src.replay.locator import LocatorResolutionError, resolve_locator_stack, substitute_params


def _condition_matches(page: Page, cond: MatchCondition, params: dict[str, Any]) -> bool:
    if cond.url_pattern is not None:
        try:
            pattern = substitute_params(cond.url_pattern, params, escape_for_regex=True)
        except KeyError:
            return False
        if not re.search(pattern, page.url):
            return False

    if cond.locator is not None:
        try:
            resolved = resolve_locator_stack(page, cond.locator, timeout_ms=1200, params=params)
        except LocatorResolutionError:
            return False
        if cond.text_pattern is not None:
            try:
                pattern = substitute_params(cond.text_pattern, params, escape_for_regex=True)
            except KeyError:
                return False
            text = resolved.locator.inner_text() if resolved.locator else ""
            if not re.search(pattern, text):
                return False
        return True

    if cond.text_pattern is not None:
        try:
            pattern = substitute_params(cond.text_pattern, params, escape_for_regex=True)
        except KeyError:
            return False
        body_text = page.locator("body").inner_text()
        if not re.search(pattern, body_text):
            return False

    return True


def find_matching_classifier(
    page: Page, classifiers: list[OutcomeClassifier], params: dict[str, Any] | None = None,
) -> OutcomeClassifier | None:
    for classifier in classifiers:
        if _condition_matches(page, classifier.match, params or {}):
            return classifier
    return None
