# Evidence index

All runs below are real: a live Playwright browser against the mock app in `src/mockapp/`, using
the saved artifacts in `artifacts/`. Discovery additionally made real calls to the Anthropic API
(`claude-sonnet-5`) — it is not re-run for evidence refreshes (costs money, and the point of
deterministic replay is that it doesn't need to be). The discovery evidence below is the original,
unmodified capture from that run.

Screenshots in `screenshots/` are labeled by scenario and PII-scrubbed: member IDs and account
numbers are masked client-side (`X***Y` — the same `first char + stars + last char` scheme
`src/safety/redaction.py` uses for logs) before capture, so the mask is baked into the pixels, not
just a metadata claim. The one exception is documented below.

## Artifact versioning (discovered → reviewed → hardened)

```
lookup_savings_balance.v1.0.0.json   discovered (draft)   the authentic, unedited LLM-produced artifact
                ↓  cli.py annotate
lookup_savings_balance.v1.1.0.json   reviewed (approved)  + declared member_not_found classifier
                ↓  cli.py harden
lookup_savings_balance.v1.2.0.json   hardened (approved)  + {member_id}-parameterized locator/checkpoint,
                                                             state-proving checkpoints (s1/s2), masked
                                                             savings_balance output
```

**v1.0.0 is untouched except for one field**: `provenance.transcript_ref` was rewritten from an
absolute Windows path (`D:\assignment\evidence\...`) to a repo-relative one
(`evidence/discovery_.../log.jsonl`) — a stored-path fix, not a change to anything the model
discovered. Confirmed by diff: that's the only line that differs from the artifact as originally
saved. The literal `"10234"` row-disambiguation anchor and the empty `on_error: []` in v1.0.0 are
exactly what the model produced and are preserved as the honest record of that.

**v1.1.0** is regenerated (not hand-edited) by re-running `annotate_lookup_savings_balance()` against
the corrected v1.0.0, so it picks up the portable `transcript_ref` and is otherwise byte-for-byte
what it was before.

**v1.2.0** is new. All replay demos below run against it. What changed and why is in REPORT.md §2/§3;
in short:
- Step `s3`'s row-disambiguation fallback locator changed from the literal `row_containing:"10234"
  -> link` (what the model happened to observe at discovery time) to `row_containing:"{member_id}"
  -> link` — resolved against the real input at replay time. Verified against a **different**
  member id (`20001`, `10777`) to prove it's genuinely generic, not just re-tested with the same id.
- `s3`'s own `URL_MATCHES` checkpoint had the same hardcoding bug independently (`pattern:
  "/members/10234"`, no `{member_id}`) — confirmed as a **real, reproducible failure** on v1.1.0
  when replayed with `member_id=20001` before fixing it (see "Regression proof" below).
- `s1`/`s2` checkpoints upgraded from re-asserting the just-acted-on element (`element_visible` on
  the input you just typed into, or the button you just clicked) to actually confirming the typed
  value landed (`element_value_matches`) and that a results *state* rendered (`element_visible` on
  the "Results for" heading, not the button).
- `savings_balance` output redaction flipped `none` → `mask` (regulated financial data — masked in
  logs/evidence, still returned raw to the calling agent; see "Two-axis redaction" below).

`open_sub_account.v1.0.0.json` (hand-authored, stays at v1.0.0 — see REPORT.md §7) was edited in
place the same way: `s3` gained the same `{member_id}`-parameterized fallback (closing the gap
REPORT.md previously documented as a known limitation), and `s1`/`s2`/`s5`/`s6` got the same
state-proving checkpoint upgrade.

### Regression proof (why this wasn't cosmetic)

Replaying `lookup_savings_balance.v1.1.0.json` (pre-hardening) with `member_id=20001` — a real,
valid member, just not the one the model happened to search for at discovery time — genuinely fails:

```
HARD_FAILURE at s3: expected='navigation resulted from click'
observed='checkpoint not satisfied; url=http://127.0.0.1:5055/members/2***1'
```

The same call against `v1.2.0` succeeds and returns member 20001's real balance (`$9899.12`,
matching `src/mockapp/fixtures.py`). This is the concrete bug Fix 1/3 closed, not just a schema
exercise — and note the URL in the v1.1.0 failure above is already masked (`2***1`), confirming the
URL-redaction fix (below) was active for this test too.

## Two-axis redaction

Every result has two audiences with different needs, and now two different values:
- **The calling agent** gets the real value — `savings_balance: "$4210.55"`, `account_number:
  "YOU-10234-78"` — returned directly from `replay_capability()`. That's the point of invoking the
  capability at all.
- **Logs and evidence** (`run_end.outputs`, DOM snapshots, any URL or captured error text) get the
  masked form per each field's declared `RedactionPolicy` — `redact_params()` for structured
  fields, `redact_text()` for free text (URLs, Playwright error strings, raw HTML). Applied at the
  point of each log write, plus a final idempotent pass in `_finish()` as a safety net.

Concretely, from the same run: the CLI printed `SUCCESS outputs={'savings_balance': '$4210.55'}` while
that run's `log.jsonl` `run_end` event recorded `"outputs": {"savings_balance": "$******5"}`.

## Scenario → screenshot → log/artifact index

| Scenario | Screenshot(s) | Backing run (log + artifact) |
|---|---|---|
| **Hostile surface** — nested tables, no `<label for>`, zero test IDs | [`screenshots/hostile_surface/01_search_form_no_labels.png`](screenshots/hostile_surface/01_search_form_no_labels.png) + [`...02_member_detail_nested_tables.png`](screenshots/hostile_surface/02_member_detail_nested_tables.png) — paired with raw DOM source (`*_dom_source.html`, also scrubbed) so the "no test IDs" claim is checkable, not just asserted (`grep -c 'id="\|data-testid'` → 0 across both pages; 5 nested `<table>` elements on the member detail page) | N/A — static navigation, not a recorded run. Target app: `src/mockapp/` |
| **Discovery: goal reached** | [`screenshots/discovery_goal_reached/step_04_goal_reached_REUSED_UNMASKED.png`](screenshots/discovery_goal_reached/step_04_goal_reached_REUSED_UNMASKED.png) — **reused, not regenerated**, per instruction not to re-run discovery. This is a copy of the original run's `step_04.png`; the original is untouched at `discovery_20260813T234044Z_23abed/screenshots/step_04.png`. **Not masked** — displayed member ID/balance are the fixed synthetic fixture in `src/mockapp/fixtures.py` (not real PII), and the file is a copy of an authentic historical capture rather than something newly generated for this pass. | [`discovery_20260813T234044Z_23abed/log.jsonl`](discovery_20260813T234044Z_23abed/log.jsonl) → [`artifacts/lookup_savings_balance.v1.0.0.json`](artifacts/lookup_savings_balance.v1.0.0.json) |
| **Replay: SUCCESS** (v1.2.0) | [`screenshots/replay_success/checkpoint_verified_savings_balance.png`](screenshots/replay_success/checkpoint_verified_savings_balance.png) — pixel-identical to the pre-hardening capture; none of the changed checkpoints alter what's rendered on screen, only how it's verified (see "Screenshots not re-captured" below) | [`replay_20260814T174151Z_dcafcc/log.jsonl`](replay_20260814T174151Z_dcafcc/log.jsonl) → `lookup_savings_balance.v1.2.0.json`; run dir also has `screenshots/success_checkpoint.png` |
| **Replay: BUSINESS_OUTCOME** (v1.2.0, `?inject=not_found`) | [`screenshots/replay_business_outcome/member_not_found.png`](screenshots/replay_business_outcome/member_not_found.png) | [`replay_20260814T174152Z_974476/log.jsonl`](replay_20260814T174152Z_974476/log.jsonl) — `classifier_matched` → `MEMBER_NOT_FOUND`; run dir also has `screenshots/classifier_member_not_found.png` |
| **Replay: HARD_FAILURE** (v1.2.0, `?inject=slow` + tight `--timeout-ms 1500`) | [`screenshots/replay_hard_failure/state_at_timeout_search_results.png`](screenshots/replay_hard_failure/state_at_timeout_search_results.png) | [`replay_20260814T174153Z_a905a9/log.jsonl`](replay_20260814T174153Z_a905a9/log.jsonl) — `run_end` carries `failed_step_id: "s3"`, `expected: "perform click"`, `observed` (URL inside the Playwright error text correctly masked: `.../members/1***4`); run dir also has `screenshots/failure_s3.png` + `dom_snapshots/failure_s3.txt` (auto-redacted) |
| **Replay: RECOVERABLE** (open_sub_account, `?inject=session_timeout`, auto-recovery, no human) | [`screenshots/replay_recoverable/01_session_expired_interstitial.png`](screenshots/replay_recoverable/01_session_expired_interstitial.png) + [`...02_reauthenticated_back_on_confirm_page.png`](screenshots/replay_recoverable/02_reauthenticated_back_on_confirm_page.png) | [`replay_20260814T174356Z_e9bd0a/log.jsonl`](replay_20260814T174356Z_e9bd0a/log.jsonl) — `classifier_matched` (`session_expired_mid_confirm`, url correctly masked) → `recovery_action` (`refresh_and_resume`) → `SUCCESS`; run dir also has `screenshots/classifier_session_expired_mid_confirm.png` |
| **Escalation: confirmation gate** (open_sub_account) | [`screenshots/escalation/01_risky_step_confirmation_gate.png`](screenshots/escalation/01_risky_step_confirmation_gate.png) | [`replay_20260814T174354Z_a82b87/log.jsonl`](replay_20260814T174354Z_a82b87/log.jsonl) — `risky_step_requires_confirmation` (step `s8`) → `intervention_requested` (`current_url` masked); run dir has `screenshots/escalation_ivr_bf0f394506.png` |
| **Escalation: human-in-control** | *(same visual moment as the gate in scripted-operator mode — see note below)* | run dir: `screenshots/human_in_control_ivr_bf0f394506.png` — captured at the exact `HUMAN_IN_CONTROL` transition |
| **Escalation: resumed after handoff** | [`screenshots/escalation/02_resumed_after_handoff_success.png`](screenshots/escalation/02_resumed_after_handoff_success.png) | same run — `control_state_change` → `RESUMING` → `AUTOMATION_IN_CONTROL` → `run_end: SUCCESS` (`outputs.account_number` masked in the log; real value returned to caller); run dir has `screenshots/resumed_ivr_bf0f394506.png` |

**Screenshots not re-captured**: none of the five fix-batch changes (parameterized locator, tightened
checkpoints, transcript_ref, two-axis redaction, URL/error-text redaction) alter what's rendered on
screen at any of the checkpoint moments above — they change how replay *verifies* state or what it
*logs*, not the page states visited. Verified directly: the fresh `success_checkpoint.png` captured
after hardening is pixel-identical in content to the pre-hardening capture (same member, same
accounts table). The curated `screenshots/` files are therefore untouched from the prior pass, except
for updating this table's links to the new run directories.

**Note on the "human-in-control" screenshot**: in `scripted` operator mode (the default, used for
all evidence above — see REPORT.md §5 for why), the stand-in operator approves the step immediately
upon gaining control, so the `human_in_control_*.png` and `escalation_ivr_*.png` captures are
pixel-identical — there's no visually distinct "waiting" moment because nothing is waiting. That
identity is itself the evidence that the control-state machine transitions
(`INTERVENTION_REQUESTED → HUMAN_IN_CONTROL → RESUMING → AUTOMATION_IN_CONTROL`) are real and
logged independently of what's on screen — see the `control_state_change` sequence in the log
rather than the pixels for proof of the handoff. Run `replay-sub-account --operator-mode
interactive --headed` locally to see a genuinely distinct human-in-control moment via the real
Playwright Inspector (`page.pause()`), where the pause is real wall-clock time waiting on a person.

## PII scan findings

Status as of this fix batch — all five numbered findings from the prior pass are now fixed at the
source, not just documented:

1. **DOM snapshots weren't redacted** (fixed previously) — `src/safety/redaction.py`'s
   `redact_text()` (renamed from `scrub_html()`, generalized beyond just HTML) wired into both
   DOM-snapshot capture points.
2. **`page.url` logged raw** in `classifier_matched`, `intervention_requested.current_url`,
   `failure_evidence_captured`, and inside captured Playwright error text (`run_end.observed`) —
   **now fixed**. `redact_text()` applied at every one of those write sites, plus a final pass in
   `executor.py`'s `_finish()` as a safety net (idempotent — see `tests/test_redaction.py`). Verified
   in the table above: every masked `1***4` / `2***1` you see in a URL or error string came from a
   real run, not a hand-edited example.
3. **The discovered artifact's fallback locator embedded the member ID as literal text** — **now
   fixed** for the replay-target versions: `v1.2.0`'s `s3` uses `row_containing:"{member_id}" ->
   link`, and `open_sub_account`'s `s3` gained the same parameterized fallback. This is the
   `ParamRef`-in-`Locator` extension described in REPORT.md §2 (schema now validates every
   `{param}` token against declared inputs — see `tests/test_schema.py`).

**Left as-is, deliberately, and re-confirmed still true**: the preserved discovery log
(`discovery_20260813T234044Z_23abed/log.jsonl`) still contains one raw, unmasked `10234` — in the
`run_start` event's `goal` field, the free-text goal handed to the LLM (not a declared/structured
param). There is no way to redact it there without breaking discovery itself, and per explicit
instruction this file was not touched by this fix batch. The value is synthetic mock fixture data
either way, not real PII.

## Determinism

Each of the five scenarios above was re-run against the hardened artifacts and produced the same
classification, step, and (for HARD_FAILURE) the same expected/observed text as the pre-hardening
runs — the fixes changed correctness (a different `member_id` now works) and evidence quality
(redaction), not the demonstrated behavior for `member_id=10234`. Separately, each of the four
replay outcome classes was run 3x back-to-back as its own verification pass (prior to this fix
batch) with zero variation in classification; see the conversation record for that transcript.

## Artifacts

- `artifacts/lookup_savings_balance.v1.0.0.json` — as discovered (draft, no error handlers).
- `artifacts/lookup_savings_balance.v1.1.0.json` — reviewed (approved): + `member_not_found`
  classifier.
- `artifacts/lookup_savings_balance.v1.2.0.json` — hardened (approved): + parameterized locator,
  state-proving checkpoints, masked `savings_balance`. **All replay demos above run against this
  version.**
- `artifacts/open_sub_account.v1.0.0.json` — hand-authored (see REPORT.md §7 "Cuts" for why),
  approved, hardened in place (same parameterization + checkpoint upgrades as v1.2.0). Backs the
  RECOVERABLE and escalation demos above.

Each run directory has `log.jsonl` (structured, redacted event log) and, where relevant,
`screenshots/` and `dom_snapshots/` (richer evidence captured automatically at failure/escalation/
classifier-match/success moments by the executor itself — `screenshots/` at the top level of this
folder is a separately curated, labeled index over the same underlying moments for easier review).
