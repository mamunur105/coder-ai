"""Run read-only system queries and record why any of them failed."""

import glob
import os
import subprocess
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from coder_ai.providers.credentials import child_environment

Runner = Callable[[Sequence[str], float], str]


def run_command(args: Sequence[str], timeout: float) -> str:
    """Run a command without a shell and return stdout, raising on failure."""
    result = subprocess.run(
        list(args),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=True,
        stdin=subprocess.DEVNULL,
        env={**child_environment(), "LC_ALL": "C"},
    )
    return result.stdout


class Probe:
    """Provide guarded, read-only access to commands, files and the registry."""

    def __init__(
        self,
        runner: Runner = run_command,
        environ: Mapping[str, str] | None = None,
        registry: object | None = None,
    ) -> None:
        """Initialize the probe with replaceable system access functions."""
        self._runner = runner
        self.environ = os.environ if environ is None else environ
        self.registry = registry
        self.notes: list[str] = []

    def note(self, message: str) -> None:
        """Record a detection limitation once."""
        if message not in self.notes:
            self.notes.append(message)

    def run(self, *args: str, timeout: float = 10.0, quiet: bool = False) -> str | None:
        """Return command output, or None (with a note unless quiet) on failure."""
        name = args[0]
        try:
            return self._runner(args, timeout)
        except FileNotFoundError:
            problem = f"`{name}` is not available"
        except PermissionError:
            problem = f"permission denied running `{name}`"
        except subprocess.TimeoutExpired:
            problem = f"`{name}` timed out after {timeout:g}s"
        except subprocess.CalledProcessError as error:
            problem = f"`{' '.join(args)}` exited with status {error.returncode}"
        except OSError as error:
            problem = f"could not run `{name}`: {error}"

        if not quiet:
            self.note(problem)
        return None

    def read(self, path: str | Path) -> str | None:
        """Return a text file's contents, or None if missing or unreadable."""
        try:
            return Path(path).read_text(encoding="utf-8", errors="replace")
        except (FileNotFoundError, NotADirectoryError):
            return None
        except PermissionError:
            self.note(f"permission denied reading {path}")
        except OSError as error:
            self.note(f"could not read {path}: {error}")
        return None

    def glob(self, pattern: str) -> list[str]:
        """Return sorted paths matching a glob pattern."""
        return sorted(glob.glob(pattern))

    def exists(self, path: str | Path) -> bool:
        """Return True if the path exists."""
        return Path(path).exists()
