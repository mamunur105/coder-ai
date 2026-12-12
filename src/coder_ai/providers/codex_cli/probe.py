"""Detect the official Codex CLI and verify required flags (ADR-035)."""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass

from coder_ai.providers.codex_cli.constants import REQUIRED_EXEC_HELP_MARKERS, REQUIRED_TOP_HELP_MARKERS
from coder_ai.providers.codex_cli.environment import codex_cli_environment

_HELP_TIMEOUT = 15.0
_VERSION_TIMEOUT = 10.0
_AUTH_TIMEOUT = 10.0


@dataclass(frozen=True)
class CodexCliProbe:
    """Result of locating and checking the OpenAI Codex CLI."""

    executable: str | None
    version: str | None
    help_text: str | None
    capabilities_ok: bool
    authenticated: bool
    reason: str

    @property
    def enabled(self) -> bool:
        return (
            self.executable is not None
            and self.capabilities_ok
            and self.authenticated
        )


def locate_codex(executable: str | None = None) -> str | None:
    """Return the path to codex, or None when not installed."""
    if executable:
        path = os.path.abspath(os.path.expanduser(executable))
        return path if os.path.isfile(path) and os.access(path, os.X_OK) else None
    return shutil.which("codex")


def _run(binary: str, argv: list[str], timeout: float) -> subprocess.CompletedProcess[bytes] | None:
    env = codex_cli_environment()
    try:
        return subprocess.run(
            [binary, *argv],
            capture_output=True,
            timeout=timeout,
            env=env,
            stdin=subprocess.DEVNULL,
            shell=False,
            close_fds=True,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def probe_codex_cli(executable: str | None = None) -> CodexCliProbe:
    """Run --help on codex and codex exec; check login status without reading credentials."""
    binary = locate_codex(executable)
    if not binary:
        return CodexCliProbe(
            None, None, None, False, False,
            "The official codex CLI is not installed.",
        )
    version: str | None = None
    version_result = _run(binary, ["--version"], _VERSION_TIMEOUT)
    if version_result is not None and version_result.returncode == 0:
        raw = (version_result.stdout or version_result.stderr).decode("utf-8", "replace").strip()
        version = raw.splitlines()[0] if raw else None
    top_help_result = _run(binary, ["--help"], _HELP_TIMEOUT)
    if top_help_result is None:
        return CodexCliProbe(binary, version, None, False, False,
                             "Could not read codex --help.")
    top_help = top_help_result.stdout.decode("utf-8", "replace")
    missing_top = [marker for marker in REQUIRED_TOP_HELP_MARKERS if marker not in top_help]
    if missing_top:
        return CodexCliProbe(
            binary, version, top_help, False, False,
            "This codex version is missing the exec subcommand; the reviewer stays disabled.",
        )
    exec_help_result = _run(binary, ["exec", "--help"], _HELP_TIMEOUT)
    if exec_help_result is None:
        return CodexCliProbe(binary, version, top_help, False, False,
                             "Could not read codex exec --help.")
    exec_help = exec_help_result.stdout.decode("utf-8", "replace")
    missing = [marker for marker in REQUIRED_EXEC_HELP_MARKERS if marker not in exec_help]
    if missing:
        return CodexCliProbe(
            binary,
            version,
            exec_help,
            False,
            False,
            "This codex version is missing required exec options "
            f"({', '.join(missing)}); the reviewer stays disabled.",
        )
    auth_result = _run(binary, ["login", "status"], _AUTH_TIMEOUT)
    authenticated = auth_result is not None and auth_result.returncode == 0
    reason = ""
    if not authenticated:
        reason = "Codex is not logged in. Run `codex login` in your terminal first."
    return CodexCliProbe(binary, version, exec_help, True, authenticated, reason)


def validate_invocation_argv(argv: list[str]) -> None:
    """Refuse argv that would widen access or bypass sandboxing."""
    from coder_ai.providers.codex_cli.constants import FORBIDDEN_ARGV_TOKENS

    sandbox_next_is_danger = False
    for index, token in enumerate(argv[1:]):
        bare = token.split("=", 1)[0]
        if bare in FORBIDDEN_ARGV_TOKENS:
            raise ValueError(f"Forbidden codex argument: {token}")
        if bare in ("--sandbox", "-s"):
            sandbox_next_is_danger = True
            continue
        if sandbox_next_is_danger:
            sandbox_next_is_danger = False
            value = token.strip().lower()
            if value not in ("read-only",):
                raise ValueError(f"Forbidden codex sandbox policy: {token}")