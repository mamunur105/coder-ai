"""Allowlisted project commands without a shell (Phase 4.5, ADR-026).

The model never supplies a shell line. It picks one command id from a fixed list and
optional validated arguments. CODER AI builds argv, resolves executables only from a
restricted PATH, runs in the project folder with a scrubbed environment and a temporary
HOME, and kills the whole process group when the deadline passes.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from coder_ai.tools.bounded_process import DEFAULT_MAX_STDERR, DEFAULT_MAX_STDOUT, run_bounded
from coder_ai.tools.schema import ToolError, ToolTimeout
from coder_ai.tools.workspace import Workspace, WorkspaceError

COMMAND_TIMEOUT_SECONDS = 120.0
SHORT_TIMEOUT_SECONDS = 30.0
MAX_DISPLAY_STDOUT = 20_000
MAX_DISPLAY_STDERR = 4_000

# Search only standard system locations (plus the Homebrew prefix when it exists).
_SEARCH_PATH = tuple(
    dict.fromkeys(folder for folder in (
        "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin",
    ) if folder and os.path.isdir(folder))
)


class CommandError(ToolError):
    """A command could not be planned or run."""


@dataclass(frozen=True)
class CommandPlan:
    """A resolved command ready to run or show in an approval dialog."""

    command_id: str
    argv: tuple[str, ...]
    summary: str
    destructive: bool
    timeout_seconds: float


def _safe_path() -> str:
    """Return PATH containing only the allowed folders that exist."""
    return os.pathsep.join(_SEARCH_PATH)


def resolve_executable(name: str, workspace_root: Path) -> str:
    """Return the absolute path to name on the restricted PATH.

    Refuses a program inside the project or one reached through a symlink whose target
    lies outside the allowed folders.
    """
    if os.path.isabs(name) or "/" in name or os.sep in name:
        raise CommandError(f"Program {name!r} is not on the allowlist.")
    candidates = [Path(path) / name for path in _SEARCH_PATH]
    for candidate in candidates:
        if not candidate.is_file():
            continue
        real = Path(os.path.realpath(candidate))
        if real == workspace_root or real.is_relative_to(workspace_root):
            raise CommandError(
                f"Program {name!r} inside the project folder is not allowed.")
        if not any(real == Path(folder) or real.is_relative_to(folder) for folder in _SEARCH_PATH):
            raise CommandError(f"Program {name!r} is not in a trusted location.")
        return str(real)
    raise CommandError(f"Program {name!r} was not found on the restricted PATH.")


def scrubbed_environment(home: str) -> dict[str, str]:
    """Return a minimal environment; nothing is inherited from the parent process."""
    env = {
        "HOME": home,
        "PATH": _safe_path(),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "LC_CTYPE": "C.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUNBUFFERED": "1",
        "NO_COLOR": "1",
        "TERM": "dumb",
        "GIT_TERMINAL_PROMPT": "0",
    }
    if os.name == "nt" and "SYSTEMROOT" in os.environ:
        env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
    return env


def _optional_path(workspace: Workspace, relative: str) -> str:
    """Return a relative path for argv, or '.' when omitted."""
    target = workspace.resolve(relative or ".")
    return workspace.relative(target)


def _argv_pytest(workspace: Workspace, arguments: dict[str, Any]) -> list[str]:
    """Build argv for pytest in the project."""
    exe = resolve_executable("pytest", workspace.root)
    path = _optional_path(workspace, arguments.get("path", "."))
    argv = [exe, "--tb=short", "-q"]
    if path != ".":
        argv.append(path)
    return argv


def _argv_python_version(workspace: Workspace, arguments: dict[str, Any]) -> list[str]:
    """Build argv for python --version."""
    del arguments
    return [resolve_executable("python3", workspace.root), "--version"]


@dataclass(frozen=True)
class _AllowlistEntry:
    """One allowlisted command id."""

    description: str
    destructive: bool
    timeout_seconds: float
    build: Callable[[Workspace, dict[str, Any]], list[str]]


_ALLOWLIST: dict[str, _AllowlistEntry] = {
    "pytest": _AllowlistEntry(
        "Run pytest in the project (quiet, short tracebacks).",
        False, COMMAND_TIMEOUT_SECONDS, _argv_pytest),
    "python_version": _AllowlistEntry(
        "Print the Python 3 version from the restricted PATH.",
        False, SHORT_TIMEOUT_SECONDS, _argv_python_version),
}


def allowlisted_command_ids() -> tuple[str, ...]:
    """Return the command ids the model may request."""
    return tuple(_ALLOWLIST)


def plan_command(workspace: Workspace, arguments: dict[str, Any]) -> CommandPlan:
    """Resolve a command id to argv without running it."""
    command_id = arguments["command"]
    entry = _ALLOWLIST.get(command_id)
    if entry is None:
        raise CommandError(f"Unknown command {command_id!r}.")
    try:
        argv = entry.build(workspace, arguments)
    except WorkspaceError as error:
        raise CommandError(str(error)) from error
    if not argv:
        raise CommandError("The command could not be built.")
    summary = f"{command_id}: {' '.join(argv)}"
    return CommandPlan(command_id, tuple(argv), summary, entry.destructive,
                     entry.timeout_seconds)


def run_planned(workspace: Workspace, plan: CommandPlan) -> dict[str, Any]:
    """Run a planned command and return exit code and capped output."""
    with tempfile.TemporaryDirectory(prefix="coder-ai-cmd-home-") as home:
        output = run_bounded(list(plan.argv), workspace.root,
                             scrubbed_environment(home), plan.timeout_seconds,
                             max_stdout=DEFAULT_MAX_STDOUT, max_stderr=DEFAULT_MAX_STDERR)
    stdout = output.stdout.decode("utf-8", "replace")
    stderr = output.stderr.decode("utf-8", "replace")
    if output.timed_out:
        raise ToolTimeout(
            f"The command did not finish within {plan.timeout_seconds:g}s and was stopped.")
    return {
        "command": plan.command_id,
        "exit_code": output.returncode,
        "stdout": stdout[:MAX_DISPLAY_STDOUT],
        "stderr": stderr[:MAX_DISPLAY_STDERR],
        "output_truncated": output.truncated,
        "timed_out": output.timed_out,
    }