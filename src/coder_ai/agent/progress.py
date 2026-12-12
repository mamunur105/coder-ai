"""Task state transitions and progress. Only you change task states; nothing is executed."""

from dataclasses import dataclass, replace
from typing import Any

from coder_ai.agent.dependencies import DependencyError, DependencyGraph
from coder_ai.agent.schema import (
    BLOCKED,
    CANCELLED,
    COMPLETED,
    FAILED,
    IN_PROGRESS,
    PENDING,
    PLAN_APPROVED,
    PLAN_COMPLETED,
    READY,
    SOURCE_USER,
    TASK_STATUSES,
    VERIF_PASSED,
    Completion,
    Event,
    Plan,
    Task,
    now,
)

MAX_HISTORY = 300

# Allowed changes of a task's status. Completed and cancelled are final.
TRANSITIONS: dict[str, frozenset[str]] = {
    PENDING: frozenset({READY, BLOCKED, CANCELLED}),
    READY: frozenset({IN_PROGRESS, COMPLETED, PENDING, BLOCKED, CANCELLED}),
    IN_PROGRESS: frozenset({COMPLETED, FAILED, BLOCKED, READY, CANCELLED}),
    BLOCKED: frozenset({PENDING, READY, CANCELLED}),
    FAILED: frozenset({READY, PENDING, CANCELLED}),
    COMPLETED: frozenset(),
    CANCELLED: frozenset(),
}


class PlanError(Exception):
    """A planning action that is not allowed, with a message for the user."""


class TransitionError(PlanError):
    """Raised for a task status change that is not allowed."""


def require_verification_or_override(task: Task, *, override: bool) -> None:
    """Refuse marking a task done without passed verification unless override is set."""
    if override:
        return
    record = task.verification_record
    if record is None or record.status != VERIF_PASSED:
        state = "not run" if record is None else record.status.replace("_", " ")
        raise TransitionError(
            f"{task.id} cannot be marked done: verification is {state}. "
            f"Run `coder plan verify {task.id}` or use --override-verification after you "
            "checked manually.")


def record(plan: Plan, kind: str, detail: str) -> Plan:
    """Return the plan with one history event added."""
    stamp = now()
    history = (*plan.history, Event(stamp, kind, detail, plan.revision))[-MAX_HISTORY:]
    return replace(plan, history=history, updated_at=stamp)


def _set(plan: Plan, task: Task, **changes: Any) -> Plan:
    """Return the plan with one task replaced by an updated copy."""
    updated = replace(task, updated_at=now(), **changes)
    return replace(plan, tasks=tuple(updated if item.id == task.id else item for item in plan.tasks))


def update_readiness(plan: Plan) -> Plan:
    """Mark tasks ready when every dependency is completed, and pending or blocked otherwise.

    Tasks a person blocked, started, finished or cancelled are left alone, except that a
    task waiting on a cancelled dependency becomes blocked so it is not silently stuck.
    """
    tasks = {task.id: task for task in plan.tasks}
    for task in plan.tasks:
        current = tasks[task.id]
        deps = [tasks[dep] for dep in current.depends_on if dep in tasks]
        if current.status not in (PENDING, READY):
            continue
        cancelled = [dep.id for dep in deps if dep.status == CANCELLED]
        if cancelled:
            tasks[task.id] = replace(current, status=BLOCKED, updated_at=now(),
                                     status_reason=f"depends on cancelled {', '.join(cancelled)}")
        elif all(dep.status == COMPLETED for dep in deps):
            if current.status != READY:
                tasks[task.id] = replace(current, status=READY, status_reason=None, updated_at=now())
        elif current.status != PENDING:
            tasks[task.id] = replace(current, status=PENDING, status_reason=None, updated_at=now())
    return replace(plan, tasks=tuple(tasks[task.id] for task in plan.tasks))


def _require_approved(plan: Plan) -> None:
    """Refuse task changes until the plan is approved."""
    if plan.status != PLAN_APPROVED:
        raise TransitionError(f"The plan is {plan.status}. Task status can only change after you "
                              "approve the plan.")


def transition(plan: Plan, task_id: str, status: str, reason: str | None = None,
               note: str = "", *, completed_by: str = SOURCE_USER,
               override_verification: bool = False) -> Plan:
    """Return the plan with one task moved to a new status, if that change is allowed."""
    _require_approved(plan)
    if status not in TASK_STATUSES:
        raise TransitionError(f"Unknown status {status!r}")
    task = plan.task(task_id)
    if task is None:
        raise TransitionError(f"No task {task_id.upper()} in this plan")
    tasks = {item.id: item for item in plan.tasks}
    if status in (IN_PROGRESS, COMPLETED, READY) and task.status not in (COMPLETED, CANCELLED):
        unmet = [dep for dep in task.depends_on if dep in tasks and tasks[dep].status != COMPLETED]
        if unmet:
            raise TransitionError(f"{task.id} depends on {', '.join(unmet)}, which "
                                  f"{'is' if len(unmet) == 1 else 'are'} not completed")
    if status not in TRANSITIONS[task.status]:
        raise TransitionError(f"{task.id} is {task.status.replace('_', ' ')} and cannot become "
                              f"{status.replace('_', ' ')}")
    if status == IN_PROGRESS:
        running = [item.id for item in plan.tasks if item.status == IN_PROGRESS]
        if running:
            raise TransitionError(f"{running[0]} is already in progress; finish, block or pause it "
                                  "first (tasks are done one at a time)")
    if status in (BLOCKED, FAILED) and not (reason or "").strip():
        raise TransitionError(f"Say why {task.id} is {status}")
    if status == COMPLETED:
        require_verification_or_override(task, override=override_verification)
        completion = Completion(now(), completed_by, note.strip())
    else:
        completion = None
    plan = _set(plan, task, status=status, status_reason=(reason or "").strip() or None,
                completion=completion)
    detail = f"{task.id} {task.status} -> {status}" + (f": {reason or note}" if reason or note else "")
    plan = record(plan, "task", detail)
    plan = update_readiness(plan)
    return finish_if_done(plan)


def finish_if_done(plan: Plan) -> Plan:
    """Mark an approved plan completed once every task is completed or cancelled."""
    if plan.status != PLAN_APPROVED or not plan.tasks:
        return plan
    statuses = {task.status for task in plan.tasks}
    if statuses <= {COMPLETED, CANCELLED} and COMPLETED in statuses:
        plan = replace(plan, status=PLAN_COMPLETED)
        return record(plan, "plan", "All tasks are completed or cancelled (as marked by you)")
    return plan


def execution_order(plan: Plan) -> list[str]:
    """Return the task order, or an empty list if the dependencies are invalid."""
    try:
        return DependencyGraph(plan.tasks).order()
    except DependencyError:
        return []


def next_task(plan: Plan) -> Task | None:
    """Return the task to work on next: the one in progress, else the first ready one."""
    running = next((task for task in plan.tasks if task.status == IN_PROGRESS), None)
    if running is not None:
        return running
    if plan.status != PLAN_APPROVED:
        return None
    for task_id in execution_order(plan):
        task = plan.task(task_id)
        if task is not None and task.status == READY:
            return task
    return None


@dataclass(frozen=True)
class Progress:
    """Task counts for one plan."""

    total: int
    counts: dict[str, int]
    next_task: str | None

    @property
    def done(self) -> int:
        """Return how many tasks you marked completed."""
        return self.counts.get(COMPLETED, 0)

    @property
    def percent(self) -> int:
        """Return the share of non-cancelled tasks marked completed."""
        active = self.total - self.counts.get(CANCELLED, 0)
        return round(100 * self.done / active) if active else 0

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible dictionary."""
        return {"total": self.total, "counts": dict(self.counts), "completed": self.done,
                "percent_completed": self.percent, "next_task": self.next_task}


def progress(plan: Plan) -> Progress:
    """Return the plan's task counts and next task."""
    counts = {status: 0 for status in TASK_STATUSES}
    for task in plan.tasks:
        counts[task.status] += 1
    following = next_task(plan)
    return Progress(len(plan.tasks), counts, following.id if following else None)
