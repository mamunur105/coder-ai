"""Construct external reviewers by id."""

from __future__ import annotations

from coder_ai.providers.egress_gate import EgressApprover
from coder_ai.review.base import ReviewProvider

DEFAULT_REVIEW_PROVIDER = "claude-code"
REVIEW_PROVIDER_IDS = frozenset({"claude-code", "openai-codex", "gemini-cli"})


def normalize_review_provider(name: str) -> str:
    """Return a known review provider id or raise ValueError."""
    normalized = name.strip().lower()
    if normalized in ("claude", "claude-code"):
        return "claude-code"
    if normalized in ("codex", "openai-codex", "openai"):
        return "openai-codex"
    if normalized in ("gemini", "gemini-cli", "google-gemini"):
        return "gemini-cli"
    if normalized in REVIEW_PROVIDER_IDS:
        return normalized
    raise ValueError(
        f"Unknown review provider {name.strip()!r}. "
        f"Available: claude-code, openai-codex, gemini-cli.",
    )


def create_reviewer(
    provider_id: str,
    approver: EgressApprover | None = None,
) -> ReviewProvider:
    """Return a ReviewProvider for the given id."""
    normalized = normalize_review_provider(provider_id)
    if normalized == "claude-code":
        from coder_ai.providers.claude_code.reviewer import create_claude_code_reviewer

        return create_claude_code_reviewer(approver)
    if normalized == "openai-codex":
        from coder_ai.providers.codex_cli.reviewer import create_codex_cli_reviewer

        return create_codex_cli_reviewer(approver)
    from coder_ai.providers.gemini_cli.reviewer import create_gemini_cli_reviewer

    return create_gemini_cli_reviewer(approver)