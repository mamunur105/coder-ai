"""Routing analysis and decision records (Phase 7.1)."""

from __future__ import annotations

from dataclasses import dataclass

TASK_CATEGORIES = frozenset({"implementation", "verification", "review", "research", "general"})
TASK_ROLES = frozenset({"executor", "reviewer"})
ROUTING_OUTCOMES = frozenset({"selected", "refused", "no_match"})
COMPLEXITIES = frozenset({"small", "medium", "large", "unknown"})

# Capabilities required by analysis (not provider APIs).
CAP_LOCAL_EXECUTION = "local_execution"
CAP_NATIVE_TOOL_CALLING = "native_tool_calling"
CAP_DETERMINISTIC_VERIFICATION = "deterministic_verification"
CAP_EXTERNAL_REVIEW_CLI = "external_review_cli"

ROUTING_REASONS = frozenset({
    "local_executor_selected",
    "explicit_selection_valid",
    "tool_calling_required",
    "tool_calling_missing",
    "not_execution_task",
    "model_ineligible",
    "model_remote_refused",
    "provider_not_local",
    "reviewer_selected",
    "reviewer_explicit",
    "reviewer_explicit_unverified",
    "no_reviewer_eligible",
    "gemini_not_auto_routed",
    "reviewer_separate_from_executor",
    "no_local_provider",
})

# Review CLI ids that may be chosen automatically when routing reviewer tasks (Phase 7.1).
AUTO_REVIEWER_IDS = frozenset({"claude-code", "openai-codex"})

# Requires live manual verification before automatic routing (ADR-036).
MANUAL_ONLY_REVIEWER_IDS = frozenset({"gemini-cli"})

_NONE = "none"


@dataclass(frozen=True)
class TaskAnalysis:
    """Deterministic classification of one plan task."""

    task_id: str
    category: str
    complexity: str
    role: str
    required_capabilities: tuple[str, ...]

    def capability_count(self) -> int:
        """Return how many capabilities the task requires."""
        return len(self.required_capabilities)


@dataclass(frozen=True)
class RoutingDecision:
    """Outcome of routing for one task and role."""

    analysis: TaskAnalysis
    outcome: str
    reason: str
    provider_id: str = _NONE
    model_id: str = _NONE
    reviewer_id: str = _NONE
    reasons: tuple[str, ...] = ()

    def summary(self) -> str:
        """Return a human-readable explanation without task body text."""
        parts = [f"Task {self.analysis.task_id}: {self.outcome} ({self.reason})."]
        if self.provider_id != _NONE and self.model_id != _NONE:
            parts.append(f"Executor: {self.provider_id} / {self.model_id}.")
        if self.reviewer_id != _NONE:
            parts.append(f"Reviewer: {self.reviewer_id}.")
        for extra in self.reasons:
            if extra and extra != self.reason:
                parts.append(extra)
        return " ".join(parts)