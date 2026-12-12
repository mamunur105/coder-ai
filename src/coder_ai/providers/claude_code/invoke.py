"""Build argv and run claude -p in an isolated working directory."""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass

from coder_ai.providers.claude_code.constants import (
    DEFAULT_TIMEOUT_SECONDS,
    MAX_OUTPUT_BYTES,
    MAX_PROMPT_BYTES,
)
from coder_ai.providers.claude_code.environment import claude_code_environment
from coder_ai.providers.claude_code.probe import validate_invocation_argv
from coder_ai.tools.bounded_process import run_bounded


@dataclass(frozen=True)
class ClaudeInvocationResult:
    """Bounded subprocess result from one print-mode call."""

    returncode: int | None
    stdout: bytes
    stderr: bytes
    timed_out: bool
    truncated: bool
    work_dir: str


def build_review_argv(executable: str, prompt: str) -> list[str]:
    """Return argv for a prompt-only reviewer call (verified against claude --help)."""
    if len(prompt.encode("utf-8")) > MAX_PROMPT_BYTES:
        raise ValueError("Review prompt exceeds the maximum allowed size.")
    argv = [
        executable,
        "-p",
        "--output-format",
        "json",
        "--tools",
        "",
        "--setting-sources",
        "user",
        "--strict-mcp-config",
        "--no-session-persistence",
        "--permission-prompts",
        "none",
        prompt,
    ]
    validate_invocation_argv(argv)
    return argv


def run_review_cli(executable: str, prompt: str, *,
                    timeout: float = DEFAULT_TIMEOUT_SECONDS,
                    environ: dict[str, str] | None = None) -> ClaudeInvocationResult:
    """Run claude in a neutral temporary directory with a scrubbed environment."""
    argv = build_review_argv(executable, prompt)
    env = environ if environ is not None else claude_code_environment()
    with tempfile.TemporaryDirectory(prefix="coder-ai-claude-review-") as work_dir:
        output = run_bounded(argv, work_dir, env, timeout, max_stdout=MAX_OUTPUT_BYTES)
        return ClaudeInvocationResult(
            output.returncode,
            output.stdout,
            output.stderr,
            output.timed_out,
            output.truncated,
            work_dir,
        )