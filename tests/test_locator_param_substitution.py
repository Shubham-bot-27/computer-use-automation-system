"""Unit tests for {param_name} templating in Locator.value / Checkpoint.pattern
(Fix 1: parameterized locators, replacing the discovered artifact's hardcoded
row-disambiguation anchor). Pure-logic substitution tests live here; the
live-browser multi-row disambiguation test is in
test_locator_param_substitution_live.py (needs a running mock app + Playwright).
"""

import pytest

from src.replay.locator import substitute_params


def test_substitute_params_replaces_single_token():
    assert substitute_params('row_containing:"{member_id}" -> link', {"member_id": "10777"}) == \
        'row_containing:"10777" -> link'


def test_substitute_params_no_token_is_a_noop():
    assert substitute_params("button|Search", {"member_id": "10777"}) == "button|Search"


def test_substitute_params_multiple_tokens():
    assert substitute_params("{a}-{b}-{a}", {"a": "x", "b": "y"}) == "x-y-x"


def test_substitute_params_missing_param_raises_keyerror():
    with pytest.raises(KeyError):
        substitute_params("row_containing:\"{member_id}\" -> link", {})


def test_substitute_params_regex_escapes_when_requested():
    # A deposit amount like "75.00" must not let the "." match any character.
    pattern = substitute_params(r"^{initial_deposit}$", {"initial_deposit": "75.00"}, escape_for_regex=True)
    import re

    assert re.search(pattern, "75.00")
    assert not re.search(pattern, "75X00")  # would incorrectly match if "." weren't escaped


def test_substitute_params_no_escaping_by_default():
    # Locator.value substitution must NOT regex-escape - it's matched as literal
    # text/DSL by Playwright, not as a regex.
    assert substitute_params("{x}", {"x": "a.b"}) == "a.b"
