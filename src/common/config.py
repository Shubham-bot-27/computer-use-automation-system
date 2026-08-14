"""Environment/config loading. Single source of truth for anything read from .env."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parents[2]
EVIDENCE_DIR = REPO_ROOT / "evidence"
ARTIFACTS_DIR = EVIDENCE_DIR / "artifacts"

load_dotenv(REPO_ROOT / ".env")


@dataclass(frozen=True)
class Config:
    anthropic_api_key: str | None
    anthropic_model: str
    mockapp_host: str
    mockapp_port: int
    playwright_headed: bool

    @property
    def mockapp_base_url(self) -> str:
        return f"http://{self.mockapp_host}:{self.mockapp_port}"


def load_config() -> Config:
    return Config(
        anthropic_api_key=os.environ.get("ANTHROPIC_API_KEY"),
        anthropic_model=os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5"),
        mockapp_host=os.environ.get("MOCKAPP_HOST", "127.0.0.1"),
        mockapp_port=int(os.environ.get("MOCKAPP_PORT", "5055")),
        playwright_headed=os.environ.get("PLAYWRIGHT_HEADED", "0") == "1",
    )
