"""The replay result contract: the three-way outcome an AI agent invoking a
capability actually needs to branch on. Kept separate from the artifact schema
because it describes a *run*, not the capability's static definition.
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel


class ReplayStatus(str, Enum):
    SUCCESS = "success"                # goal achieved; outputs are trustworthy
    BUSINESS_OUTCOME = "business_outcome"  # a legitimate result the caller needs, not an error
    HARD_FAILURE = "hard_failure"      # stop; surfaced with enough detail to debug


class ReplayResult(BaseModel):
    status: ReplayStatus
    run_id: str
    capability_name: str
    capability_version: str
    duration_ms: int
    step_count: int
    evidence_dir: str

    # SUCCESS
    outputs: dict[str, Any] = {}

    # BUSINESS_OUTCOME
    outcome_code: Optional[str] = None
    message: Optional[str] = None

    # HARD_FAILURE
    failed_step_id: Optional[str] = None
    expected: Optional[str] = None
    observed: Optional[str] = None

    def summary(self) -> str:
        if self.status == ReplayStatus.SUCCESS:
            return f"SUCCESS outputs={self.outputs}"
        if self.status == ReplayStatus.BUSINESS_OUTCOME:
            return f"BUSINESS_OUTCOME {self.outcome_code}: {self.message}"
        return f"HARD_FAILURE at {self.failed_step_id}: expected={self.expected!r} observed={self.observed!r}"
