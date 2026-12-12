"""Plan-task AI review workflow after deterministic verification (Phase 8.1)."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

from coder_ai import audit
from coder_ai.agent.schema import (
    PLAN_APPROVED,
    VERIF_PASSED,
    Plan,
    StoredReviewFinding,
    Task,
    TaskAiReview,
    now,
)
from coder_ai.audit import AuditEvent, Outcome, Resource, ResourceKind
from coder_ai.review.base import ReviewProvider, ReviewResult, ReviewerError
from coder_ai.review.build import packet_for_task
from coder_ai.review.config import ReviewerSettings
from coder_ai.review.registry import create_reviewer
from coder_ai.review.service import run_review
from coder_ai.routing.router import TaskRouter

_COMPONENT = audit.actor("task_review_workflow")


class _ReviewRouterRegistry:
    """Placeholder; review routing does not consult the model registry."""

AI_REVIEW_PASSED = "passed"
AI_REVIEW_FAILED = "failed"
AI_REVIEW_REFUSED = "refused"
AI_REVIEW_SKIPPED = "skipped"


class ReviewWorkflowError(Exception):
    """The task review workflow cannot proceed."""


@dataclass(frozen=True)
class TaskReviewOutcome:
    """Result of one plan-task AI review."""

    plan: Plan
    task_id: str
    review: TaskAiReview


def _require_verification_passed(task: Task) -> None:
    """Refuse review until deterministic verification succeeded."""
    record = task.verification_record
    if record is None or record.status != VERIF_PASSED:
        raise ReviewWorkflowError(
            f"{task.id} must pass deterministic verification before AI review. "
            "Run `coder plan run` or `coder plan verify` first.",
        )


def select_reviewer_provider(
    task: Task,
    settings: ReviewerSettings,
    *,
    explicit_provider: str | None,
) -> tuple[str, str]:
    """Return provider id and routing reason for audit reporting."""
    chosen = explicit_provider or settings.resolved_explicit_provider()
    router = TaskRouter(_ReviewRouterRegistry())  # type: ignore[arg-type]
    if chosen is not None:
        decision = router.route_review(task, reviewer_id=chosen, allow_executor_task=True)
        if decision.outcome != "selected":
            raise ReviewWorkflowError(decision.summary())
        return decision.reviewer_id, decision.reason
    decision = router.route_review(task, allow_executor_task=True)
    if decision.outcome != "selected":
        raise ReviewWorkflowError(decision.summary())
    return decision.reviewer_id, decision.reason


def _store_findings(result: ReviewResult) -> tuple[StoredReviewFinding, ...]:
    """Convert validated findings into storable task records."""
    stored: list[StoredReviewFinding] = []
    for index, item in enumerate(result.findings.findings, start=1):
        stored.append(
            StoredReviewFinding(
                item.finding_id or f"F{index}",
                item.severity,
                item.category,
                item.title,
                item.explanation,
                item.file,
                item.line,
                item.evidence,
                item.remediation,
                item.confidence,
            )
        )
    return tuple(stored)


def _severity_counts(findings: tuple[StoredReviewFinding, ...]) -> dict[str, int]:
    """Count findings by severity."""
    counts = {"critical": 0, "error": 0, "warn": 0, "info": 0}
    for item in findings:
        if item.severity in counts:
            counts[item.severity] += 1
    return counts


def record_task_review_completed(
    *,
    plan_id: str,
    task_id: str,
    provider_id: str,
    status: str,
    findings: tuple[StoredReviewFinding, ...],
    project_id: str | None,
) -> None:
    """Append task.review.completed without finding text."""
    counts = _severity_counts(findings)
    outcome = Outcome.SUCCEEDED
    if status == AI_REVIEW_REFUSED:
        outcome = Outcome.REFUSED
    elif status != AI_REVIEW_PASSED:
        outcome = Outcome.FAILED
    audit.get_journal().record(AuditEvent(
        "task.review.completed",
        outcome,
        _COMPONENT,
        resource=Resource(ResourceKind.PLAN, audit.identifier(plan_id)),
        project_id=audit.project_ref(project_id),
        metadata={
            "task": task_id,
            "provider": provider_id,
            "status": status,
            "findings": len(findings),
            "critical": counts["critical"],
            "error": counts["error"],
            "warn": counts["warn"],
        },
    ))


def run_task_ai_review(
    plan: Plan,
    task_id: str,
    workspace: Path,
    reviewer: ReviewProvider,
    *,
    provider_id: str,
    project_id: str | None,
) -> TaskReviewOutcome:
    """Run one external review for a verified task and attach findings to the plan."""
    if plan.status != PLAN_APPROVED:
        raise ReviewWorkflowError("The plan must be approved before AI review.")
    task = plan.task(task_id)
    if task is None:
        raise ReviewWorkflowError(f"No task {task_id.upper()} in this plan.")
    _require_verification_passed(task)
    started = now()
    review = TaskAiReview(started, None, AI_REVIEW_FAILED, provider_id, (), "Review failed.")
    try:
        packet = packet_for_task(plan, task_id, workspace, require_verification_passed=True)
        result = run_review(reviewer, packet)
        stored = _store_findings(result)
        has_blocking = any(item.severity in ("error", "critical") for item in stored)
        status = AI_REVIEW_FAILED if has_blocking else AI_REVIEW_PASSED
        summary = (
            f"AI review found {len(stored)} finding(s)."
            if stored
            else "AI review reported no findings."
        )
        review = TaskAiReview(started, now(), status, provider_id, stored, summary)
        record_task_review_completed(
            plan_id=plan.id,
            task_id=task_id,
            provider_id=provider_id,
            status=status,
            findings=stored,
            project_id=project_id,
        )
    except ReviewerError as error:
        review = TaskAiReview(
            started, now(), AI_REVIEW_REFUSED, provider_id, (),
            str(error)[:300],
        )
        record_task_review_completed(
            plan_id=plan.id,
            task_id=task_id,
            provider_id=provider_id,
            status=AI_REVIEW_REFUSED,
            findings=(),
            project_id=project_id,
        )
    updated = replace(task, ai_review=review)
    new_plan = replace(plan, tasks=tuple(
        updated if item.id == task.id else item for item in plan.tasks))
    return TaskReviewOutcome(new_plan, task_id, review)


def review_plan_task(
    plan: Plan,
    task_id: str,
    workspace: Path,
    settings: ReviewerSettings,
    *,
    explicit_provider: str | None,
    approver: object,
    project_id: str | None,
) -> TaskReviewOutcome:
    """Select a reviewer, construct the adapter, and run the task review workflow."""
    task = plan.task(task_id)
    if task is None:
        raise ReviewWorkflowError(f"No task {task_id.upper()} in this plan.")
    provider_id, _reason = select_reviewer_provider(
        task, settings, explicit_provider=explicit_provider)
    reviewer = create_reviewer(provider_id, approver)  # type: ignore[arg-type]
    available = reviewer.availability()
    if not available.available:
        raise ReviewWorkflowError(available.reason or "The reviewer is not available.")
    return run_task_ai_review(
        plan, task_id, workspace, reviewer, provider_id=provider_id, project_id=project_id)