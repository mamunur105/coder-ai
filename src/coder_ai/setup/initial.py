"""Create CODER AI's user directories and default configuration."""

from collections.abc import Mapping
from pathlib import Path

from coder_ai.config.settings import config_path, log_dir, write_default_config
from coder_ai.setup.doctor import run_doctor


def run_setup(
    path: Path | None = None,
    logs: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> int:
    """Create config and log directories, then report environment checks."""
    path = config_path() if path is None else path
    logs = log_dir() if logs is None else logs

    try:
        if write_default_config(path):
            print(f"Created config file: {path}")
        else:
            print(f"Kept existing config file (not modified): {path}")
        logs.mkdir(parents=True, exist_ok=True)
        print(f"Log directory: {logs}")
    except OSError as error:
        print(f"Setup failed: {error}")
        return 1

    print()
    print("Checking your environment...")
    print()
    status = run_doctor(path, environ)
    print()
    if status:
        print("Setup files are ready. Fix the problems above, then run `coder`.")
    else:
        print("Setup complete. Run `coder` to start.")
    return status
