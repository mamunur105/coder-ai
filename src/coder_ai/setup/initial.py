"""Entry point for `coder setup`: prepare folders, then run the guided wizard."""

from collections.abc import Callable, Mapping
from pathlib import Path

from coder_ai.config.settings import config_path, log_dir, write_default_config
from coder_ai.core.ollama_client import OllamaClient
from coder_ai.hardware import detect_hardware
from coder_ai.hardware.models import HardwareProfile
from coder_ai.setup.wizard import EXIT_INCOMPLETE, SetupIO, run_wizard


def run_setup(
    path: Path | None = None,
    logs: Path | None = None,
    environ: Mapping[str, str] | None = None,
    io: SetupIO | None = None,
    client: OllamaClient | None = None,
    detect: Callable[[], HardwareProfile] = detect_hardware,
) -> int:
    """Create CODER AI's folders, then guide the user through model setup."""
    path = config_path() if path is None else path
    logs = log_dir() if logs is None else logs
    io = SetupIO() if io is None else io

    io.say("CODER AI setup")
    try:
        if write_default_config(path):
            io.say(f"  Created config file: {path}")
        else:
            io.say(f"  Kept existing config file (not modified): {path}")
        logs.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        io.say(f"  Setup failed: {error}")
        return EXIT_INCOMPLETE

    return run_wizard(io, path, environ, client, detect)
