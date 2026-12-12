"""Audit helpers for supervisor decisions (Phase 8.2)."""

from __future__ import annotations

from coder_ai import audit
from coder_ai.audit import AuditEvent, Outcome, Resource, ResourceKind
from coder_ai.supervisor.types import SUPERVISOR_OUTCOMES, SUPERVISOR_REASONS, SupervisorDecision

_COMPONENT = audit.actor("supervisor")


def record_supervisor_evaluation(
    *,
    plan_id: str,
    task_id: str,
    decision: SupervisorDecision,
    project_id: str | None,
) -> None:
    """Append supervisor.evaluated with outcome metadata only."""
    outcome = Outcome.SUCCEEDED
    if decision.outcome == "needs_user":
        outcome = Outcome.REFUSED
    elif decision.outcome in ("halt", "blocked"):
        outcome = Outcome.FAILED
    primary = decision.primary_reason
    if primary not in SUPERVISOR_REASONS:
        primary = "task_not_runnable"
    supervisor_outcome = decision.outcome if decision.outcome in SUPERVISOR_OUTCOMES else "needs_user"
    audit.get_journal().record(AuditEvent(
        "supervisor.evaluated",
        outcome,
        _COMPONENT,
        resource=Resource(ResourceKind.PLAN, audit.identifier(plan_id)),
        project_id=audit.project_ref(project_id),
        metadata={
            "task": task_id,
            "outcome": supervisor_outcome,
            "reason": primary,
            "requires_user": decision.requires_user,
            "may_complete": decision.may_mark_complete,
            "recommendations": len(decision.recommendations),
        },
    ))