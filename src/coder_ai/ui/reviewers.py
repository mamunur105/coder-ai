"""Read-only reviewer availability text for the terminal UI."""

from __future__ import annotations

from coder_ai.models.report import clean_lines
from coder_ai.providers.claude_code.probe import probe_claude_cli
from coder_ai.providers.codex_cli.probe import probe_codex_cli
from coder_ai.providers.gemini_cli.probe import probe_gemini_cli


def format_reviewer_status() -> str:
    """Return CLI reviewer probe results without credentials or network calls."""
    claude = probe_claude_cli()
    codex = probe_codex_cli()
    gemini = probe_gemini_cli()
    lines = [
        "External read-only reviewers (optional; egress consent required to run):",
        f"  Claude Code (claude-code): {'available' if claude.enabled else 'not available'}",
    ]
    if claude.reason:
        lines.append(f"    {claude.reason}")
    lines.append(
        f"  OpenAI Codex (openai-codex): {'available' if codex.enabled else 'not available'}"
    )
    if codex.reason:
        lines.append(f"    {codex.reason}")
    lines.append(
        f"  Google Gemini (gemini-cli): {'available' if gemini.enabled else 'not available'}"
    )
    if gemini.reason:
        lines.append(f"    {gemini.reason}")
    lines.append("Run reviews with `coder review` or enable [reviewer] in config for plan tasks.")
    return clean_lines("\n".join(lines))