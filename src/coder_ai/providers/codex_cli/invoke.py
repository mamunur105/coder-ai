"""Build argv and run `codex exec` in an isolated working directory."""

from __future__ import annotations

import tempfile
from dataclasses import dataclass

from coder_ai.providers.codex_cli.constants import (
    DEFAULT_TIMEOUT_SECONDS,
    MAX_OUTPUT_BYTES,
    MAX_PROMPT_BYTES,
)
from coder_ai.providers.codex_cli.environment import codex_cli_environment
from coder_ai.providers.codex_cli.probe import validate_invocation_argv
from coder_ai.tools.bounded_process import run_bounded


@dataclass(frozen=True)
class CodexInvocationResult:
    """Bounded subprocess result from one codex exec call."""

    returncode: int | None
    stdout: bytes
    stderr: bytes
    timed_out: bool
    truncated: bool
    work_dir: str


def build_review_argv(executable: str, prompt: str) -> list[str]:
    """Return argv for a prompt-only reviewer call (verified against codex exec --help)."""
    if len(prompt.encode("utf-8")) > MAX_PROMPT_BYTES:
        raise ValueError("Review prompt exceeds the maximum allowed size.")
    argv = [
        executable,
        "exec",
        "--sandbox",
        "read-only",
        "--json",
        "--ignore-user-config",
        "--ephemeral",
        prompt,
    ]
    validate_invocation_argv(argv)
    return argv


def run_review_cli(executable: str, prompt: str, *,
                    timeout: float = DEFAULT_TIMEOUT_SECONDS,
                    environ: dict[str, str] | None = None) -> CodexInvocationResult:
    """Run codex exec in a neutral temporary directory with a scrubbed environment."""
    argv = build_review_argv(executable, prompt)
    env = environ if environ is not None else codex_cli_environment()
    with tempfile.TemporaryDirectory(prefix="coder-ai-codex-review-") as work_dir:
        output = run_bounded(argv, work_dir, env, timeout, max_stdout=MAX_OUTPUT_BYTES)
        return CodexInvocationResult(
            output.returncode,
            output.stdout,
            output.stderr,
            output.timed_out,
            output.truncated,
            work_dir,
        )