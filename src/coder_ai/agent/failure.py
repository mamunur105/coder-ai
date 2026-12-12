"""Structured failure classification for task execution (Phase 7.2)."""

from __future__ import annotations

from dataclasses import dataclass

from coder_ai.agent.runner import TaskRunResult
from coder_ai.agent.schema import (
    EXEC_CANCELLED,
    EXEC_FAILED,
    EXEC_INTERRUPTED,
    EXEC_SUCCEEDED,
    VERIF_CANCELLED,
    VERIF_FAILED,
    Task,
    TaskVerification,
)
from coder_ai.tools.results import (
    STATUS_CANCELLED,
    STATUS_ERROR,
    STATUS_LIMIT,
    STATUS_REJECTED,
    STATUS_TIMEOUT,
    ToolResult,
    FAILURE_STATUSES,
)

FAILURE_CATEGORIES = frozenset({
    "provider_unavailable",
    "provider_execution_error",
    "tool_execution_error",
    "timeout",
    "task_cancelled",
    "verification_failure",
    "policy_denial",
    "invalid_plan_state",
    "interrupted_execution",
    "context_overflow",
    "unknown",
})

RETRYABLE_CATEGORIES = frozenset({
    "provider_unavailable",
    "provider_execution_error",
    "timeout",
})


@dataclass(frozen=True)
class FailureClassification:
    """One classified failure with explainable retry eligibility."""

    category: str
    retryable: bool
    reason: str

    def summary(self) -> str:
        """Return a short human-readable line without sensitive content."""
        retry = "retryable" if self.retryable else "not retryable"
        return f"{self.category} ({retry}): {self.reason}"


def _tool_failure(results: list[ToolResult]) -> FailureClassification | None:
    """Return a classification when a tool outcome caused the failure."""
    for item in reversed(results):
        if item.status == STATUS_REJECTED:
            return FailureClassification(
                "policy_denial",
                False,
                "A tool call was denied by policy or approval.",
            )
        if item.status == STATUS_TIMEOUT:
            return FailureClassification(
                "timeout",
                True,
                "A tool call timed out.",
            )
        if item.status in FAILURE_STATUSES:
            return FailureClassification(
                "tool_execution_error",
                False,
                "A tool call failed after it started.",
            )
        if item.status == STATUS_LIMIT:
            return FailureClassification(
                "tool_execution_error",
                False,
                "A tool call hit an internal limit.",
            )
        if item.status == STATUS_CANCELLED:
            return FailureClassification(
                "task_cancelled",
                False,
                "A tool call was cancelled.",
            )
    return None


def classify_execution_failure(result: TaskRunResult) -> FailureClassification:
    """Classify a finished task run using structured execution state."""
    execution = result.execution
    outcome = result.outcome

    if execution.status == EXEC_SUCCEEDED:
        return FailureClassification("unknown", False, "Run succeeded; nothing to classify.")

    if execution.status == EXEC_INTERRUPTED:
        return FailureClassification(
            "interrupted_execution",
            False,
            "Use `coder plan run --recover` before re-running.",
        )

    if execution.status == EXEC_CANCELLED:
        return FailureClassification("task_cancelled", False, "The run was cancelled.")

    results = outcome.results if outcome else []
    tool_hint = _tool_failure(results)
    if tool_hint is not None:
        if tool_hint.category == "timeout" and execution.tool_calls > 0:
            return FailureClassification("timeout", False, tool_hint.reason)
        if tool_hint.category in ("timeout", "provider_execution_error"):
            return tool_hint
        return tool_hint

    error = (result.error or execution.summary or "").lower()
    if "context" in error and "limit" in error:
        return FailureClassification("context_overflow", False, "Task context exceeded limits.")

    if outcome and outcome.stop_reason:
        reason = outcome.stop_reason.lower()
        if "cancel" in reason:
            return FailureClassification("task_cancelled", False, "The run was cancelled.")
        if "too many tool" in reason or outcome.stop_reason == "rounds":
            return FailureClassification(
                "provider_execution_error",
                False,
                "The model hit the tool-round limit.",
            )

    if outcome and outcome.error:
        text = outcome.error.lower()
        if "request failed" in text or "provider" in text:
            retryable = execution.tool_calls == 0
            return FailureClassification(
                "provider_execution_error",
                retryable,
                "The local model request failed."
                if retryable
                else "The model failed after tool calls; rollback may be needed.",
            )
        if "tool" in text:
            return FailureClassification(
                "tool_execution_error",
                False,
                "The model produced an invalid tool request.",
            )

    if execution.tool_calls > 0:
        return FailureClassification(
            "tool_execution_error",
            False,
            "The run failed after one or more tool calls.",
        )

    if execution.status == EXEC_FAILED:
        return FailureClassification(
            "provider_execution_error",
            True,
            "The run failed before any tool calls.",
        )

    return FailureClassification("unknown", False, "The failure could not be classified safely.")


def classify_verification_failure(verification: TaskVerification) -> FailureClassification:
    """Classify deterministic verification that did not pass."""
    if verification.status == VERIF_CANCELLED:
        return FailureClassification("task_cancelled", False, "Verification was cancelled.")
    if verification.status == VERIF_FAILED:
        return FailureClassification(
            "verification_failure",
            False,
            "Deterministic verification did not pass.",
        )
    return FailureClassification("unknown", False, f"Verification status is {verification.status}.")


def classify_plan_state_error(message: str) -> FailureClassification:
    """Classify a refusal before execution starts."""
    lowered = message.lower()
    if "interrupted" in lowered:
        return FailureClassification("interrupted_execution", False, message[:200])
    if "approve" in lowered or "draft" in lowered:
        return FailureClassification("invalid_plan_state", False, message[:200])
    if "routing" in lowered or "tool-call" in lowered or "model" in lowered:
        return FailureClassification("provider_unavailable", False, message[:200])
    return FailureClassification("invalid_plan_state", False, message[:200])


def apply_retry_safety(
    classification: FailureClassification,
    *,
    tool_calls: int,
) -> FailureClassification:
    """Refuse retry when non-idempotent work may have happened."""
    if not classification.retryable:
        return classification
    if classification.category in RETRYABLE_CATEGORIES and tool_calls > 0:
        return FailureClassification(
            classification.category,
            False,
            "Automatic retry is not allowed after tool calls without a new changeset.",
        )
    return classification


def classify_for_task(task: Task, result: TaskRunResult) -> FailureClassification:
    """Classify a run result in the context of the task record."""
    base = classify_execution_failure(result)
    return apply_retry_safety(base, tool_calls=result.execution.tool_calls)