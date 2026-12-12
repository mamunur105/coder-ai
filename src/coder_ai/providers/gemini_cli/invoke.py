"""Build argv and run `gemini -p` in an isolated working directory."""

from __future__ import annotations

import tempfile
from dataclasses import dataclass

from coder_ai.providers.gemini_cli.constants import (
    AUTH_PROBE_PROMPT,
    DEFAULT_TIMEOUT_SECONDS,
    MAX_OUTPUT_BYTES,
    MAX_PROMPT_BYTES,
)
from coder_ai.providers.gemini_cli.environment import gemini_cli_environment
from coder_ai.tools.bounded_process import run_bounded


def validate_invocation_argv(argv: list[str]) -> None:
    """Refuse argv that would widen access or bypass read-only mode."""
    from coder_ai.providers.gemini_cli.constants import FORBIDDEN_ARGV_TOKENS

    approval_next_must_be_plan = False
    for token in argv[1:]:
        bare = token.split("=", 1)[0]
        if bare in FORBIDDEN_ARGV_TOKENS:
            raise ValueError(f"Forbidden gemini argument: {token}")
        if bare == "--approval-mode":
            if "=" in token:
                mode = token.split("=", 1)[1].strip().lower()
                if mode != "plan":
                    raise ValueError(f"Forbidden gemini approval mode: {token}")
            else:
                approval_next_must_be_plan = True
            continue
        if approval_next_must_be_plan:
            approval_next_must_be_plan = False
            if token.strip().lower() != "plan":
                raise ValueError(f"Forbidden gemini approval mode: {token}")


@dataclass(frozen=True)
class GeminiInvocationResult:
    """Bounded subprocess result from one headless gemini call."""

    returncode: int | None
    stdout: bytes
    stderr: bytes
    timed_out: bool
    truncated: bool
    work_dir: str


def _headless_argv(executable: str, prompt: str) -> list[str]:
    if len(prompt.encode("utf-8")) > MAX_PROMPT_BYTES:
        raise ValueError("Review prompt exceeds the maximum allowed size.")
    argv = [
        executable,
        "-p",
        prompt,
        "--approval-mode",
        "plan",
        "-e",
        "none",
        "-o",
        "json",
    ]
    validate_invocation_argv(argv)
    return argv


def build_auth_probe_argv(executable: str) -> list[str]:
    """Argv for a minimal headless auth probe (same restrictions as review)."""
    return _headless_argv(executable, AUTH_PROBE_PROMPT)


def build_review_argv(executable: str, prompt: str) -> list[str]:
    """Return argv for a prompt-only reviewer call (verified against gemini --help)."""
    return _headless_argv(executable, prompt)


def run_review_cli(executable: str, prompt: str, *,
                    timeout: float = DEFAULT_TIMEOUT_SECONDS,
                    environ: dict[str, str] | None = None) -> GeminiInvocationResult:
    """Run gemini in a neutral temporary directory with a scrubbed environment."""
    argv = build_review_argv(executable, prompt)
    env = environ if environ is not None else gemini_cli_environment()
    with tempfile.TemporaryDirectory(prefix="coder-ai-gemini-review-") as work_dir:
        output = run_bounded(argv, work_dir, env, timeout, max_stdout=MAX_OUTPUT_BYTES)
        return GeminiInvocationResult(
            output.returncode,
            output.stdout,
            output.stderr,
            output.timed_out,
            output.truncated,
            work_dir,
        )