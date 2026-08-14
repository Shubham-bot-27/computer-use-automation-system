# Computer-Use Automation System

An LLM discovers how to complete a goal in a real back-office web app, records what it did as a
typed, versioned **capability artifact**, and that artifact then **replays deterministically** —
no LLM in the loop — with a three-way result contract (success / business outcome / hard failure),
declared runtime-error handling, safety guardrails, and a real human-escalation handoff.

See [`REPORT.md`](REPORT.md) for the design write-up (architecture, schema, determinism, safety,
escalation, heterogeneity/multi-tenant story, and cuts).

## Setup

Requires Python 3.11+.

```bash
python -m venv .venv
source .venv/Scripts/activate        # Windows Git Bash; use .venv/bin/activate on macOS/Linux
pip install -e ".[dev]"
python -m playwright install chromium

cp .env.example .env
# edit .env and set ANTHROPIC_API_KEY (required only for `discover`; replay never calls the model)
```

`.env` is gitignored. `.env.example` documents every variable, including the mock app's host/port
and the allowlist domains.

## Running without live services

Everything runs locally against the mock app (`src/mockapp/`) — no external services, no real bank
system, no real credentials. `discover` is the only command that needs `ANTHROPIC_API_KEY`; `replay`
and `replay-sub-account` never call an LLM.

## Demo path

Open two terminals.

**Terminal 1 — start the target app:**

```bash
python -m src.mockapp.app
```

**Terminal 2 — run the agent, then replay the resulting artifact:**

```bash
# 1. Genuine LLM-driven discovery run -> saves lookup_savings_balance.v1.0.0.json (draft)
python cli.py discover --member-id 10234

# 2. Review pass: attach declared runtime-error classifiers, approve -> v1.1.0
python cli.py annotate

# 3. Hardening pass: parameterize the row-disambiguation locator with {member_id}
#    (replacing the literal id the model happened to observe), tighten checkpoints
#    to prove state rather than re-asserting the acted-on element, mask the
#    savings_balance output -> v1.2.0. See REPORT.md §2/§3/§6.
python cli.py harden

# 4. Deterministic replay - no LLM - three outcome classes on v1.2.0:
python cli.py replay --member-id 10234                                   # SUCCESS
python cli.py replay --member-id 10234 --inject not_found                # BUSINESS_OUTCOME
python cli.py replay --member-id 10234 --inject slow --timeout-ms 1500   # HARD_FAILURE

# 5. Second capability (hand-authored - see REPORT.md "Cuts"): a risky, mutating flow.
#    The final Confirm step is risk_class=risky_irreversible, so replay pauses and
#    hands off to a human operator before executing it, then resumes on the SAME
#    live session.
python cli.py replay-sub-account --member-id 10234 --account-type "Youth Savings" --initial-deposit 75.00

# 6. Same capability, but the mock injects a session timeout mid-submission - a
#    DECLARED recoverable condition, auto-recovered without any human involved:
python cli.py replay-sub-account --member-id 10234 --account-type "Money Market" --initial-deposit 500.00 --inject session_timeout
```

Every run writes structured JSONL logs (and, on escalation/failure, a screenshot + DOM snapshot) to
`/evidence/<run_id>/`. A saved example of each is already checked in under `/evidence/` — see
`/evidence/README.md` (inline below) for what each run demonstrates.

### Interactive (real) human handoff

`replay-sub-account --operator-mode interactive --headed` uses Playwright's own Inspector
(`page.pause()`) instead of the scripted stand-in operator — a genuine pause/manual-control/resume
on the live browser window, for a person actually sitting at the machine. The scripted mode is the
default because it's reproducible in a terminal; see REPORT.md "Escalation & handoff" for why both
exist and what's real vs. mocked.

## Fault injection

The mock app (`src/mockapp/injectors.py`) supports `?inject=<mode>` (persisted for the rest of the
browser session via a cookie) so replay's error-handling can be exercised on demand:
`not_found`, `validation_error`, `session_timeout`, `confirm_dialog`, `slow`.

## Tests

```bash
python -m pytest tests/ -q
```

Covers the artifact schema's validators, the safety allowlist, and the replay result contract
(32 tests, no live browser required).

## Repo layout

```
cli.py                      entry point: discover / annotate / replay / replay-sub-account
src/mockapp/                 hostile target app (Flask, nested tables, no test ids)
src/artifact/                CapabilityArtifact schema (Pydantic) + JSON store
src/agent/                   discovery loop: Playwright perception/actuation + Claude tool-calling
src/replay/                  deterministic executor, locator resolver, classifiers, result contract
src/safety/                  allowlist enforcement + redaction
src/escalation/              control-transfer state machine, intervention request, operator handoff
evidence/                    saved example artifacts + logs from real discovery/replay runs
tests/
```
