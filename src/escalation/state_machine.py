"""Control-transfer state machine: who is driving the live session right now,
and what transitions are legal. This is the seam the assignment asks for -
automation must be able to pause, cede control, and resume on the SAME
session, and there must always be an unambiguous answer to "who is in
control right now."
"""

from __future__ import annotations

from enum import Enum

from src.common.logging import RunLogger


class ControlState(str, Enum):
    AUTOMATION_IN_CONTROL = "automation_in_control"
    INTERVENTION_REQUESTED = "intervention_requested"
    HUMAN_IN_CONTROL = "human_in_control"
    RESUMING = "resuming"
    COMPLETED = "completed"
    ABORTED = "aborted"


_ALLOWED_TRANSITIONS: dict[ControlState, set[ControlState]] = {
    ControlState.AUTOMATION_IN_CONTROL: {ControlState.INTERVENTION_REQUESTED, ControlState.COMPLETED, ControlState.ABORTED},
    ControlState.INTERVENTION_REQUESTED: {ControlState.HUMAN_IN_CONTROL, ControlState.ABORTED},
    ControlState.HUMAN_IN_CONTROL: {ControlState.RESUMING, ControlState.ABORTED},
    ControlState.RESUMING: {ControlState.AUTOMATION_IN_CONTROL, ControlState.ABORTED},
    ControlState.COMPLETED: set(),
    ControlState.ABORTED: set(),
}


class InvalidTransition(Exception):
    pass


class SessionControl:
    """One instance per live session (one browser page). Every actor - the
    replay executor, the escalation handler, the operator surface - reads and
    mutates this object rather than tracking control status independently, so
    there is a single source of truth for who is driving."""

    def __init__(self, logger: RunLogger, run_id: str):
        self.logger = logger
        self.run_id = run_id
        self.state = ControlState.AUTOMATION_IN_CONTROL
        self.history: list[tuple[ControlState, str | None]] = [(self.state, None)]

    def transition(self, new_state: ControlState, reason: str | None = None) -> None:
        if new_state not in _ALLOWED_TRANSITIONS[self.state]:
            raise InvalidTransition(f"{self.state.value} -> {new_state.value} is not a legal transition")
        self.logger.event(
            "control_state_change", run_id=self.run_id,
            from_state=self.state.value, to_state=new_state.value, reason=reason,
        )
        self.state = new_state
        self.history.append((new_state, reason))
