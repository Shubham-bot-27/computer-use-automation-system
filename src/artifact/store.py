"""Save/load CapabilityArtifact JSON to/from disk under evidence/artifacts/.

Filenames encode name + capability version so multiple versions of the same
capability can coexist and be diffed (`lookup_savings_balance.v1.0.0.json`).
Loading re-validates against the current Pydantic schema, so a corrupt or
hand-edited artifact fails fast and loud rather than misbehaving at replay time.
"""

from __future__ import annotations

from pathlib import Path

from src.artifact.schema import SCHEMA_VERSION, CapabilityArtifact
from src.common.config import ARTIFACTS_DIR


class SchemaVersionMismatch(Exception):
    pass


def artifact_filename(name: str, version: str) -> str:
    return f"{name}.v{version}.json"


def save_artifact(artifact: CapabilityArtifact, base_dir: Path | None = None) -> Path:
    target_dir = base_dir or ARTIFACTS_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    path = target_dir / artifact_filename(artifact.capability.name, artifact.capability.version)
    path.write_text(artifact.model_dump_json(indent=2), encoding="utf-8")
    return path


def load_artifact(path: Path) -> CapabilityArtifact:
    raw = path.read_text(encoding="utf-8")
    artifact = CapabilityArtifact.model_validate_json(raw)
    if artifact.schema_version.split(".")[0] != SCHEMA_VERSION.split(".")[0]:
        raise SchemaVersionMismatch(
            f"artifact schema_version {artifact.schema_version} is incompatible with "
            f"runtime schema_version {SCHEMA_VERSION} (major version differs)"
        )
    return artifact


def find_latest(name: str, base_dir: Path | None = None) -> Path | None:
    target_dir = base_dir or ARTIFACTS_DIR
    matches = sorted(target_dir.glob(f"{name}.v*.json"))
    return matches[-1] if matches else None
