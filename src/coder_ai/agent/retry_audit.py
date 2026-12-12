"""Audit helpers for task failure classification and retries (Phase 7.2)."""

from __future__ import annotations

from coder_ai import audit
from coder_ai.agent.failure import FailureClassification
from coder_ai.audit.events import TASK_FAILURE_CATEGORIES
from coder_ai.agent.retry_policy import RetryDecision
from coder_ai.audit import AuditEvent, Outcome, Resource, ResourceKind

_COMPONENT = audit.actor("task_retry")


def record_failure_classified(
    *,
    plan_id: str,
    task_id: str,
    classification: FailureClassification,
    project_id: str | None,
    tool_calls: int,
) -> None:
    """Append task.failure.classified without recording messages or code."""
    category = classification.category
    if category not in TASK_FAILURE_CATEGORIES:
        category = "unknown"
    audit.get_journal().record(AuditEvent(
        "task.failure.classified",
        Outcome.FAILED,
        _COMPONENT,
        resource=Resource(ResourceKind.PLAN, audit.identifier(plan_id)),
        project_id=audit.project_ref(project_id),
        metadata={
            "task": task_id,
            "category": category,
            "retryable": classification.retryable,
            "tool_calls": tool_calls,
        },
    ))


def record_retry_decided(
    *,
    plan_id: str,
    task_id: str,
    decision: RetryDecision,
    project_id: str | None,
) -> None:
    """Append task.retry.decided for one retry policy outcome."""
    audit.get_journal().record(AuditEvent(
        "task.retry.decided",
        Outcome.SUCCEEDED if decision.action == "retry" else Outcome.REFUSED,
        _COMPONENT,
        resource=Resource(ResourceKind.PLAN, audit.identifier(plan_id)),
        project_id=audit.project_ref(project_id),
        metadata={
            "task": task_id,
            "action": decision.action,
            "attempt": decision.attempt,
            "reason": decision.reason,
        },
    ))