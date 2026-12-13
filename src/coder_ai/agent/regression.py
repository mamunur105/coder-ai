"""Regression verification: tie results to executions and preserve history (Phase 9.1)."""

from __future__ import annotations

from dataclasses import replace

from coder_ai.agent.schema import (
    EXEC_SUCCEEDED,
    VERIF_PASSED,
    Plan,
    Task,
    TaskVerification,
    now,
)

MAX_VERIFICATION_HISTORY = 20


def verification_applies_to_execution(task: Task) -> bool:
    """Return True when the current verification record matches the latest successful run."""
    execution = task.execution
    record = task.verification_record
    if execution is None or execution.status != EXEC_SUCCEEDED:
        return False
    if record is None:
        return False
    if not record.for_run_id:
        return False
    return record.for_run_id == execution.run_id


def verification_summary(record: TaskVerification) -> str:
    """Short description of what was checked (not comprehensive regression)."""
    if not record.checks:
        return "No allowlisted commands were executed."
    names = ", ".join(sorted({item.command_id for item in record.checks}))
    return f"Allowlisted checks only ({names}); not full project regression."


def archive_verification_before_new_run(task: Task) -> Task:
    """Move the current verification into history when starting a new execution."""
    record = task.verification_record
    if record is None:
        return task
    history = (*task.verification_history, record)[-MAX_VERIFICATION_HISTORY:]
    return replace(task, verification_record=None, verification_history=history)


def stamp_verification_run_id(task: Task, verification: TaskVerification) -> TaskVerification:
    """Attach the execution run id to a new verification record."""
    execution = task.execution
    run_id = execution.run_id if execution is not None else ""
    return replace(verification, for_run_id=run_id)


def invalidate_stale_verification_on_load(task: Task) -> Task:
    """Clear verification that no longer matches execution (after external edits)."""
    if verification_applies_to_execution(task):
        return task
    record = task.verification_record
    if record is None:
        return task
    history = (*task.verification_history, record)[-MAX_VERIFICATION_HISTORY:]
    return replace(task, verification_record=None, verification_history=history)


def heal_stale_verifications(plan: Plan) -> Plan:
    """Invalidate verification records that do not apply to current execution."""
    updated = tuple(invalidate_stale_verification_on_load(task) for task in plan.tasks)
    if updated == plan.tasks:
        return plan
    from coder_ai.agent.progress import record

    return record(replace(plan, tasks=updated), "verification", "Cleared stale verification records")


def gate_completion_verification(task: Task) -> None:
    """Refuse completion when required verification failed or is stale."""
    from coder_ai.agent.progress import TransitionError

    record = task.verification_record
    if record is None:
        raise TransitionError(
            f"{task.id} cannot be marked done: verification was not run for the current execution."
        )
    if not verification_applies_to_execution(task):
        raise TransitionError(
            f"{task.id} cannot be marked done: verification is stale after a new execution. "
            f"Run `coder plan verify {task.id}` again."
        )
    if record.status != VERIF_PASSED:
        state = record.status.replace("_", " ")
        raise TransitionError(
            f"{task.id} cannot be marked done: verification is {state}."
        )


def audit_regression_snapshot(
    plan: Plan,
    task: Task,
    verification: TaskVerification,
) -> None:
    """Record verification linkage without command output."""
    from coder_ai import audit
    from coder_ai.audit import AuditEvent, Outcome, Resource, ResourceKind

    passed = sum(1 for c in verification.checks if c.passed)
    audit.get_journal().record(
        AuditEvent(
            "task.regression.recorded",
            Outcome.SUCCEEDED if verification.status == VERIF_PASSED else Outcome.FAILED,
            audit.actor("task_verifier"),
            resource=Resource(ResourceKind.PLAN, audit.identifier(plan.id)),
            project_id=audit.project_ref(plan.project_id),
            metadata={
                "task": task.id,
                "for_run_id": verification.for_run_id or "unknown",
                "checks": len(verification.checks),
                "passed": passed,
                "history_size": len(task.verification_history),
            },
        )
    )