"""Audit helpers for routing decisions (Phase 7.1)."""

from __future__ import annotations

from coder_ai import audit
from coder_ai.audit import Action, AuditEvent, Outcome, Resource, ResourceKind
from coder_ai.routing.types import ROUTING_REASONS, RoutingDecision, _NONE

_COMPONENT = audit.actor("task_router")


def record_routing_decision(decision: RoutingDecision, *, plan_id: str,
                            project_id: str | None = None) -> None:
    """Append one routing.decided event; follows journal failure policy."""
    if decision.reason not in ROUTING_REASONS:
        raise ValueError(f"Invalid routing reason code {decision.reason!r}.")
    outcome = {
        "selected": Outcome.SUCCEEDED,
        "refused": Outcome.REFUSED,
        "no_match": Outcome.FAILED,
    }[decision.outcome]
    metadata = {
        "task": decision.analysis.task_id,
        "role": decision.analysis.role,
        "category": decision.analysis.category,
        "complexity": decision.analysis.complexity,
        "outcome": decision.outcome,
        "reason": decision.reason,
        "capabilities": decision.analysis.capability_count(),
        "provider": decision.provider_id,
        "model": decision.model_id,
        "reviewer": decision.reviewer_id,
    }
    audit.get_journal().record(AuditEvent(
        "routing.decided",
        outcome,
        _COMPONENT,
        action=Action.DECIDE,
        resource=Resource(ResourceKind.PLAN, audit.identifier(plan_id)),
        project_id=audit.project_ref(project_id) if project_id else None,
        metadata=metadata,
    ))