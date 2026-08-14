"""Redaction helpers applied before anything touches a log or an artifact.

Policy is declared per-field in the artifact schema (RedactionPolicy) and
enforced here, in exactly one place, so discovery logging, replay logging, and
evidence capture all redact the same way.
"""

from __future__ import annotations

import hashlib
from typing import Any

from src.artifact.schema import RedactionPolicy


def _mask(value: str) -> str:
    if len(value) <= 2:
        return "*" * len(value)
    return f"{value[0]}{'*' * (len(value) - 2)}{value[-1]}"


def _hash(value: str) -> str:
    return "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]


def redact(value: Any, policy: RedactionPolicy) -> Any:
    """Apply a declared redaction policy to a single value, for logging/evidence."""
    if policy == RedactionPolicy.NONE:
        return value
    if policy == RedactionPolicy.OMIT:
        return "[omitted]"
    text = str(value)
    if policy == RedactionPolicy.MASK:
        return _mask(text)
    if policy == RedactionPolicy.HASH:
        return _hash(text)
    raise ValueError(f"unknown redaction policy: {policy}")


def redact_params(values: dict[str, Any], policies: dict[str, RedactionPolicy]) -> dict[str, Any]:
    """Redact a dict of param values using a name->policy mapping. Unknown keys are
    masked by default (fail closed - an undeclared param is treated as sensitive)."""
    return {
        name: redact(value, policies.get(name, RedactionPolicy.MASK))
        for name, value in values.items()
    }


def redact_text(text: str, values: dict[str, Any], policies: dict[str, RedactionPolicy]) -> str:
    """Best-effort redaction of unstructured text - raw HTML (DOM snapshots), page
    URLs, captured error strings - before it's written to evidence. Structured
    fields go through redact_params(); free text doesn't have that structure, so
    this instead replaces every literal occurrence of each MASK/HASH/OMIT-policy
    param's raw value with its redacted form (e.g. a URL path segment, or a value
    embedded in a Playwright error message). Applied at every point the executor
    and operator surface write a URL or captured error text to a log or evidence
    file, so a run's own diagnostics never leak what its own params field already
    redacts. Not a substitute for not capturing sensitive text at all - just
    consistent with what the rest of the evidence trail already does."""
    for name, value in values.items():
        policy = policies.get(name, RedactionPolicy.MASK)
        if policy == RedactionPolicy.NONE:
            continue
        raw = str(value)
        if not raw:
            continue
        text = text.replace(raw, str(redact(raw, policy)))
    return text
