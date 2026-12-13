"""Concise user-facing summaries for task runs in the terminal UI."""

from __future__ import annotations

from typing import Any

from coder_ai.agent.schema import VERIF_FAILED, VERIF_PASSED, VERIF_UNAVAILABLE
from coder_ai.models.report import clean_lines


def task_run_intro(task_id: str, *, recover: bool) -> str:
    """Return a one-line start message for a plan task run."""
    suffix = " (recovering interrupted run)" if recover else ""
    return f"Task {task_id}: starting tool execution{suffix}. Approve each protected step when asked."


def summarize_task_run_result(result: Any) -> list[str]:
    """Return short lines describing a TaskRunResult without secrets or file bodies."""
    lines = [
        f"Task {result.task_id}: execution {result.execution.status} "
        f"({result.execution.tool_calls} tool call(s)).",
    ]
    if result.execution.summary:
        summary = result.execution.summary.strip()
        if summary:
            lines.append(f"Summary: {summary[:400]}" + ("…" if len(summary) > 400 else ""))
    if result.retry_rounds:
        lines.append(f"Automatic retries used: {result.retry_rounds}.")
    if result.failure_classification is not None:
        lines.append(result.failure_classification.summary())
    verification = result.verification
    if verification is not None:
        lines.append(format_verification(verification))
    review = result.ai_review
    if review is not None:
        lines.append(
            f"AI review ({review.provider_id}): {review.status} — {review.summary[:300]}"
        )
        if review.findings:
            lines.append(f"  Findings: {len(review.findings)} (proposals only; not applied).")
    supervisor = result.supervisor_decision
    if supervisor is not None:
        lines.append(f"Supervisor: {supervisor.outcome} — {supervisor.summary()}")
        if supervisor.requires_user:
            lines.append("  User intervention is required before treating this task as done.")
    if result.error:
        lines.append(f"Note: {result.error}")
    task = result.plan.task(result.task_id)
    if task is not None:
        lines.append(f"Task status: {task.status.replace('_', ' ')}.")
    return [clean_lines(line) for line in lines]


def format_verification(verification: Any) -> str:
    """Describe deterministic verification outcome."""
    status = verification.status
    if status == VERIF_PASSED:
        return f"Verification: passed — {verification.summary}"
    if status == VERIF_FAILED:
        return f"Verification: failed — {verification.summary}"
    if status == VERIF_UNAVAILABLE:
        return f"Verification: unavailable — {verification.summary}"
    return f"Verification: {status.replace('_', ' ')} — {verification.summary}"


def coordination_summary(report: Any) -> str:
    """Return a short coordination report for the conversation log."""
    return clean_lines(report.summary())