"""Review-provider availability for routing (Phase 7.1)."""

from __future__ import annotations

from dataclasses import dataclass

from coder_ai.providers.claude_code.probe import probe_claude_cli
from coder_ai.providers.codex_cli.probe import probe_codex_cli
from coder_ai.providers.gemini_cli.probe import probe_gemini_cli
from coder_ai.routing.types import AUTO_REVIEWER_IDS, MANUAL_ONLY_REVIEWER_IDS


@dataclass(frozen=True)
class ReviewerStatus:
    """Whether a CLI reviewer is installed and eligible for automatic routing."""

    reviewer_id: str
    probe_enabled: bool
    auto_routing_allowed: bool
    reason: str = ""


def list_reviewer_status() -> tuple[ReviewerStatus, ...]:
    """Probe each known CLI reviewer without reading credentials."""
    probes = (
        ("claude-code", probe_claude_cli()),
        ("openai-codex", probe_codex_cli()),
        ("gemini-cli", probe_gemini_cli()),
    )
    result: list[ReviewerStatus] = []
    for reviewer_id, probe in probes:
        auto = reviewer_id in AUTO_REVIEWER_IDS and probe.enabled
        reason = ""
        if reviewer_id in MANUAL_ONLY_REVIEWER_IDS and probe.enabled:
            reason = ("Gemini CLI is not verified for automatic routing; use "
                        "`coder review --provider gemini-cli` explicitly.")
        elif reviewer_id in MANUAL_ONLY_REVIEWER_IDS:
            reason = probe.reason or "Gemini CLI reviewer is not available."
        elif not probe.enabled:
            reason = probe.reason
        result.append(ReviewerStatus(reviewer_id, probe.enabled, auto, reason))
    return tuple(result)