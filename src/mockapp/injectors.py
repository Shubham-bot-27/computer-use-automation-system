"""Query-param-driven fault injection for the mock app.

Visiting any URL with `?inject=<mode>` primes the Flask session with that mode, so it
persists across the multi-page flow (search -> detail -> open-sub-account -> confirm)
the same way a real exceptional state would apply to a whole user session, not just one
request. `?inject=clear` resets it. This is what lets discovery and replay runs
exercise the same exceptional states on demand and deterministically.
"""

from __future__ import annotations

from enum import Enum

from flask import session


class InjectMode(str, Enum):
    NONE = "none"
    NOT_FOUND = "not_found"
    VALIDATION_ERROR = "validation_error"
    SESSION_TIMEOUT = "session_timeout"
    CONFIRM_DIALOG = "confirm_dialog"
    SLOW = "slow"


SESSION_KEY = "inject_mode"


def prime_from_request_args(args) -> None:
    raw = args.get("inject")
    if raw is None:
        return
    if raw == "clear":
        session.pop(SESSION_KEY, None)
        return
    if raw in {m.value for m in InjectMode}:
        session[SESSION_KEY] = raw


def current_mode() -> InjectMode:
    return InjectMode(session.get(SESSION_KEY, InjectMode.NONE.value))
