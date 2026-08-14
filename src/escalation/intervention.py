"""The intervention request: everything a human operator needs to act, carried
across the handoff. Built the moment automation decides it cannot safely
proceed, before control actually transfers.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Optional

from pydantic import BaseModel


class InterventionReason(str, Enum):
    STUCK_NO_LOCATOR_MATCH = "stuck_no_locator_match"
    REPEATED_FAILURE = "repeated_failure"
    RISKY_ACTION_CONFIRMATION = "risky_action_confirmation"
    UNCLASSIFIED_ERROR = "unclassified_error"
    MAX_STEPS_EXCEEDED = "max_steps_exceeded"


class InterventionRequest(BaseModel):
    request_id: str
    run_id: str
    capability_name: str
    capability_version: str
    goal_or_summary: str
    step_id: Optional[str] = None
    reason: InterventionReason
    explanation: str
    current_url: Optional[str] = None
    screenshot_path: Optional[str] = None
    dom_snapshot_path: Optional[str] = None
    created_at: datetime


class HumanActionLog(BaseModel):
    request_id: str
    actions: list[str] = []
    resumed_at: Optional[datetime] = None
    resulting_state: Optional[str] = None
