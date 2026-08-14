"""Entry point CLI: discover a capability, then replay it deterministically.

    python -m src.mockapp.app                      # in one terminal
    python cli.py discover --member-id 10234        # in another
    python cli.py annotate                          # v1.0.0 -> v1.1.0: attach declared error classifiers
    python cli.py harden                            # v1.1.0 -> v1.2.0: parameterized locator + real checkpoints
    python cli.py replay --member-id 10234           # success
    python cli.py replay --member-id 99999           # business outcome (not_found)
    python cli.py replay --member-id 10234 --inject slow --timeout-ms 1500   # hard failure

Version lineage for lookup_savings_balance (see REPORT.md §2/§7):
    v1.0.0  discovered (draft)       - the authentic, unedited LLM-produced artifact
    v1.1.0  reviewed (approved)      - + declared not_found classifier
    v1.2.0  hardened (approved)      - + parameterized locator, state-proving checkpoints, masked output
`replay` runs against v1.2.0 by default.
"""

from __future__ import annotations

import click

from src.artifact.schema import OutputSpec, ParamSpec, ParamType, RedactionPolicy
from src.common.config import ARTIFACTS_DIR, load_config
from src.safety.allowlist import default_mockapp_allowlist


@click.group()
def cli():
    pass


@cli.command()
@click.option("--member-id", default="10234", show_default=True, help="Member ID to search for and read the savings balance of.")
@click.option("--max-steps", default=15, show_default=True)
@click.option("--headed", is_flag=True, help="Show the browser window while discovery runs.")
def discover(member_id: str, max_steps: int, headed: bool):
    """Run a real LLM-driven discovery session that produces the
    lookup_savings_balance capability artifact."""
    from src.agent.discovery import run_discovery

    cfg = load_config()
    allowlist = default_mockapp_allowlist(cfg.mockapp_base_url)

    result = run_discovery(
        goal=f"Search for member {member_id} and read their current savings account balance.",
        capability_name="lookup_savings_balance",
        capability_version="1.0.0",
        display_name="Lookup Savings Balance",
        capability_description=(
            "Search for a credit union member by ID and return their current savings account "
            "balance. Read-only. Returns a business outcome (not a failure) if the member does "
            "not exist."
        ),
        inputs=[
            ParamSpec(
                name="member_id", type=ParamType.STRING, description="Member ID to search for.",
                redaction=RedactionPolicy.MASK, example=member_id,
            )
        ],
        outputs=[
            OutputSpec(
                name="savings_balance", type=ParamType.DECIMAL, produced_by_step_id="",
                description="Current savings account balance in USD.", redaction=RedactionPolicy.NONE,
            )
        ],
        param_values={"member_id": member_id},
        target_base_url=cfg.mockapp_base_url,
        entry_path="/members/search",
        allowlist=allowlist,
        max_steps=max_steps,
        headed=headed,
    )

    click.echo(f"status: {result.status}")
    click.echo(f"message: {result.message}")
    click.echo(f"run_id: {result.run_id}")
    if result.artifact_path:
        click.echo(f"artifact saved: {result.artifact_path}")


@cli.command()
def annotate():
    """Review pass: attach declared runtime-error classifiers to the discovered
    lookup_savings_balance artifact and bump it to v1.1.0 (approved)."""
    from src.replay.augment import annotate_lookup_savings_balance

    src = ARTIFACTS_DIR / "lookup_savings_balance.v1.0.0.json"
    out = annotate_lookup_savings_balance(src)
    click.echo(f"annotated artifact saved: {out}")


@cli.command()
def harden():
    """Hardening pass: parameterize step s3's locator/checkpoint with {member_id}
    (replacing the discovered artifact's hardcoded anchor), upgrade s1/s2's
    checkpoints to prove state rather than re-asserting the acted-on element, and
    mask-redact savings_balance. Bumps v1.1.0 -> v1.2.0 (approved)."""
    from src.replay.harden import harden_lookup_savings_balance

    src = ARTIFACTS_DIR / "lookup_savings_balance.v1.1.0.json"
    out = harden_lookup_savings_balance(src)
    click.echo(f"hardened artifact saved: {out}")


@cli.command()
@click.option("--member-id", default="10234", show_default=True)
@click.option("--capability-version", default="1.2.0", show_default=True)
@click.option("--inject", default=None, help="Fault to inject on the mock app: not_found | validation_error | session_timeout | confirm_dialog | slow")
@click.option("--timeout-ms", default=None, type=int, help="Override every step's timeout (ms) - use a tight value with --inject slow to force a hard failure.")
@click.option("--headed", is_flag=True)
def replay(member_id: str, capability_version: str, inject: str | None, timeout_ms: int | None, headed: bool):
    """Deterministically replay the lookup_savings_balance capability - no LLM
    in the loop. Prints a structured success / business_outcome / hard_failure
    result."""
    from src.artifact.store import load_artifact
    from src.replay.executor import replay_capability

    cfg = load_config()
    allowlist = default_mockapp_allowlist(cfg.mockapp_base_url)
    artifact_path = ARTIFACTS_DIR / f"lookup_savings_balance.v{capability_version}.json"
    artifact = load_artifact(artifact_path)

    entry_path = artifact.target.entry_path
    if inject:
        sep = "&" if "?" in entry_path else "?"
        entry_path = f"{entry_path}{sep}inject={inject}"
        artifact = artifact.model_copy(update={"target": artifact.target.model_copy(update={"entry_path": entry_path})})

    result = replay_capability(
        artifact, params={"member_id": member_id}, allowlist=allowlist,
        headed=headed, timeout_override_ms=timeout_ms,
    )
    click.echo(result.summary())
    click.echo(f"run_id={result.run_id} duration_ms={result.duration_ms} evidence={result.evidence_dir}")


@cli.command()
@click.option("--member-id", default="10234", show_default=True)
@click.option("--account-type", default="Youth Savings", show_default=True)
@click.option("--initial-deposit", default="100.00", show_default=True)
@click.option("--inject", default=None, help="Fault to inject on the mock app, e.g. session_timeout")
@click.option("--operator-mode", default="scripted", type=click.Choice(["scripted", "interactive"]), show_default=True,
              help="scripted = reproducible stand-in operator; interactive = real Playwright Inspector handoff (needs --headed).")
@click.option("--headed", is_flag=True)
def replay_sub_account(member_id: str, account_type: str, initial_deposit: str, inject: str | None,
                        operator_mode: str, headed: bool):
    """Deterministically replay open_sub_account. The final Confirm step is
    risk_class=risky_irreversible, so the executor escalates to a human
    operator before executing it - a real pause/handoff/resume on the same
    live session, not a simulated one."""
    from src.artifact.store import load_artifact
    from src.replay.executor import replay_capability

    cfg = load_config()
    allowlist = default_mockapp_allowlist(cfg.mockapp_base_url)
    artifact = load_artifact(ARTIFACTS_DIR / "open_sub_account.v1.0.0.json")

    entry_path = artifact.target.entry_path
    if inject:
        entry_path = f"{entry_path}?inject={inject}"
        artifact = artifact.model_copy(update={"target": artifact.target.model_copy(update={"entry_path": entry_path})})

    result = replay_capability(
        artifact,
        params={"member_id": member_id, "account_type": account_type, "initial_deposit": initial_deposit},
        allowlist=allowlist, headed=headed, allow_escalation=True, operator_mode=operator_mode,
    )
    click.echo(result.summary())
    click.echo(f"run_id={result.run_id} duration_ms={result.duration_ms} evidence={result.evidence_dir}")


if __name__ == "__main__":
    cli()
