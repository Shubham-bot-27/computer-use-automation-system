"""Structured, redaction-aware run logging.

Every discovery run and every replay run writes to its own /evidence/<run_dir>/log.jsonl
using the same event shape, so both are equally debuggable and diffable. Callers are
responsible for redacting sensitive fields before calling `event()` (see safety/redaction.py) —
this module never inspects field contents, it just guarantees a consistent envelope and
guarantees the file is append-only JSONL (safe to tail while a run is in progress).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from src.common.config import EVIDENCE_DIR


def new_run_id(prefix: str) -> str:
    return f"{prefix}_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}_{uuid4().hex[:6]}"


class RunLogger:
    """Writes one JSONL event per line to evidence/<run_dir>/log.jsonl, plus manages
    the screenshots/ and dom_snapshots/ subfolders for richer failure evidence."""

    def __init__(self, run_id: str, run_type: str, base_dir: Path | None = None):
        self.run_id = run_id
        self.run_type = run_type
        self.run_dir = (base_dir or EVIDENCE_DIR) / run_id
        self.screenshots_dir = self.run_dir / "screenshots"
        self.dom_snapshots_dir = self.run_dir / "dom_snapshots"
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.screenshots_dir.mkdir(exist_ok=True)
        self.dom_snapshots_dir.mkdir(exist_ok=True)
        self._log_path = self.run_dir / "log.jsonl"

    def event(self, event_type: str, **fields: Any) -> None:
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "run_id": self.run_id,
            "run_type": self.run_type,
            "event_type": event_type,
            **fields,
        }
        with self._log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, default=str) + "\n")

    def screenshot_path(self, name: str) -> Path:
        return self.screenshots_dir / f"{name}.png"

    def dom_snapshot_path(self, name: str) -> Path:
        return self.dom_snapshots_dir / f"{name}.txt"

    def save_dom_snapshot(self, name: str, content: str) -> Path:
        path = self.dom_snapshot_path(name)
        path.write_text(content, encoding="utf-8")
        return path
