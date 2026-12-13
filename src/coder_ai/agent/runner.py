"""Run one approved plan task through the tool executor (Phase 5.2, ADR-028)."""

from __future__ import annotations

import secrets
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from coder_ai import audit
from coder_ai.agent.progress import PlanError, transition
from coder_ai.agent.schema import (
    EXEC_CANCELLED,
    EXEC_FAILED,
    EXEC_INTERRUPTED,
    EXEC_RUNNING,
    EXEC_SUCCEEDED,
    PLAN_APPROVED,
    IN_PROGRESS,
    READY,
    Task,
    TaskExecution,
    Plan,
    now,
)
from coder_ai.audit import AuditEvent, Outcome, Resource, ResourceKind
from coder_ai.changesets.context import clear_task_scope, task_scope
from coder_ai.context.limits import ContextOverflow
from coder_ai.context.manager import ContextManager
from coder_ai.tools.capability import Capability
from coder_ai.tools.executor import ToolExecutor, TurnLimits, TurnState
from coder_ai.tools.permissions import Approver
from coder_ai.tools.registry import ToolRegistry
from coder_ai.tools.session import SYSTEM_PROMPT as TOOL_SYSTEM_PROMPT, ToolSession
from coder_ai.tools.session import TurnOutcome
from coder_ai.untrusted import UNTRUSTED_DATA_RULES

TASK_SYSTEM_PROMPT = (
    "You are CODER AI executing one approved plan task. Use the provided tools to make "
    "progress toward the task objective only. Each protected tool needs a separate human "
    "approval. Do not work on other tasks. Paths are relative to the project folder.\n\n"
    + UNTRUSTED_DATA_RULES
)
_COMPONENT = audit.actor("task_runner")


@dataclass(frozen=True)
class TaskRunResult:
    """How a task run ended."""

    plan: Plan
    task_id: str
    outcome: TurnOutcome | None
    execution: TaskExecution
    error: str | None = None
    verification: Any | None = None
    failure_classification: Any | None = None
    retry_rounds: int = 0
    ai_review: Any | None = None
    supervisor_decision: Any | None = None


def heal_interrupted_executions(plan: Plan) -> Plan:
    """Mark stale running executions as interrupted."""
    from coder_ai.agent.schema import EXEC_RUNNING as RUNNING

    updated = []
    changed = False
    for task in plan.tasks:
        if task.execution is not None and task.execution.status == RUNNING:
            changed = True
            execution = replace(
                task.execution,
                status=EXEC_INTERRUPTED,
                ended_at=now(),
                summary="The previous run stopped unexpectedly. Use `coder plan run --recover "
                        f"{task.id}` before trying again.")
            updated.append(replace(task, execution=execution))
        else:
            updated.append(task)
    if not changed:
        return plan
    from coder_ai.agent.progress import record

    return record(replace(plan, tasks=tuple(updated)), "execution",
                  "Marked interrupted task runs after restart")


def _task_prompt(task: Task) -> str:
    lines = [
        f"Task {task.id}: {task.title}",
        f"Objective: {task.objective}",
        f"Description: {task.description}",
    ]
    if task.acceptance_criteria:
        lines.append("Acceptance criteria:")
        lines.extend(f"- {item}" for item in task.acceptance_criteria)
    if task.constraints:
        lines.append("Constraints:")
        lines.extend(f"- {item}" for item in task.constraints)
    if task.verification:
        lines.append(f"Planned verification (CODER AI runs this after tools): {task.verification}")
    if task.files:
        lines.append("Files in scope:")
        lines.extend(f"- {ref.describe()}" for ref in task.files)
    lines.append("Carry out this task using tools when needed, then summarize what you did.")
    return "\n".join(lines)


def _validate_run(plan: Plan, task: Task, *, recover: bool) -> None:
    from coder_ai.agent.recovery import validate_recover_request

    if plan.status != PLAN_APPROVED:
        raise PlanError(f"The plan is {plan.status}. Approve the plan before running a task.")
    if task.status not in (READY, IN_PROGRESS):
        raise PlanError(f"{task.id} is {task.status.replace('_', ' ')} and cannot be run.")
    if task.execution is not None and task.execution.status == EXEC_RUNNING:
        raise PlanError(f"{task.id} already has a run in progress.")
    validate_recover_request(task, recover=recover)


def run_task(
    plan: Plan,
    task_id: str,
    context: ContextManager,
    provider: Any,
    model: str,
    registry: ToolRegistry,
    approver: Approver,
    capability: Capability,
    *,
    limits: TurnLimits | None = None,
    cancel: threading.Event | None = None,
    recover: bool = False,
    on_event: Callable[[str], None] | None = None,
    lock_root: Any | None = None,
) -> TaskRunResult:
    """Execute one task with tools; returns an updated plan (caller must save)."""
    from coder_ai.agent.recovery import ExecutionLock, ExecutionLockError, clear_interrupted_execution
    from coder_ai.agent.regression import archive_verification_before_new_run
    from coder_ai.autonomy.context import task_execution_context

    task = plan.task(task_id)
    if task is None:
        raise PlanError(f"No task {task_id.upper()} in this plan")
    if plan.status != PLAN_APPROVED:
        raise PlanError(f"The plan is {plan.status}. Approve the plan before running a task.")
    if not capability.enabled or capability.model != model:
        raise PlanError("The active model has not passed the tool-call test, so tasks cannot "
                        "be executed. Choose a tool-capable model.")
    if recover:
        task = clear_interrupted_execution(task)
        plan = _set_task(plan, task)
    _validate_run(plan, task, recover=recover)
    if task.status == READY:
        plan = transition(plan, task.id, IN_PROGRESS)
        task = plan.task(task.id) or task

    task = archive_verification_before_new_run(task)
    plan = _set_task(plan, task)

    lock = None
    if lock_root is not None:
        from coder_ai.agent.recovery import execution_lock_path

        lock = ExecutionLock(execution_lock_path(lock_root, plan.id, task.id))
        try:
            lock.acquire()
        except ExecutionLockError as error:
            raise PlanError(str(error)) from error

    run_id = secrets.token_hex(6)
    changeset_id = f"task-{task.id.lower()}-{run_id}"
    started = now()
    execution = TaskExecution(
        run_id, changeset_id, started, None, EXEC_RUNNING, 0, "Running…")
    plan = _set_task(plan, replace(task, execution=execution))
    token_scope = task_scope(plan.id, task.id, run_id)
    try:
        with task_execution_context(plan_approved=plan.status == PLAN_APPROVED):
            with audit.correlation(changeset_id):
                outcome, turn_error = _run_turn(
                    task, context, provider, model, registry, approver, limits, cancel, on_event)
    finally:
        clear_task_scope(token_scope)
        if lock is not None:
            lock.release()

    ended = now()
    tool_calls = len(outcome.results) if outcome else 0
    if turn_error:
        status = EXEC_CANCELLED if (cancel and cancel.is_set()) or (
            outcome and outcome.stop_reason == "cancelled") else EXEC_FAILED
        summary = turn_error[:500]
    elif outcome and outcome.final_text:
        status = EXEC_SUCCEEDED
        summary = outcome.final_text.strip()[:500] or "Finished without a summary."
    else:
        status = EXEC_FAILED
        summary = outcome.error if outcome and outcome.error else "Run failed."

    finished = replace(execution, ended_at=ended, status=status, tool_calls=tool_calls,
                         summary=summary)
    task = plan.task(task.id)
    assert task is not None
    plan = _set_task(plan, replace(task, execution=finished))
    from coder_ai.agent.progress import record

    plan = record(plan, "execution", f"{task.id} run {status} ({tool_calls} tool calls)")
    audit_outcome = (Outcome.SUCCEEDED if status == EXEC_SUCCEEDED else Outcome.CANCELLED
                     if status == EXEC_CANCELLED else Outcome.FAILED)
    audit.get_journal().record(AuditEvent(
        "task.executed", audit_outcome,
        _COMPONENT,
        resource=Resource(ResourceKind.PLAN, audit.identifier(plan.id)),
        project_id=audit.project_ref(context.project_id),
        metadata={"task": task.id, "tool_calls": tool_calls, "changeset_id": changeset_id},
    ))
    return TaskRunResult(plan, task.id, outcome, finished, turn_error)


def _run_turn(
    task: Task,
    context: ContextManager,
    provider: Any,
    model: str,
    registry: ToolRegistry,
    approver: Approver,
    limits: TurnLimits | None,
    cancel: threading.Event | None,
    on_event: Callable[[str], None] | None,
) -> tuple[TurnOutcome | None, str | None]:
    prompt = _task_prompt(task)
    try:
        built = context.prepare_for_task(task, provider, model, prompt)
    except ContextOverflow as error:
        return None, str(error)

    executor = ToolExecutor(registry, approver)
    try:
        session = ToolSession(provider, model, registry, executor, limits or TurnLimits())
        state = TurnState(session.limits)
        if cancel is not None:
            state.cancel = cancel

        def _notify(event) -> None:
            if on_event is not None:
                on_event(event.text)

        outcome = session.run_turn(
            prompt, _notify, state, built.context_text, built.history)
    finally:
        executor.close()

    error = outcome.error
    if outcome.stop_reason == "cancelled":
        error = error or "Cancelled."
    return outcome, error


def _set_task(plan: Plan, task: Task) -> Plan:
    return replace(plan, tasks=tuple(task if item.id == task.id else item for item in plan.tasks))