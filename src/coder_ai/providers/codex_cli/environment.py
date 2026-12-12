"""Controlled environment for Codex CLI subprocesses (ADR-034, ADR-014)."""

from __future__ import annotations

from coder_ai.providers.claude_code.environment import claude_code_environment


def codex_cli_environment(environ=None) -> dict[str, str]:
    """Return a minimal environment without OpenAI/Codex billing variables."""
    return claude_code_environment(environ)