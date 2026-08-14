"""Hostile mock 'credit union back-office' target application.

Server-rendered, nested-table layout, no test ids, no semantic markup, no API — the
kind of surface described in the assignment brief as the common case in this
environment. Supports two multi-step flows:

  1. search member -> member detail -> read savings balance   (read-only)
  2. member detail -> open sub-account -> confirm             (risky/irreversible)

And five query-param-driven fault injections (see injectors.py) so the discovery and
replay runs can exercise the runtime error taxonomy on demand and deterministically:
?inject=not_found | validation_error | session_timeout | confirm_dialog | slow
"""

from __future__ import annotations

import time

from flask import Flask, redirect, render_template, request, session, url_for

from src.mockapp import fixtures
from src.mockapp.injectors import InjectMode, current_mode, prime_from_request_args

app = Flask(__name__)
app.secret_key = "mock-app-not-a-real-secret"  # local demo target only, never used for real data

MIN_INITIAL_DEPOSIT = 25.00
SLOW_DELAY_SECONDS = 4


@app.before_request
def _prime_injection():
    prime_from_request_args(request.args)


@app.route("/")
def home():
    return render_template(
        "home.html",
        member_count=len(fixtures.MEMBERS),
        inject_mode=current_mode().value,
    )


@app.route("/members/search")
def members_search():
    query = request.args.get("q", "")
    searched = bool(query.strip())
    if not searched:
        return render_template("search.html", query=query, searched=False, results=[])

    if current_mode() == InjectMode.NOT_FOUND:
        results = []
    else:
        results = fixtures.search_members(query)
    return render_template("search.html", query=query, searched=True, results=results)


@app.route("/members/<member_id>")
def member_detail(member_id: str):
    if current_mode() == InjectMode.SLOW:
        time.sleep(SLOW_DELAY_SECONDS)
    member = fixtures.get_member(member_id)
    if member is None:
        return render_template("search.html", query=member_id, searched=True, results=[]), 200
    return render_template("member_detail.html", member=member)


@app.route("/members/<member_id>/open-sub-account", methods=["GET"])
def open_sub_account_form(member_id: str):
    member = fixtures.get_member(member_id)
    if member is None:
        return render_template("search.html", query=member_id, searched=True, results=[]), 200
    return render_template("open_sub_account_form.html", member=member, error=None,
                            account_type=None, initial_deposit=None)


@app.route("/members/<member_id>/open-sub-account", methods=["POST"])
def open_sub_account_submit(member_id: str):
    member = fixtures.get_member(member_id)
    if member is None:
        return render_template("search.html", query=member_id, searched=True, results=[]), 200

    account_type = request.form.get("account_type", "")
    raw_deposit = request.form.get("initial_deposit", "")
    try:
        deposit = float(raw_deposit)
    except ValueError:
        deposit = -1.0

    forced_invalid = current_mode() == InjectMode.VALIDATION_ERROR
    if forced_invalid or deposit < MIN_INITIAL_DEPOSIT:
        error = f"Initial deposit must be at least ${MIN_INITIAL_DEPOSIT:.2f}."
        return render_template(
            "open_sub_account_form.html", member=member, error=error,
            account_type=account_type, initial_deposit=raw_deposit,
        )

    return redirect(url_for(
        "open_sub_account_confirm_page",
        member_id=member_id, account_type=account_type, initial_deposit=deposit,
    ))


@app.route("/members/<member_id>/open-sub-account/confirm", methods=["GET"])
def open_sub_account_confirm_page(member_id: str):
    member = fixtures.get_member(member_id)
    account_type = request.args.get("account_type", "")
    initial_deposit = float(request.args.get("initial_deposit", "0"))
    return render_template(
        "open_sub_account_confirm.html", member=member,
        account_type=account_type, initial_deposit=initial_deposit,
        confirm_dialog=(current_mode() == InjectMode.CONFIRM_DIALOG),
    )


@app.route("/members/<member_id>/open-sub-account/confirm", methods=["POST"])
def open_sub_account_confirm_submit(member_id: str):
    member = fixtures.get_member(member_id)
    account_type = request.form.get("account_type", "")
    initial_deposit = float(request.form.get("initial_deposit", "0"))

    if current_mode() == InjectMode.SESSION_TIMEOUT and not session.get("reauthed"):
        next_url = url_for(
            "open_sub_account_confirm_page",
            member_id=member_id, account_type=account_type, initial_deposit=initial_deposit,
        )
        return redirect(url_for("session_expired", next=next_url))

    account = fixtures.open_sub_account(member_id, account_type, initial_deposit)
    return render_template("open_sub_account_success.html", member=member, account=account)


@app.route("/session-expired")
def session_expired():
    return render_template("session_expired.html", next_url=request.args.get("next", "/"))


@app.route("/reauth")
def reauth():
    session["reauthed"] = True
    return redirect(request.args.get("next", "/"))


if __name__ == "__main__":
    from src.common.config import load_config

    cfg = load_config()
    app.run(host=cfg.mockapp_host, port=cfg.mockapp_port, debug=True, use_reloader=False)
