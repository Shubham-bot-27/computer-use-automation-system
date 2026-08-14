# Design Report

## 1. Architecture

Single Python process, no queues or services — the brief explicitly penalizes premature scaling
infrastructure, and nothing here needs it. Four boundaries, each independently testable:

```
target app (Flask, hostile markup) ──┐
                                      │
LLM (discovery only) ── Playwright ── agent/  (observe → decide → act, produces an artifact)
                                      │
                                artifact/ (Pydantic schema, JSON on disk)
                                      │
                                replay/  (executor + locator resolver + classifiers — no LLM)
                                      │
                          safety/ (allowlist, redaction)  +  escalation/ (state machine, handoff)
```

**Discovery and replay share almost nothing at runtime, deliberately.** Discovery drives the page
directly (`page.locator(SELECTOR).nth(i)` against the observation it just took — always
unambiguous because it acts immediately on what it just saw) and *infers* a ranked `LocatorStack`
for the artifact afterward. Replay never touches the live DOM until it has to; it *resolves* a
saved `LocatorStack` through ranked fallbacks (`src/replay/locator.py`). The only thing they share
is the artifact schema and the RELATIVE-locator grammar — which is exactly the seam that needs to
be shared, and nothing else.

**Perception is structured, not pixel-based.** Each observation is a JS-extracted list of
interactive elements (role, accessible name, row/label context) plus the raw text of every
`<table>` on the page. This is deliberately *not* screenshot+coordinates as the primary channel —
coordinates are always the last-ranked fallback in every locator stack, never the first choice —
because coordinates are the one strategy guaranteed to break on any layout shift. Screenshots are
still taken every step, but as evidence, not as the model's primary input.

**Trade-off accepted:** the discovery tool surface (`click(ref)`, `type(ref, text)`,
`extract_cell(row_containing, cell_index)`) is more structured than a general computer-use
interface — the model never writes a CSS selector or clicks raw coordinates. This trades some
generality (a genuinely novel app might expose interaction patterns this surface doesn't cover)
for much higher reliability on the class of apps this project targets: legacy, table-heavy,
label-less back-office screens. A screenshot-plus-coordinates surface was the alternative; I chose
structure because coordinate-only clicking is the *least* robust of the seven locator strategies in
the schema, and I didn't want the discovery agent's primary channel to be the fallback of last
resort.

## 2. Artifact schema

The schema (`src/artifact/schema.py`) is the focal point of the project, so every field earns its
place against one question: *what does a calling agent need, and what does deterministic replay
need, that the raw LLM transcript doesn't give us?*

- **`schema_version` vs. `capability.version`** — two independent axes. The schema can evolve
  (major-version-gated on load, see `store.py`) without forcing every capability to re-version, and
  a capability can be re-approved without touching the schema. `lookup_savings_balance` makes this
  lineage concrete across three real files: **v1.0.0** discovered (draft, exactly what the model
  produced, including a row-disambiguation locator that happens to embed the literal member ID it
  observed) → **v1.1.0** reviewed (approved; a human adds the declared `member_not_found`
  classifier, nothing else) → **v1.2.0** hardened (approved; parameterized locator + real
  checkpoints + masked output — see below and §3/§6). Each step is a small, auditable diff over the
  last, not a re-record.
- **Every locator is a ranked `LocatorStack`, never a single selector**, each candidate carrying a
  one-line `rationale`. This isn't decorative — the discovery→artifact conversion
  (`src/agent/locator_inference.py`) actually computes uniqueness at record time (is this
  `role+name` unique on the page right now?) and demotes it below a row/label-relative locator when
  it isn't, rather than always trusting accessible-name first. `coordinates` is schema-enforced to
  never be rank 1 (a Pydantic validator rejects it).
- **A small, purpose-built RELATIVE grammar** (`label_cell:"X" -> input`,
  `row_containing:"X" -> link`, `row_containing:"X" -> cell[N]`) instead of a general query
  language. It covers exactly the two hostile patterns this environment has (unlabeled form fields
  next to a text cell; table rows disambiguated by content) and nothing else. A real fix for one
  bug here is illustrative: I initially resolved `row_containing` with `tr:has-text()`, which
  matches *any ancestor* row whose full nested text contains the target — on this app's nested
  layout table that silently matched the outer page-chrome row instead of the data row. Fixed by
  switching to `get_by_text` (innermost-element match) + `ancestor::tr[1]`, used identically by the
  discovery-time surface and the replay-time resolver so both interpret the grammar the same way.
- **`value` is `LiteralValue | ParamRef`, never a raw string when it's a parameter.** The
  discovery→artifact step scans every typed/selected value against the concrete params used *that
  run* and substitutes a `ParamRef` wherever they match — so a member ID typed during discovery
  never ends up hardcoded in the saved capability.
- **`Locator.value` and `Checkpoint.pattern` can reference a declared input via `{param_name}`
  templating**, substituted against the real value at the last possible moment inside
  `resolve_locator_stack` (`src/replay/locator.py:substitute_params`) — never logged in its
  substituted form (see §6). This is the fix for a real gap the discovered artifact exposed: `Step`
  had `ParamRef` from the start, but a *locator* had no equivalent, so the one place discovery
  needed to disambiguate a repeated "View" link by row, it could only bake in the literal ID it
  observed (`row_containing:"10234" -> link` in the preserved v1.0.0 — left exactly as discovered,
  since that's the honest record of the gap). `v1.2.0` and `open_sub_account` both now use
  `row_containing:"{member_id}" -> link` instead, verified against member IDs the artifact never
  saw at discovery/authoring time (`20001`, `10777` — see `evidence/README.md` "Regression proof").
  The schema validates every `{param}` token against declared inputs at construction time, the same
  way it already validated `ParamRef.param_name` (`tests/test_schema.py`).
- **`on_error: list[OutcomeClassifier]` per step, plus `global_error_handlers` on the capability.**
  A classifier is a declarative `MatchCondition` (locator/text/URL pattern) mapped to exactly one of
  `business_outcome | recoverable | hard_failure` — never an LLM judgment call at replay time. This
  is the field the whole error-taxonomy story hangs off; see §3.
- **Outputs declare `produced_by_step_id` and a `redaction` policy**, so the schema itself states
  which step is authoritative for a value and whether it's safe to log.

**What I cut from the schema:** no generic "wait" locator strategy beyond `WAIT_AND_RECHECK` inside
a classifier's `RecoveryAction`. The templating substitution is plain string substitution, not a
real templating engine — a param value containing `{` or `}` would corrupt a locator's DSL syntax;
acceptable because every current param is a plain ID/enum/amount, but a real fix would validate
param values against that constraint or use a less collision-prone delimiter.

## 3. Determinism & error handling

Replay (`src/replay/executor.py`) never calls an LLM. Every branch point is one of:

1. **A declared classifier matches current page state** (checked *before* each step, and again if
   the step's action throws or its checkpoint fails) → business outcome, recoverable retry, or hard
   failure, per what the artifact declares — not what replay guesses.
2. **A locator resolves** via ranked fallback (`resolve_locator_stack`), tried in order, first
   working candidate wins; the rank that resolved is recorded.
3. **A checkpoint is verified** after every step (`ELEMENT_VISIBLE`, `ELEMENT_VALUE_MATCHES`,
   `URL_MATCHES`, `ELEMENT_TEXT_MATCHES`, `EXTRACTED_VALUE_MATCHES`) — the assertion that the click
   actually landed somewhere real, not an assumption that it did.

**A checkpoint proves state, not that an action fired — the glossary's own distinction, and the
first cut of this artifact didn't always honor it.** `element_visible` on the element a step just
typed into or clicked is a weak checkpoint: it's true whether or not the action actually worked,
because the element doesn't disappear on failure. Auditing every checkpoint in both artifacts
against "does this actually prove the step's intent succeeded" found three real instances and fixed
each differently: a `type` step's checkpoint now uses the new `ELEMENT_VALUE_MATCHES` kind to read
the field's own `.value` back and confirm the typed text landed, not just that the field exists; a
search-click step's checkpoint changed from "the Search button is still on screen" to `element_visible`
on the *results heading* — a state that only exists once a search has actually executed; and (see
§2) a `URL_MATCHES` checkpoint that was silently hardcoded to the member ID observed at discovery
time got parameterized like its sibling locator. Tightening surfaced a real, reproducible bug rather
than a hypothetical one: replaying `v1.1.0` with a genuinely different member ID failed with a hard
failure pointing at the exact stale-pattern line (`evidence/README.md` "Regression proof") — proof
this wasn't a paperwork exercise. Every tightened checkpoint was then re-verified to pass
legitimately, not loosened back to green.

**The three-way result contract** (`src/replay/result.py`) is what a calling agent actually
branches on:
- `SUCCESS` — outputs are trustworthy.
- `BUSINESS_OUTCOME` — a legitimate result (`MEMBER_NOT_FOUND`, `DEPOSIT_BELOW_MINIMUM`) with a
  code and message; never conflated with a crash.
- `HARD_FAILURE` — step id, `expected` (the checkpoint/action description), `observed` (what
  actually happened), plus a screenshot and DOM snapshot captured at the moment of failure.

**Recoverable conditions** map to one of four `RecoveryActionType`s. The one worth explaining:
`REFRESH_AND_RESUME` vs. `RETRY_STEP` vs. `DISMISS_AND_CONTINUE`/`WAIT_AND_RECHECK` differ in
whether they *replay the original action*. A session-timeout interstitial mid-submission consumed
the click that was supposed to open the sub-account — dismissing the interstitial alone isn't
enough, the submission has to happen again — so `REFRESH_AND_RESUME` clicks "Re-authenticate" *and
then resubmits the step's action*. A transient banner that doesn't affect whether the underlying
action landed only needs `DISMISS_AND_CONTINUE` + a checkpoint re-check. Getting this wrong either
double-submits a mutating action or gives up on a recoverable one; the demo evidence
(`replay_20260814T174356Z_e9bd0a`) shows the session-timeout path recovering correctly without re-triggering the
risky-action confirmation gate a second time (see §5 for why that's the right call).

**"Slow" is deliberately *not* a classifier.** `MatchCondition` matches observable page state
(URL/text/element), not "an action took too long" — that's not a state, it's an absence of one.
Transient slowness is absorbed by generous per-step timeouts instead. The hard-failure demo
(`replay_20260814T174153Z_a905a9`) shows what happens when that generosity is deliberately withdrawn (a tight
`--timeout-ms` override): no classifier explains it, so it's reported as a hard failure with a
precise Playwright timeout message — exactly the intended behavior, not a bug. **Discovered bug**
worth naming: my first cut of the `EXTRACTED_VALUE_MATCHES` cell-index grammar was silently
off-by-one between the writer (`build_relative_cell_locator`, 0-indexed) and the resolver (assumed
1-indexed) — caught because the checkpoint failed deterministically on a value that was visibly
correct in a manual Playwright check, which is the kind of bug a declarative, asserted checkpoint
is supposed to catch.

## 4. Heterogeneity & multi-tenant

**Surface abstraction.** The seam is already drawn at `resolve_locator_stack(page, stack) ->
ResolvedTarget` — everything above it (executor, classifiers, checkpoints) only knows about
`LocatorStrategy` and page-state predicates, never Playwright specifics. Extending to a legacy web
app with framesets means adding frame-traversal to the CSS/XPath/RELATIVE resolvers, not touching
the executor. A desktop app is a bigger step but the same shape: swap `PlaywrightSurface`
(discovery) and `resolve_locator_stack` (replay) for implementations backed by an accessibility API
(UI Automation on Windows, AT-SPI on Linux) or OS-level automation — `ROLE_NAME` maps directly onto
a native accessibility role+name; `COORDINATES` maps onto window-relative click points; `RELATIVE`
would need a desktop-specific grammar (e.g., "control after the label in this dialog"). The
artifact schema doesn't change; `SurfaceType.DESKTOP` already exists as a declared-but-unimplemented
value for exactly this reason.

**Multi-tenant reuse.** Two problems, one now-shared fix. First, hardcoded values: every literal in
a step is either a true constant (a button's accessible name) or should be parameterized — the
schema forces this distinction for `Step.value` from the start (`ParamRef`) and, after this fix
batch, for `Locator.value`/`Checkpoint.pattern` too (`{param_name}` templating, §2). This is the
same mechanism the brief calls "canonicalization" (`/item/12345` → `/item/:id`): `v1.2.0`'s
`row_containing:"{member_id}" -> link` and its `/members/{member_id}$` checkpoint *are* a
canonicalized route/anchor pattern, not just a schema exercise — a capability recorded against one
tenant's concrete member ID now replays correctly against any other, verified against IDs the
artifact never saw at record time (`evidence/README.md` "Regression proof"). Extending this from
one param to full route canonicalization is a matter of degree, not a new mechanism: the same
`{param}` substitution applied to `TargetSpec.entry_path` and to every `URL_MATCHES` pattern in an
artifact.

Second, per-tenant *branding/config* drift (a different CU's logo, a renamed nav label, a reordered
column) breaks a `role_name` or `label_cell` locator even when the underlying vendor product and
flow — and every param reference — are identical. Parameterization doesn't solve this half; it's a
separate problem. The fix I'd build next, not built here: a **base artifact + tenant override
layer** — same `capability.name`, a `base_version` pointer, and a small per-tenant patch that only
replaces the specific `Locator` candidates that drift (e.g., swap `label_cell:"Member ID or Name:"`
for tenant B's `"Search by Member ID:"`) without re-recording the whole flow. **Drift detection**:
replay already records which *rank* of the locator stack resolved
(`ResolvedTarget.candidate_rank`); a tenant whose runs start consistently resolving at rank 2+
instead of rank 1 is a cheap, already-available signal that its markup has diverged from the
artifact's assumptions and the capability needs re-review for that tenant — no new instrumentation
needed, just aggregation over existing replay logs.

## 5. Escalation & handoff

**Detecting "stuck."** Two independent triggers, both real in this build, not stubbed:
- *Discovery*: the model has an explicit `escalate(reason_code, explanation)` tool alongside
  `finish` — it's told to use it rather than guess or loop when it can't find an element or hits an
  unrecognized state (`src/agent/prompts.py`, `src/agent/tools.py`).
- *Replay*: a step whose `risk_class == risky_irreversible` is checked against the allowlist's
  `risky_action_policy` (`src/safety/allowlist.py: check_risk`) *before* it executes. `"confirm"`
  (the default) means automation never performs a mutating, hard-to-undo action unattended — it
  escalates instead. This is the primary demoed path (`replay-sub-account`'s `Confirm` step opens a
  real account).

**The control-transfer model** (`src/escalation/state_machine.py`) is an explicit, validated state
machine: `AUTOMATION_IN_CONTROL → INTERVENTION_REQUESTED → HUMAN_IN_CONTROL → RESUMING →
AUTOMATION_IN_CONTROL | ABORTED`, with illegal transitions raising rather than silently happening.
Every transition is logged, so "who is in control right now" is always answerable from the evidence
trail, not just in-memory state — see the full transition sequence captured in
`evidence/replay_20260814T174356Z_e9bd0a/log.jsonl`.

**The handoff itself runs on the same live session, genuinely — not simulated.** Two modes, both
operating the same `page`/browser context/cookies the automation was using:
- `interactive`: `page.pause()` — a real Playwright feature that opens the Inspector and blocks
  script execution until a human clicks Resume. Nothing about this is mocked; it's the actual
  mechanism a person would use.
- `scripted` (the default, for reproducible/unattended demo runs): a callback acts through the same
  `page` object instead of a human's mouse. **This is the one deliberately mocked seam**, per the
  brief's explicit allowance — the operator UI is a stand-in, but the control-transfer mechanism
  (pause, state transition, hand `page` to the operator path, resume) is identical in both modes.
  `InterventionRequest` (goal, step, reason, screenshot, DOM snapshot) is built and saved as
  evidence *before* control transfers either way (`src/escalation/operator_cli.py`).

**What the human did is recorded**, not just that a handoff happened: `HumanActionLog.actions`
captures a description of what was approved (`"reviewed the on-screen state and approved step
s8..."`), logged as `human_actions_recorded`.

**A safety decision worth stating explicitly:** when a recoverable classifier (session timeout)
fires *after* a risky step was already human-approved, the automatic retry does **not** re-trigger
the confirmation gate. The human approved the specific action; a session hiccup is an
infrastructure fact, not a change in what's being authorized. Re-escalating every retry would train
operators to rubber-stamp, which is worse than not escalating at all.

## 6. Safety

**Allowlist as a hard gate, not a filter** (`src/safety/allowlist.py`). `check_navigation` and
`check_action` run before every navigate/click/type in both discovery and replay — an
`AllowlistViolation` is a real exception, not a log line the caller can ignore. Discovery treats a
denial as a recoverable tool error (the model gets an "action blocked" result and can try something
else or escalate); replay treats it as an immediate hard failure with a `__entry__`/step-id anchor.
Domains are an explicit list (no wildcards), routes are regex patterns, action types are an
allowlisted enum. Currently one allowlist per target app; the natural extension for multi-tenant is
one allowlist *per tenant+app pair*, referenced by `TargetSpec.allowlist_ref` (already a field —
just not yet resolved from a registry).

**Risk classification, handled conservatively.** Every step is `safe_reversible` or
`risky_irreversible`; the policy default (`"confirm"`) blocks unattended execution of the risky
class rather than either silently allowing it or hard-blocking it outright — I chose "confirm" over
"block" because the assignment's own environment description treats risky actions as things a human
*should* be able to approve, not things that should be structurally impossible.

**Redaction is two-axis: what the caller gets vs. what the evidence trail gets — deliberately
different values, not the same value gated by a flag** (`src/safety/redaction.py`). Every output
declares `none | mask | hash | omit`. `replay_capability()` always **returns** the real value —
that's the entire point of invoking a capability, an agent that gets back `"m***d"` instead of a
balance can't do anything with it. Everything written to `log.jsonl` or a DOM snapshot goes through
the redacted copy instead. Concretely, from one real run: the CLI printed `outputs={'savings_balance':
'$4210.55'}` while that same run's `log.jsonl` recorded `"outputs": {"savings_balance": "$******5"}`
(`evidence/README.md` "Two-axis redaction" has the receipts). `savings_balance` is `mask`-redacted —
regulated financial data, masked wherever it's logged, never withheld from the caller who asked for
it.

Redaction isn't only about structured fields, though — that was the gap. Free text that *embeds* a
param value is a redaction leak the same way a raw field is: a `page.url` like
`.../members/10234/...`, or a Playwright timeout error that quotes the failing element's `href`. I
found and fixed two instances of this while building the system. First: `account_number` (`mask`)
was returned correctly to the caller, but the first cut of the run-end logger dumped
`ReplayResult.outputs` straight into the log, bypassing the declared policy entirely — fixed by
redacting a copy at the log call site, never the returned object. Second, broader: `page.url` was
logged raw in `classifier_matched`, `intervention_requested.current_url`,
`failure_evidence_captured`, and inside captured Playwright error text — none of those are
structured `outputs`, so the fix above didn't cover them. Added `redact_text(text, values,
policies)`: given the run's real param values and their declared policies, it replaces every literal
occurrence of a masked value with its masked form inside arbitrary text (URL, HTML, error string).
Applied at every one of those write sites, plus once more as an idempotent safety net where results
finally get logged — so a redaction added at a new call site later can't be forgotten, and applying
it twice is provably a no-op (`tests/test_redaction.py::test_redact_text_is_idempotent`). DOM
snapshots (`page.content()` dumps on failure/escalation) go through the same function before being
written to disk.

**Known limitation, not fixed:** screenshots (the PNGs, not the DOM snapshots) still show whatever
was on screen unmasked — pixel redaction of arbitrary rendered content is a materially different,
harder problem than text substitution, and out of scope here. Acceptable for this project's
evidence trail; a production system would want access-controlled evidence storage and would not
treat "captured a screenshot" as equivalent to "safe to store unencrypted."

## 7. Cuts

- **One real discovery run, one hand-authored capability.** `open_sub_account` (the mutating,
  risky, session-timeout-exercising flow) is hand-authored in
  `src/replay/build_open_sub_account_artifact.py`, not LLM-discovered — documented in the file
  itself. It's built from the identical schema and replayed by the identical executor as the
  discovered capability; nothing in the replay path is special-cased for it. This let me spend the
  discovery budget on getting one real run genuinely right (including catching and fixing two real
  bugs — the nested-table locator match and the cell-index off-by-one) rather than spreading LLM
  calls thin across two flows.
- **No true multi-tenant plumbing** — designed for in §4, not built, per the brief's explicit
  instruction not to build scaling infrastructure prematurely.
- **Desktop surface**: `SurfaceType.DESKTOP` exists in the schema; no implementation. See §4 for the
  concrete extension shape.
- **Native JS `confirm()` dialogs**: the mock app supports injecting one (`?inject=confirm_dialog`);
  the surface registers a dialog handler that defaults to `dismiss` (a safe, conservative default)
  but replay doesn't currently route an unhandled dialog through the escalation path the way a
  risky step does. The risky-step confirmation gate already covers the realistic version of this
  problem (a mutating action needing human sign-off) more generally than dialog-specific handling
  would, so I judged the marginal value low for the remaining time.
- **Confidence/approval scoring, code generation, cross-tenant override demo** (stretch goals): not
  attempted — depth on the required core (schema, determinism, escalation, safety) over breadth.
- **Not fixed: pixel-level redaction in screenshots.** §6's known limitation — text evidence (logs,
  DOM snapshots, URLs, error strings) is now consistently redacted; the PNGs are not. A production
  system would need OCR-and-blur or region-based masking, which is a different scale of work than
  the text-substitution approach that covers everything else.
- **Not fixed: the discovery-side escalation handoff isn't demoed.** The model already has an
  `escalate()` tool and calls it correctly when stuck (§5), but that path isn't wired to the same
  `InterventionRequest`/`SessionControl` machinery the replay-side risky-step gate uses — so there's
  no discovery-time equivalent of the `evidence/replay_.../` escalation demos. The plumbing is
  identical in shape to what replay already does; it's a wiring gap, not a design gap.
- **What I'd build next**: the tenant-override layer sketched in §4, using the already-recorded
  `candidate_rank` as a drift signal; extending `{param}` templating from single values to full
  route canonicalization (`TargetSpec.entry_path`, every `URL_MATCHES` pattern) as the next step
  toward the multi-tenant story in §4; wiring discovery's `escalate()` tool call to the replay-side
  escalation machinery per the bullet above.
