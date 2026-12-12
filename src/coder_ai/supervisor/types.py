"""Supervisor decision types (Phase 8.2)."""

from __future__ import annotations

from dataclasses import dataclass

SUPERVISOR_OUTCOMES = frozenset({"accept", "needs_user", "halt", "blocked"})
SUPERVISOR_REASONS = frozenset({
    "execution_succeeded",
    "execution_failed",
    "execution_cancelled",
    "execution_interrupted",
    "verification_passed",
    "verification_failed",
    "verification_unavailable",
    "verification_not_run",
    "review_passed",
    "review_findings_blocking",
    "review_refused",
    "review_not_run",
    "retry_limit_reached",
    "policy_failure_recorded",
    "task_not_runnable",
    "dependencies_unmet",
})


@dataclass(frozen=True)
class SupervisorDecision:
    """Structured supervisor assessment for one task (no LLM execution)."""

    outcome: str
    primary_reason: str
    reasons: tuple[str, ...]
    recommendations: tuple[str, ...]
    requires_user: bool
    may_mark_complete: bool
    allows_plan_continue: bool

    def summary(self) -> str:
        """Return a short explanation for CLI output."""
        parts = [f"Supervisor {self.outcome} ({self.primary_reason})."]
        for item in self.recommendations[:3]:
            if item:
                parts.append(item)
        return " ".join(parts)