from src.artifact.schema import RedactionPolicy
from src.safety.redaction import redact, redact_params, redact_text


def test_redact_mask():
    assert redact("10234", RedactionPolicy.MASK) == "1***4"


def test_redact_none_passthrough():
    assert redact("10234", RedactionPolicy.NONE) == "10234"


def test_redact_omit():
    assert redact("secret", RedactionPolicy.OMIT) == "[omitted]"


def test_redact_hash_is_stable_and_not_the_raw_value():
    h1 = redact("10234", RedactionPolicy.HASH)
    h2 = redact("10234", RedactionPolicy.HASH)
    assert h1 == h2
    assert "10234" not in h1


def test_redact_params_masks_declared_field():
    out = redact_params({"member_id": "10234"}, {"member_id": RedactionPolicy.MASK})
    assert out == {"member_id": "1***4"}


def test_redact_params_defaults_undeclared_to_mask():
    out = redact_params({"unknown_field": "10234"}, {})
    assert out == {"unknown_field": "1***4"}


# ----------------------------------------------- redact_text (Fix 5) ----

def test_redact_text_masks_url_path_segment():
    url = "http://127.0.0.1:5055/members/10234/open-sub-account/confirm"
    out = redact_text(url, {"member_id": "10234"}, {"member_id": RedactionPolicy.MASK})
    assert out == "http://127.0.0.1:5055/members/1***4/open-sub-account/confirm"
    assert "10234" not in out


def test_redact_text_masks_value_inside_error_message():
    error = 'TimeoutError: Locator.click: Timeout 1500ms exceeded.\n  - locator resolved to <a href="/members/10234">View</a>'
    out = redact_text(error, {"member_id": "10234"}, {"member_id": RedactionPolicy.MASK})
    assert "10234" not in out
    assert "1***4" in out
    assert "TimeoutError" in out  # rest of the diagnostic text is preserved


def test_redact_text_leaves_none_policy_fields_untouched():
    text = "balance is $4210.55 for member 10234"
    out = redact_text(text, {"member_id": "10234", "note": "$4210.55"}, {"member_id": RedactionPolicy.MASK, "note": RedactionPolicy.NONE})
    assert "$4210.55" in out  # NONE policy - not redacted
    assert "10234" not in out  # MASK policy - redacted


def test_redact_text_multiple_occurrences_all_masked():
    text = "10234 appears twice: /members/10234"
    out = redact_text(text, {"member_id": "10234"}, {"member_id": RedactionPolicy.MASK})
    assert "10234" not in out
    assert out.count("1***4") == 2


def test_redact_text_is_idempotent():
    """Re-applying redact_text to already-redacted text is a no-op - the raw
    value no longer appears, so nothing further to replace. This is what makes
    the belt-and-suspenders redaction pass in executor.py's _finish() safe to
    apply on top of per-site redaction already done upstream."""
    text = "url=/members/10234"
    once = redact_text(text, {"member_id": "10234"}, {"member_id": RedactionPolicy.MASK})
    twice = redact_text(once, {"member_id": "10234"}, {"member_id": RedactionPolicy.MASK})
    assert once == twice
