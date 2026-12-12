"""Audit helpers for plan coordination (Phase 8.3)."""

from __future__ import annotations

from coder_ai import audit
from coder_ai.audit import AuditEvent, Outcome, Resource, ResourceKind

_COMPONENT = audit.actor("plan_coordinator")

COORD_SKIP_REASONS = frozenset({
    "completed",
    "cancelled",
    "blocked",
    "dependency_failed",
    "not_ready",
})


def record_coordination_started(*, plan_id: str, task_count: int, project_id: str | None) -> None:
    """Append coordination.started."""
    audit.get_journal().record(AuditEvent(
        "coordination.started",
        Outcome.REQUESTED,
        _COMPONENT,
        resource=Resource(ResourceKind.PLAN, audit.identifier(plan_id)),
        project_id=audit.project_ref(project_id),
        metadata={"tasks": task_count, "mode": "sequential"},
    ))


def record_coordination_completed(
    *,
    plan_id: str,
    attempted: int,
    succeeded: int,
    failed: int,
    stopped: bool,
    project_id: str | None,
) -> None:
    """Append coordination.completed."""
    audit.get_journal().record(AuditEvent(
        "coordination.completed",
        Outcome.SUCCEEDED if not stopped else Outcome.FAILED,
        _COMPONENT,
        resource=Resource(ResourceKind.PLAN, audit.identifier(plan_id)),
        project_id=audit.project_ref(project_id),
        metadata={
            "attempted": attempted,
            "succeeded": succeeded,
            "failed": failed,
            "stopped": stopped,
        },
    ))


def record_coordination_task_skipped(
    *,
    plan_id: str,
    task_id: str,
    reason: str,
    project_id: str | None,
) -> None:
    """Append coordination.task_skipped."""
    if reason not in COORD_SKIP_REASONS:
        reason = "not_ready"
    audit.get_journal().record(AuditEvent(
        "coordination.task_skipped",
        Outcome.REFUSED,
        _COMPONENT,
        resource=Resource(ResourceKind.PLAN, audit.identifier(plan_id)),
        project_id=audit.project_ref(project_id),
        metadata={"task": task_id, "reason": reason},
    ))