"""Detect the official Gemini CLI and verify required flags (ADR-036)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass

from coder_ai.providers.gemini_cli.constants import (
    AUTH_PROBE_PROMPT,
    AUTH_PROBE_TIMEOUT,
    REQUIRED_HELP_MARKERS,
)
from coder_ai.providers.gemini_cli.environment import gemini_cli_environment
from coder_ai.providers.gemini_cli.invoke import build_auth_probe_argv, validate_invocation_argv

_HELP_TIMEOUT = 15.0
_VERSION_TIMEOUT = 10.0


@dataclass(frozen=True)
class GeminiCliProbe:
    """Result of locating and checking the Gemini CLI."""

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


def locate_gemini(executable: str | None = None) -> str | None:
    """Return the path to gemini, or None when not installed."""
    if executable:
        path = os.path.abspath(os.path.expanduser(executable))
        return path if os.path.isfile(path) and os.access(path, os.X_OK) else None
    return shutil.which("gemini")


def _run(binary: str, argv: list[str], timeout: float) -> subprocess.CompletedProcess[bytes] | None:
    env = gemini_cli_environment()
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


def _auth_from_output(returncode: int, stdout: bytes, stderr: bytes) -> tuple[bool, str]:
    """Infer login state from a headless probe; never read credential files."""
    text_out = stdout.decode("utf-8", "replace")
    text_err = stderr.decode("utf-8", "replace").lower()
    if returncode == 0 and text_out.strip():
        try:
            data = json.loads(text_out)
        except json.JSONDecodeError:
            return False, "Gemini CLI returned invalid JSON during authentication check."
        if isinstance(data, dict) and data.get("error"):
            error = data["error"]
            if isinstance(error, dict):
                error_type = str(error.get("type", "")).lower()
                if "auth" in error_type:
                    return False, "Gemini is not logged in. Run `gemini` and sign in with Google first."
            return False, "Gemini CLI authentication check failed."
        return True, ""
    combined = f"{text_out}\n{text_err}".lower()
    if "auth" in combined or "login" in combined or "credential" in combined:
        return False, "Gemini is not logged in. Run `gemini` and sign in with Google first."
    return False, "Gemini CLI authentication could not be confirmed (no cached login for headless use)."


def probe_gemini_cli(executable: str | None = None) -> GeminiCliProbe:
    """Run --help and a minimal headless probe; refuse when required options are missing."""
    binary = locate_gemini(executable)
    if not binary:
        return GeminiCliProbe(
            None, None, None, False, False,
            "The official gemini CLI is not installed.",
        )
    version: str | None = None
    version_result = _run(binary, ["-v"], _VERSION_TIMEOUT)
    if version_result is not None and version_result.returncode == 0:
        raw = (version_result.stdout or version_result.stderr).decode("utf-8", "replace").strip()
        version = raw.splitlines()[0] if raw else None
    help_result = _run(binary, ["--help"], _HELP_TIMEOUT)
    if help_result is None:
        return GeminiCliProbe(binary, version, None, False, False,
                              "Could not read gemini --help.")
    help_text = help_result.stdout.decode("utf-8", "replace")
    missing = [marker for marker in REQUIRED_HELP_MARKERS if marker not in help_text]
    if missing:
        return GeminiCliProbe(
            binary,
            version,
            help_text,
            False,
            False,
            "This gemini version is missing required options "
            f"({', '.join(missing)}); the reviewer stays disabled.",
        )
    try:
        probe_argv = build_auth_probe_argv(binary)
        validate_invocation_argv(probe_argv)
    except ValueError as error:
        return GeminiCliProbe(binary, version, help_text, False, False, str(error))
    auth_run = _run(binary, probe_argv[1:], AUTH_PROBE_TIMEOUT)
    if auth_run is None:
        return GeminiCliProbe(
            binary, version, help_text, True, False,
            "Gemini CLI authentication check timed out.",
        )
    authenticated, reason = _auth_from_output(
        auth_run.returncode,
        auth_run.stdout,
        auth_run.stderr,
    )
    return GeminiCliProbe(binary, version, help_text, True, authenticated, reason)