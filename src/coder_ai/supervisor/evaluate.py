"""Deterministic supervisor evaluation from structured task state (Phase 8.2)."""

from __future__ import annotations

from coder_ai.agent.failure import FAILURE_CATEGORIES
from coder_ai.agent.retry_policy import MAX_AUTOMATIC_RETRIES
from coder_ai.agent.schema import (
    EXEC_CANCELLED,
    EXEC_FAILED,
    EXEC_INTERRUPTED,
    EXEC_SUCCEEDED,
    VERIF_FAILED,
    VERIF_PASSED,
    VERIF_UNAVAILABLE,
    Task,
)
from coder_ai.supervisor.types import SUPERVISOR_OUTCOMES, SUPERVISOR_REASONS, SupervisorDecision


def _decision(
    outcome: str,
    primary: str,
    *,
    reasons: tuple[str, ...] = (),
    recommendations: tuple[str, ...] = (),
    requires_user: bool = False,
    may_mark_complete: bool = False,
    allows_plan_continue: bool = True,
) -> SupervisorDecision:
    """Build a decision with validated outcome and reason tokens."""
    if outcome not in SUPERVISOR_OUTCOMES:
        outcome = "needs_user"
    if primary not in SUPERVISOR_REASONS:
        primary = "task_not_runnable"
    return SupervisorDecision(
        outcome,
        primary,
        reasons or (primary,),
        recommendations,
        requires_user,
        may_mark_complete,
        allows_plan_continue,
    )


def evaluate_task(task: Task, *, dependencies_met: bool = True) -> SupervisorDecision:
    """Evaluate one task from execution, verification, review, and retry records."""
    if not dependencies_met:
        return _decision(
            "blocked",
            "dependencies_unmet",
            recommendations=("Wait until prerequisite tasks complete.",),
            allows_plan_continue=True,
        )

    execution = task.execution
    if execution is None:
        return _decision(
            "halt",
            "task_not_runnable",
            recommendations=(f"Run `coder plan run {task.id}` when the task is ready.",),
            allows_plan_continue=False,
        )

    if execution.status == EXEC_INTERRUPTED:
        return _decision(
            "needs_user",
            "execution_interrupted",
            recommendations=(
                f"Inspect the project, then `coder plan run {task.id} --recover` if safe.",
            ),
            requires_user=True,
            allows_plan_continue=False,
        )

    if execution.status == EXEC_CANCELLED:
        return _decision(
            "needs_user",
            "execution_cancelled",
            recommendations=("Re-run the task or cancel it explicitly if work should stop.",),
            requires_user=True,
            allows_plan_continue=False,
        )

    if execution.status == EXEC_FAILED:
        retry_note = ""
        if task.retry_state and task.retry_state.retries_used >= MAX_AUTOMATIC_RETRIES:
            retry_note = " Automatic retry limit reached."
        last = task.failure_history[-1].category if task.failure_history else "unknown"
        if last in FAILURE_CATEGORIES and last in ("policy_denial", "tool_execution_error"):
            return _decision(
                "needs_user",
                "policy_failure_recorded",
                recommendations=(
                    "Resolve policy or tool failures before re-running; rollback if needed.",
                    retry_note.strip(),
                ),
                requires_user=True,
                allows_plan_continue=False,
            )
        return _decision(
            "halt",
            "execution_failed",
            recommendations=(
                f"Fix the underlying issue, then re-run `coder plan run {task.id}`.{retry_note}",
            ),
            requires_user=task.retry_state is not None
            and task.retry_state.retries_used >= MAX_AUTOMATIC_RETRIES,
            allows_plan_continue=False,
        )

    if execution.status != EXEC_SUCCEEDED:
        return _decision("needs_user", "task_not_runnable", requires_user=True)

    verification = task.verification_record
    if verification is None:
        return _decision(
            "halt",
            "verification_not_run",
            recommendations=(f"Run `coder plan verify {task.id}` after execution.",),
            allows_plan_continue=False,
        )

    if verification.status == VERIF_FAILED:
        return _decision(
            "needs_user",
            "verification_failed",
            recommendations=(
                "Deterministic verification failed; fix tests before marking done.",
                f"Use `coder plan verify {task.id}` after fixes.",
            ),
            requires_user=True,
            allows_plan_continue=False,
        )

    if verification.status == VERIF_UNAVAILABLE:
        return _decision(
            "needs_user",
            "verification_unavailable",
            recommendations=(
                "No allowlisted verification command was recognized.",
                "Add structured verification (e.g. run:pytest) or mark done manually.",
            ),
            requires_user=True,
            allows_plan_continue=True,
        )

    review = task.ai_review
    if review is not None:
        if review.status == "refused":
            return _decision(
                "needs_user",
                "review_refused",
                recommendations=("AI review did not run (egress denied or adapter error).",),
                requires_user=True,
                allows_plan_continue=True,
                may_mark_complete=verification.status == VERIF_PASSED,
            )
        if review.status == "failed":
            blocking = sum(
                1 for item in review.findings if item.severity in ("error", "critical")
            )
            return _decision(
                "needs_user",
                "review_findings_blocking",
                reasons=("verification_passed", "review_findings_blocking"),
                recommendations=(
                    f"AI review reported {blocking} blocking finding(s); inspect proposals only.",
                    "Findings are not applied automatically.",
                ),
                requires_user=True,
                allows_plan_continue=True,
                may_mark_complete=False,
            )
        if review.status == "passed":
            return _decision(
                "accept",
                "review_passed",
                reasons=("execution_succeeded", "verification_passed", "review_passed"),
                may_mark_complete=verification.status == VERIF_PASSED,
            )

    if verification.status == VERIF_PASSED:
        return _decision(
            "accept",
            "verification_passed",
            reasons=("execution_succeeded", "verification_passed", "review_not_run"),
            may_mark_complete=True,
        )

    return _decision("needs_user", "task_not_runnable", requires_user=True)