"""Bounded retry policy for local task execution (Phase 7.2)."""

from __future__ import annotations

from dataclasses import dataclass, replace

from coder_ai.agent.failure import FailureClassification, RETRYABLE_CATEGORIES
from coder_ai.agent.schema import (
    EXEC_FAILED,
    EXEC_INTERRUPTED,
    EXEC_RUNNING,
    Task,
    TaskFailureRecord,
    TaskRetryState,
    now,
    Plan,
)

# Documented limit: one initial attempt plus this many automatic retries for safe failures.
MAX_AUTOMATIC_RETRIES = 2


@dataclass(frozen=True)
class RetryDecision:
    """Whether a failed run may be retried automatically."""

    action: str
    reason: str
    attempt: int

    def summary(self) -> str:
        """Return a short explanation."""
        return f"{self.action}: {self.reason} (attempt {self.attempt})."


_RETRY_MESSAGES = {
    "retries_disabled": "Retries disabled for this invocation.",
    "not_eligible": "Failure is not eligible for automatic retry.",
    "retry_limit": f"Automatic retry limit ({MAX_AUTOMATIC_RETRIES}) reached.",
    "safe_local_retry": "Safe local retry allowed.",
}


def _retry_state(task: Task) -> TaskRetryState:
    return task.retry_state or TaskRetryState(0, None, None)


def decide_automatic_retry(
    classification: FailureClassification,
    task: Task,
    *,
    allow_retry: bool,
) -> RetryDecision:
    """Return retry or stop for one classified execution failure."""
    state = _retry_state(task)
    attempt = state.retries_used + 1
    if not allow_retry:
        return RetryDecision("stop", "retries_disabled", attempt)
    if classification.category not in RETRYABLE_CATEGORIES or not classification.retryable:
        return RetryDecision("stop", "not_eligible", attempt)
    if state.retries_used >= MAX_AUTOMATIC_RETRIES:
        return RetryDecision("stop", "retry_limit", attempt)
    return RetryDecision("retry", "safe_local_retry", attempt)


def retry_decision_message(decision: RetryDecision) -> str:
    """Return the human-readable reason for a retry decision."""
    return _RETRY_MESSAGES.get(decision.reason, decision.reason)


def plan_after_failure(
    plan: Plan,
    task_id: str,
    classification: FailureClassification,
    *,
    incremented_retry: bool,
) -> Plan:
    """Append failure history and optional retry counter on the task."""
    task = plan.task(task_id)
    if task is None:
        return plan
    record = TaskFailureRecord(
        now(),
        classification.category,
        classification.retryable,
        task.execution.run_id if task.execution else "unknown",
    )
    history = task.failure_history + (record,)
    state = _retry_state(task)
    if incremented_retry:
        state = TaskRetryState(
            state.retries_used + 1,
            classification.category,
            record.at,
        )
    updated = replace(
        task,
        failure_history=history[-20:],
        retry_state=state,
    )
    return replace(plan, tasks=tuple(
        updated if item.id == task.id else item for item in plan.tasks))


def clear_execution_for_retry(plan: Plan, task_id: str) -> Plan:
    """Remove a failed execution record so run_task validation allows another attempt."""
    task = plan.task(task_id)
    if task is None or task.execution is None:
        return plan
    if task.execution.status in (EXEC_RUNNING, EXEC_INTERRUPTED):
        return plan
    if task.execution.status != EXEC_FAILED:
        return plan
    updated = replace(task, execution=None)
    return replace(plan, tasks=tuple(
        updated if item.id == task.id else item for item in plan.tasks))