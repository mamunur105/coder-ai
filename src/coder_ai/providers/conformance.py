"""Provider conformance helpers (Phase 6.0)."""

from __future__ import annotations

from coder_ai.providers.base import ChatProvider
from coder_ai.providers.egress_gate import EgressGatedProvider, gate_operational, unwrap_egress


class ConformanceError(Exception):
    """A provider adapter failed the conformance suite."""


def assert_claude_reviewer_enabled(reviewer: object) -> None:
    """Require Claude Code reviewer to be disabled when capabilities are unproven."""
    from coder_ai.providers.claude_code.reviewer import ClaudeCodeReviewer

    if not isinstance(reviewer, ClaudeCodeReviewer):
        raise ConformanceError("Expected a ClaudeCodeReviewer instance.")
    if reviewer.availability().available and not gate_operational():
        raise ConformanceError("Claude reviewer cannot be enabled without the egress gate.")


def assert_egress_protected(provider: ChatProvider) -> None:
    """Require non-local providers to be wrapped in EgressGatedProvider."""
    from coder_ai.providers.audited import unwrap as unwrap_audited

    provider = unwrap_audited(provider)
    if provider.info.local:
        return
    if not gate_operational():
        raise ConformanceError("The egress gate is not operational.")
    if not isinstance(provider, EgressGatedProvider):
        raise ConformanceError(
            f"Non-local provider {provider.info.id!r} must be wrapped with egress_wrap().")