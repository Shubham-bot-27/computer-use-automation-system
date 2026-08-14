"""Goal-driven discovery loop: LLM observe -> decide -> act against the live
mock app, until the goal is met (finish), the model gives up (escalate), or
max_steps is hit. A successful run is converted into a CapabilityArtifact -
decoupled from this raw transcript, which is only referenced by pointer
(provenance.transcript_ref) for evidence/debugging.

Runtime error/outcome classifiers (session_timeout, not_found, etc.) are NOT
attached here - discovery records the happy path a human demonstrated/reviewed
this run against. Declaring the runtime error taxonomy is a deliberate,
separate review step (see src/replay/augment.py), the same way a human SME
would annotate a recording before approving it for unattended replay.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

import anthropic
from playwright.sync_api import sync_playwright

from src.agent.locator_inference import build_relative_cell_locator, infer_locator_stack_for_ref
from src.agent.prompts import SYSTEM_PROMPT, format_observation
from src.agent.surface_playwright import Observation, PlaywrightSurface
from src.agent.tools import TOOLS
from src.artifact.schema import (
    ActionType,
    CapabilityArtifact,
    CapabilityMeta,
    Checkpoint,
    CheckpointKind,
    LiteralValue,
    LocatorStack,
    OutputSpec,
    ParamRef,
    ParamSpec,
    ParamType,
    ProvenanceMeta,
    RiskClass,
    Step,
    SurfaceType,
    TargetSpec,
)
from src.artifact.store import save_artifact
from src.common.config import REPO_ROOT, load_config
from src.common.logging import RunLogger, new_run_id
from src.safety.allowlist import AllowlistConfig, AllowlistViolation, check_action, check_navigation
from src.safety.redaction import redact_params

_EXTRACTED_VALUE_PATTERNS = {
    ParamType.DECIMAL: r"^\$?\d[\d,]*\.\d{2}$",  # cell text is rendered as currency, e.g. "$4210.55"
    ParamType.INTEGER: r"^\d+$",
}


class DiscoveryResult:
    def __init__(self, status: Literal["success", "escalated", "stopped"], run_id: str,
                 artifact: CapabilityArtifact | None, artifact_path: Path | None, message: str):
        self.status = status
        self.run_id = run_id
        self.artifact = artifact
        self.artifact_path = artifact_path
        self.message = message


class _DiscoveryRun:
    def __init__(self, surface: PlaywrightSurface, logger: RunLogger, allowlist: AllowlistConfig,
                 outputs: list[OutputSpec], param_values: dict[str, str]):
        self.surface = surface
        self.logger = logger
        self.allowlist = allowlist
        self.outputs_by_name = {o.name: o for o in outputs}
        self.param_values = param_values
        self.param_by_value = {v: k for k, v in param_values.items()}
        self.recorded_steps: list[Step] = []
        self.extracted: dict[str, str] = {}
        self.output_step_id: dict[str, str] = {}

    def _value_source(self, text: str):
        if text in self.param_by_value:
            return ParamRef(param_name=self.param_by_value[text])
        return LiteralValue(value=text)

    def _log_step(self, action: ActionType, ref: int | None, extra: dict[str, Any]) -> None:
        # Only fields that can carry a member-identifying value are masked; structural
        # fields (role, output names, row/cell locators) are not sensitive and stay
        # readable so evidence logs remain debuggable.
        from src.artifact.schema import RedactionPolicy

        sensitive = {"text", "value", "url"}
        policies = {k: (RedactionPolicy.MASK if k in sensitive else RedactionPolicy.NONE) for k in extra}
        redacted_extra = redact_params(extra, policies)
        self.logger.event("action", action=action.value, ref=ref, **redacted_extra)

    def execute(self, tb) -> tuple[str, str | None]:
        """Returns (result_text_for_model, control) where control is
        'finish' | 'escalate' | None."""
        name, inp = tb.name, tb.input
        try:
            check_action(self.allowlist, ActionType(_ACTION_TYPE_FOR_TOOL[name]))
        except AllowlistViolation as e:
            return f"BLOCKED by safety allowlist: {e.reason}", None

        if name == "navigate":
            url = inp["url"]
            full_url = url if url.startswith("http") else self.surface.page.url.rsplit("/", 1)[0] + url
            try:
                check_navigation(self.allowlist, full_url)
            except AllowlistViolation as e:
                return f"BLOCKED by safety allowlist: {e.reason}", None
            self.surface.navigate(full_url)
            self._log_step(ActionType.NAVIGATE, None, {"url": full_url})
            step = Step(
                step_id=f"s{len(self.recorded_steps) + 1}", description=f"navigate to {full_url}",
                action=ActionType.NAVIGATE, value=LiteralValue(value=full_url),
                checkpoint=_checkpoint_url_matches(self.surface.page.url, "landed on expected page"),
                risk_class=RiskClass.SAFE_REVERSIBLE,
            )
            self.recorded_steps.append(step)
            return f"navigated to {self.surface.page.url}", None

        if name in ("click", "type", "select_option"):
            ref = inp["ref"]
            obs_elements = self._last_elements
            if ref < 0 or ref >= len(obs_elements):
                return f"ERROR: ref {ref} is out of range for the current observation.", None
            meta = obs_elements[ref]
            target_stack = infer_locator_stack_for_ref(meta, obs_elements)
            before_url = self.surface.page.url

            if name == "click":
                self.surface.click(ref)
                self._log_step(ActionType.CLICK, ref, {"role": meta["role"], "name": meta.get("name")})
                after_url = self.surface.page.url
                checkpoint = (
                    _checkpoint_url_matches(after_url, "navigation resulted from click")
                    if urlparse(after_url).path != urlparse(before_url).path
                    else _checkpoint_element_visible(target_stack, "clicked element still present")
                )
                step = Step(
                    step_id=f"s{len(self.recorded_steps) + 1}", description=f"click {meta['role']} {meta.get('name') or ''}".strip(),
                    action=ActionType.CLICK, target=target_stack, checkpoint=checkpoint,
                    risk_class=RiskClass.SAFE_REVERSIBLE,
                )
                self.recorded_steps.append(step)
                return f"clicked; now at {after_url}", None

            if name == "type":
                text = inp["text"]
                self.surface.type_text(ref, text)
                self._log_step(ActionType.TYPE, ref, {"role": meta["role"]})
                step = Step(
                    step_id=f"s{len(self.recorded_steps) + 1}", description=f"type into {meta['role']} {meta.get('label_cell_text') or meta.get('name') or ''}".strip(),
                    action=ActionType.TYPE, target=target_stack, value=self._value_source(text),
                    checkpoint=_checkpoint_element_visible(target_stack, "input field present after typing"),
                    risk_class=RiskClass.SAFE_REVERSIBLE,
                )
                self.recorded_steps.append(step)
                return "typed.", None

            value = inp["value"]
            self.surface.select_option(ref, value)
            self._log_step(ActionType.SELECT_OPTION, ref, {"value": value})
            step = Step(
                step_id=f"s{len(self.recorded_steps) + 1}", description=f"select {value!r} in {meta.get('name') or meta['role']}",
                action=ActionType.SELECT_OPTION, target=target_stack, value=self._value_source(value),
                checkpoint=_checkpoint_element_visible(target_stack, "select present after choosing option"),
                risk_class=RiskClass.SAFE_REVERSIBLE,
            )
            self.recorded_steps.append(step)
            return f"selected {value!r}.", None

        if name == "extract_cell":
            row_containing, cell_index, output_name = inp["row_containing"], inp["cell_index"], inp["output_name"]
            if output_name not in self.outputs_by_name:
                return f"ERROR: {output_name!r} is not a declared output for this capability.", None
            value = self.surface.extract_cell(row_containing, cell_index)
            self.extracted[output_name] = value
            self._log_step(ActionType.EXTRACT_TEXT, None, {"row_containing": row_containing, "cell_index": cell_index, "output_name": output_name})
            target_stack = build_relative_cell_locator(row_containing, cell_index)
            output_spec = self.outputs_by_name[output_name]
            step = Step(
                step_id=f"s{len(self.recorded_steps) + 1}", description=f"extract {output_name} from row containing {row_containing!r}",
                action=ActionType.EXTRACT_TEXT, target=target_stack,
                checkpoint=_checkpoint_extracted(output_spec, f"{output_name} extracted and well-formed"),
                risk_class=RiskClass.SAFE_REVERSIBLE,
            )
            self.recorded_steps.append(step)
            self.output_step_id[output_name] = step.step_id
            return f"extracted {output_name} = {value!r}", None

        if name == "finish":
            missing = set(self.outputs_by_name) - set(self.extracted)
            if missing:
                return f"ERROR: cannot finish, missing declared outputs: {sorted(missing)}", None
            return inp.get("summary", "done"), "finish"

        if name == "escalate":
            self.logger.event("escalation_requested", reason_code=inp.get("reason_code"), explanation=inp.get("explanation"))
            return f"{inp.get('reason_code')}: {inp.get('explanation')}", "escalate"

        return f"ERROR: unknown tool {name}", None

    def observe_and_record(self, screenshot_name: str) -> Observation:
        obs = self.surface.observe(screenshot_name=screenshot_name)
        self._last_elements = obs.elements
        return obs


_ACTION_TYPE_FOR_TOOL = {
    "navigate": "navigate", "click": "click", "type": "type",
    "select_option": "select_option", "extract_cell": "extract_text",
    "finish": "assert_state", "escalate": "assert_state",
}


def _checkpoint_url_matches(url: str, description: str) -> Checkpoint:
    return Checkpoint(kind=CheckpointKind.URL_MATCHES, pattern=re.escape(urlparse(url).path), description=description)


def _checkpoint_element_visible(stack: LocatorStack, description: str) -> Checkpoint:
    return Checkpoint(kind=CheckpointKind.ELEMENT_VISIBLE, locator=stack, description=description)


def _checkpoint_extracted(output: OutputSpec, description: str) -> Checkpoint:
    pattern = _EXTRACTED_VALUE_PATTERNS.get(output.type, r".+")
    return Checkpoint(kind=CheckpointKind.EXTRACTED_VALUE_MATCHES, pattern=pattern, description=description)


def run_discovery(
    *,
    goal: str,
    capability_name: str,
    capability_version: str,
    display_name: str,
    capability_description: str,
    inputs: list[ParamSpec],
    outputs: list[OutputSpec],
    param_values: dict[str, str],
    target_base_url: str,
    entry_path: str,
    allowlist: AllowlistConfig,
    max_steps: int = 15,
    headed: bool = False,
) -> DiscoveryResult:
    cfg = load_config()
    if not cfg.anthropic_api_key:
        raise RuntimeError("ANTHROPIC_API_KEY is not set - required for discovery (real LLM run).")

    run_id = new_run_id("discovery")
    logger = RunLogger(run_id=run_id, run_type="discovery")
    logger.event("run_start", goal=goal, capability_name=capability_name, target=target_base_url + entry_path)

    client = anthropic.Anthropic(api_key=cfg.anthropic_api_key)
    system = (
        SYSTEM_PROMPT
        + f"\n\nGoal: {goal}\n\nDeclared outputs you must extract before calling finish: "
        + ", ".join(f"{o.name} ({o.type.value}): {o.description}" for o in outputs)
    )

    status: Literal["success", "escalated", "stopped"] = "stopped"
    message = "max_steps exceeded without finishing"

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=not headed)
        page = browser.new_page()
        surface = PlaywrightSurface(page, logger, dialog_policy="dismiss")
        run = _DiscoveryRun(surface, logger, allowlist, outputs, param_values)

        entry_url = target_base_url + entry_path
        check_navigation(allowlist, entry_url)
        surface.navigate(entry_url)

        messages: list[dict[str, Any]] = []

        for step_i in range(max_steps):
            obs = run.observe_and_record(screenshot_name=f"step_{step_i:02d}")
            messages.append({"role": "user", "content": format_observation(obs)})

            response = client.messages.create(
                model=cfg.anthropic_model, max_tokens=2048, system=system, tools=TOOLS, messages=messages,
            )
            logger.event("model_turn", step=step_i, stop_reason=response.stop_reason)

            if response.stop_reason == "refusal":
                status, message = "escalated", "model safety classifier declined to continue"
                break

            messages.append({"role": "assistant", "content": response.content})
            tool_use_blocks = [b for b in response.content if b.type == "tool_use"]
            if not tool_use_blocks:
                status, message = "stopped", "model stopped without calling a tool"
                break

            tool_results = []
            control: str | None = None
            for tb in tool_use_blocks:
                result_text, ctrl = run.execute(tb)
                tool_results.append({"type": "tool_result", "tool_use_id": tb.id, "content": result_text})
                if ctrl:
                    control = ctrl
            messages.append({"role": "user", "content": tool_results})

            if control == "finish":
                status, message = "success", "goal completed"
                break
            if control == "escalate":
                status, message = "escalated", "model requested human intervention"
                break

        browser.close()

    logger.event("run_end", status=status, message=message, step_count=len(run.recorded_steps))

    artifact = None
    artifact_path = None
    if status == "success" and run.recorded_steps:
        top_checkpoint = run.recorded_steps[-1].checkpoint
        bound_outputs = [
            o.model_copy(update={"produced_by_step_id": run.output_step_id[o.name]})
            for o in outputs
        ]
        artifact = CapabilityArtifact(
            capability=CapabilityMeta(
                name=capability_name, version=capability_version, display_name=display_name,
                description=capability_description,
            ),
            target=TargetSpec(
                surface_type=SurfaceType.LEGACY_WEB, base_url=target_base_url, entry_path=entry_path,
                allowlist_ref=allowlist.allowlist_id,
            ),
            inputs=inputs,
            outputs=bound_outputs,
            checkpoint=top_checkpoint,
            steps=run.recorded_steps,
            provenance=ProvenanceMeta(
                discovery_run_id=run_id, discovered_at=datetime.now(timezone.utc),
                discovered_by_model=cfg.anthropic_model,
                # Repo-relative, not an absolute filesystem path - so the artifact
                # stays portable across machines/checkouts (see REPORT.md).
                transcript_ref=(logger.run_dir / "log.jsonl").relative_to(REPO_ROOT).as_posix(),
                review_status="draft",
            ),
        )
        artifact_path = save_artifact(artifact)
        logger.event("artifact_saved", path=str(artifact_path))

    return DiscoveryResult(status=status, run_id=run_id, artifact=artifact, artifact_path=artifact_path, message=message)
