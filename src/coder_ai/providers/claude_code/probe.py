"""Detect the official Claude CLI and verify required flags (ADR-031)."""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass

from coder_ai.providers.claude_code.constants import REQUIRED_HELP_MARKERS
from coder_ai.providers.claude_code.environment import claude_code_environment

_HELP_TIMEOUT = 15.0
_VERSION_TIMEOUT = 10.0


@dataclass(frozen=True)
class ClaudeCliProbe:
    """Result of locating and checking the Claude Code CLI."""

    executable: str | None
    version: str | None
    help_text: str | None
    capabilities_ok: bool
    reason: str

    @property
    def enabled(self) -> bool:
        return self.executable is not None and self.capabilities_ok


def locate_claude(executable: str | None = None) -> str | None:
    """Return the path to claude, or None when not installed."""
    if executable:
        path = os.path.abspath(os.path.expanduser(executable))
        return path if os.path.isfile(path) and os.access(path, os.X_OK) else None
    return shutil.which("claude")


def probe_claude_cli(executable: str | None = None) -> ClaudeCliProbe:
    """Run --version and --help; refuse when required options are missing."""
    binary = locate_claude(executable)
    if not binary:
        return ClaudeCliProbe(None, None, None, False, "The official claude CLI is not installed.")
    env = claude_code_environment()
    version: str | None = None
    try:
        result = subprocess.run(
            [binary, "--version"],
            capture_output=True,
            timeout=_VERSION_TIMEOUT,
            env=env,
            stdin=subprocess.DEVNULL,
            shell=False,
            close_fds=True,
        )
        if result.returncode == 0:
            version = (result.stdout or result.stderr).decode("utf-8", "replace").strip().splitlines()
            version = version[0] if version else None
    except (OSError, subprocess.TimeoutExpired):
        version = None
    try:
        help_result = subprocess.run(
            [binary, "--help"],
            capture_output=True,
            timeout=_HELP_TIMEOUT,
            env=env,
            stdin=subprocess.DEVNULL,
            shell=False,
            close_fds=True,
        )
        help_text = help_result.stdout.decode("utf-8", "replace")
    except (OSError, subprocess.TimeoutExpired) as error:
        return ClaudeCliProbe(binary, version, None, False,
                              f"Could not read claude --help: {error}")
    missing = [marker for marker in REQUIRED_HELP_MARKERS if marker not in help_text]
    if missing:
        return ClaudeCliProbe(
            binary,
            version,
            help_text,
            False,
            "This claude version is missing required options "
            f"({', '.join(missing)}); the reviewer stays disabled.",
        )
    return ClaudeCliProbe(binary, version, help_text, True, "")


def validate_invocation_argv(argv: list[str]) -> None:
    """Refuse argv that would widen access or bypass subscription auth."""
    from coder_ai.providers.claude_code.constants import FORBIDDEN_ARGV_TOKENS

    for token in argv[1:]:
        bare = token.split("=", 1)[0]
        if bare in FORBIDDEN_ARGV_TOKENS:
            raise ValueError(f"Forbidden claude argument: {token}")