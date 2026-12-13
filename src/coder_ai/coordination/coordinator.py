"""Sequential multi-task plan coordination (Phase 8.3)."""

from __future__ import annotations

import threading
from dataclasses import dataclass, replace
from typing import Any

from coder_ai.agent.dependencies import DependencyGraph, DependencyError
from coder_ai.agent.progress import PlanError, finish_if_done, transition, update_readiness
from coder_ai.agent.schema import (
    BLOCKED,
    CANCELLED,
    COMPLETED,
    FAILED,
    IN_PROGRESS,
    PLAN_APPROVED,
    READY,
    Task,
    now,
)
from coder_ai.agent.validator import validate_plan
from coder_ai.coordination.audit import (
    record_coordination_completed,
    record_coordination_started,
    record_coordination_task_skipped,
)
from coder_ai.coordination.report import CoordinationReport, TaskCoordinationEntry


@dataclass(frozen=True)
class CoordinationResult:
    """Outcome of coordinating an approved plan."""

    plan: Any
    report: CoordinationReport


def _dependencies_met(task: Task, tasks: dict[str, Task]) -> bool:
    """Return True when every dependency task is completed."""
    return all(tasks[dep].status == COMPLETED for dep in task.depends_on if dep in tasks)


def _block_dependents(plan: Any, failed_id: str, graph: DependencyGraph, reason: str) -> Any:
    """Mark direct dependents blocked after a prerequisite failure."""
    tasks = {item.id: item for item in plan.tasks}
    for dep_id in graph.dependents(failed_id):
        task = tasks.get(dep_id)
        if task is None or task.status in (COMPLETED, CANCELLED, BLOCKED):
            continue
        tasks[dep_id] = replace(
            task,
            status=BLOCKED,
            status_reason=reason,
            updated_at=now(),
        )
    return replace(plan, tasks=tuple(tasks[item.id] for item in plan.tasks))


def coordinate_plan_sequential(
    orchestrator: Any,
    *,
    provider: Any,
    model: str,
    registry: Any,
    approver: Any,
    capability: Any,
    verify: bool = True,
    allow_retry: bool = True,
    ai_review: bool = False,
    review_provider: str | None = None,
    egress_approver: Any | None = None,
    recover: bool = False,
    cancel: threading.Event | None = None,
) -> CoordinationResult:
    """Run eligible tasks in dependency order through the existing execution pipeline."""
    plan = orchestrator._active()
    if plan.status != PLAN_APPROVED:
        raise PlanError(f"The plan is {plan.status}. Approve the plan before coordinating tasks.")
    report = validate_plan(plan)
    if not report.ok:
        raise PlanError("The plan is not valid; run `coder plan validate`.")

    graph = DependencyGraph(plan.tasks)
    try:
        order = graph.order()
    except DependencyError as error:
        raise PlanError(str(error)) from error

    from coder_ai.autonomy.config import load_autonomy_settings
    from coder_ai.autonomy.levels import allows_task_execution

    if not allows_task_execution(load_autonomy_settings().level):
        raise PlanError(
            "Autonomy is suggest-only: `plan coordinate` is disabled. "
            "Use `coder autonomy set approve_plan` or higher after you approve the plan."
        )

    record_coordination_started(
        plan_id=plan.id,
        task_count=len(order),
        project_id=orchestrator.context.project_id,
    )

    entries: list[TaskCoordinationEntry] = []
    attempted = succeeded = failed = skipped = blocked = 0
    stopped_reason: str | None = None

    for task_id in order:
        plan = orchestrator._active()
        plan = update_readiness(plan)
        orchestrator._save(plan)
        task = plan.task(task_id)
        if task is None:
            continue
        tasks_map = {item.id: item for item in plan.tasks}

        if task.status == COMPLETED:
            skipped += 1
            record_coordination_task_skipped(
                plan_id=plan.id, task_id=task_id, reason="completed",
                project_id=orchestrator.context.project_id)
            entries.append(TaskCoordinationEntry(task_id, "skipped", "already completed"))
            continue

        if task.status == CANCELLED:
            skipped += 1
            record_coordination_task_skipped(
                plan_id=plan.id, task_id=task_id, reason="cancelled",
                project_id=orchestrator.context.project_id)
            entries.append(TaskCoordinationEntry(task_id, "skipped", "cancelled"))
            continue

        if not _dependencies_met(task, tasks_map):
            failed_dep = next(
                (dep for dep in task.depends_on
                 if dep in tasks_map and tasks_map[dep].status == FAILED),
                None,
            )
            reason = "dependency_failed" if failed_dep else "blocked"
            if task.status != BLOCKED:
                plan = replace(
                    plan,
                    tasks=tuple(
                        replace(t, status=BLOCKED, status_reason="dependency not satisfied",
                                updated_at=now())
                        if t.id == task_id else t
                        for t in plan.tasks
                    ),
                )
                orchestrator._save(plan)
            blocked += 1
            record_coordination_task_skipped(
                plan_id=plan.id, task_id=task_id, reason=reason,
                project_id=orchestrator.context.project_id)
            entries.append(TaskCoordinationEntry(task_id, "blocked", reason))
            if failed_dep:
                stopped_reason = f"{failed_dep} failed; dependents blocked"
                break
            continue

        if task.status not in (READY, IN_PROGRESS):
            skipped += 1
            record_coordination_task_skipped(
                plan_id=plan.id, task_id=task_id, reason="not_ready",
                project_id=orchestrator.context.project_id)
            entries.append(TaskCoordinationEntry(task_id, "skipped", f"status {task.status}"))
            continue

        attempted += 1
        result = orchestrator.run_task(
            task_id,
            provider,
            model,
            registry,
            approver,
            capability,
            recover=recover,
            cancel=cancel,
            verify=verify,
            allow_retry=allow_retry,
            ai_review=ai_review,
            review_provider=review_provider,
            egress_approver=egress_approver,
            apply_supervisor=True,
        )
        recover = False
        plan = result.plan
        task_after = plan.task(task_id)
        if task_after is None:
            break

        supervisor = task_after.supervisor

        if result.execution.status != "succeeded":
            try:
                plan = transition(plan, task_id, FAILED, reason="execution failed during coordination")
                orchestrator._save(plan)
            except PlanError:
                pass
            plan = _block_dependents(plan, task_id, graph, f"blocked because {task_id} failed")
            orchestrator._save(plan)
            failed += 1
            entries.append(TaskCoordinationEntry(task_id, "failed", "execution"))
            stopped_reason = f"{task_id} execution failed"
            break

        if supervisor is not None and supervisor.requires_user:
            stopped_reason = f"{task_id} needs user intervention ({supervisor.primary_reason})"
            entries.append(TaskCoordinationEntry(task_id, "needs_user", supervisor.primary_reason))
            break

        if task_after.status == COMPLETED:
            succeeded += 1
            entries.append(TaskCoordinationEntry(task_id, "succeeded", "completed"))
        else:
            entries.append(TaskCoordinationEntry(task_id, "incomplete", "not completed"))

        if supervisor is not None and supervisor.outcome == "halt":
            stopped_reason = f"{task_id} supervisor halt ({supervisor.primary_reason})"
            break

    plan = orchestrator._active()
    plan = finish_if_done(plan)
    orchestrator._save(plan)

    record_coordination_completed(
        plan_id=plan.id,
        attempted=attempted,
        succeeded=succeeded,
        failed=failed,
        stopped=stopped_reason is not None,
        project_id=orchestrator.context.project_id,
    )

    summary = CoordinationReport(
        attempted, succeeded, failed, skipped, blocked, stopped_reason, tuple(entries))
    return CoordinationResult(plan, summary)