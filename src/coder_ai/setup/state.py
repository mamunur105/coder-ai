"""Record the last successful setup; diagnostic state, not configuration."""

import json
from dataclasses import asdict, dataclass
from pathlib import Path

from coder_ai.config.editor import atomic_write_text
from coder_ai.config.settings import config_dir

STATE_FILENAME = "setup-state.json"
STATE_VERSION = 1


@dataclass(frozen=True)
class SetupState:
    """Facts about the last verified setup; no secrets or identifiers."""

    model: str
    verified_at: str
    classification: str
    inference_latency_seconds: float | None
    tool_check: str
    ollama_version: str | None
    setup_completed: bool = True
    verified: bool = True
    schema_version: int = STATE_VERSION


def state_path() -> Path:
    """Return the setup state file next to the config file."""
    return config_dir() / STATE_FILENAME


def read_state(path: Path | None = None) -> SetupState | None:
    """Return the saved state, or None if missing, unreadable or invalid."""
    path = state_path() if path is None else path
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return SetupState(**{key: data[key] for key in SetupState.__dataclass_fields__
                             if key in data})
    except (OSError, ValueError, TypeError, KeyError):
        return None


def write_state(state: SetupState, path: Path | None = None) -> None:
    """Save the state atomically."""
    path = state_path() if path is None else path
    atomic_write_text(path, json.dumps(asdict(state), indent=2) + "\n")
