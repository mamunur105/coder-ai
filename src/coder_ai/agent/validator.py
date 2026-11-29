"""Deterministic plan checks; a plan with errors can never be approved."""

import re
from dataclasses import dataclass
from typing import Any

from coder_ai.agent.dependencies import DependencyGraph
from coder_ai.agent.schema import (
    COMPLETED,
    IN_PROGRESS,
    SOURCE_MODEL,
    TASK_ID,
    UNKNOWN,
    Plan,
    Task,
)

MAX_TASKS = 12
MIN_TEXT_CHARS = 3


@dataclass(frozen=True)
class ValidationReport:
    """Errors block approval; warnings are shown with the plan."""

    errors: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        """Return True if there are no errors."""
        return not self.errors

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible dictionary."""
        return {"valid": self.ok, "errors": list(self.errors), "warnings": list(self.warnings)}


def _meaningful(text: str) -> bool:
    """Return True for text with real content (not empty or 'unknown')."""
    cleaned = text.strip()
    return len(cleaned) >= MIN_TEXT_CHARS and cleaned.lower() != UNKNOWN


def _normal(text: str) -> str:
    """Return text lowercased with punctuation and extra spaces removed, for comparison."""
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", text.lower()).split())


def _task_errors(task: Task, plan: Plan) -> list[str]:
    """Return the problems with one task's own fields."""
    errors = []
    if not TASK_ID.match(task.id):
        errors.append(f"Task ID {task.id!r} is not valid (expected T1, T2, ...)")
    if task.plan_id != plan.id:
        errors.append(f"{task.id} belongs to another plan")
    for name in ("title", "description", "objective", "verification"):
        if not _meaningful(getattr(task, name)):
            errors.append(f"{task.id} has no meaningful {name}")
    if not any(_meaningful(item) for item in task.acceptance_criteria):
        errors.append(f"{task.id} has no acceptance criteria")
    return errors


def validate_plan(plan: Plan) -> ValidationReport:
    """Check the plan's schema, tasks, dependencies, states and open questions."""
    errors: list[str] = []
    warnings: list[str] = []
    if plan.planning_error:
        errors.append(f"Planning did not finish: {plan.planning_error}")
    if not plan.tasks:
        errors.append("The plan has no tasks")
    if len(plan.tasks) > MAX_TASKS:
        errors.append(f"The plan has {len(plan.tasks)} tasks; at most {MAX_TASKS} are allowed")
    seen: set[str] = set()
    for task in plan.tasks:
        if task.id in seen:
            errors.append(f"Task ID {task.id} is used more than once")
        seen.add(task.id)
        errors.extend(_task_errors(task, plan))

    graph = DependencyGraph(plan.tasks)
    errors += [f"{task} depends on {dep}, which does not exist" for task, dep in graph.missing()]
    errors += [f"{task} depends on itself" for task in graph.self_dependencies()]
    cycle = graph.find_cycle()
    if cycle:
        errors.append("Circular dependency: " + " -> ".join(cycle))

    active = [task for task in plan.tasks if task.status not in (COMPLETED,)]
    for kind, key in (("title", "title"), ("objective", "objective")):
        groups: dict[str, list[str]] = {}
        for task in active:
            text = _normal(getattr(task, key))
            if text:
                groups.setdefault(text, []).append(task.id)
        for ids in groups.values():
            if len(ids) > 1:
                errors.append(f"Tasks {', '.join(ids)} have the same {kind}; remove or merge duplicates")

    tasks = {task.id: task for task in plan.tasks}
    for task in plan.tasks:
        if task.status in (IN_PROGRESS, COMPLETED):
            unmet = [dep for dep in task.depends_on if dep in tasks and tasks[dep].status != COMPLETED]
            if unmet:
                errors.append(f"{task.id} is {task.status.replace('_', ' ')} but depends on "
                              f"unfinished {', '.join(unmet)}")
    running = [task.id for task in plan.tasks if task.status == IN_PROGRESS]
    if len(running) > 1:
        errors.append(f"Only one task can be in progress at a time ({', '.join(running)} are)")

    for question in plan.blocking_questions:
        errors.append(f"Question {question.number} needs your answer: {question.text}")
    for question in plan.open_questions:
        if not question.blocking:
            warnings.append(f"Unanswered question {question.number}: {question.text}")
    model_assumptions = [item for item in plan.assumptions if item.source == SOURCE_MODEL]
    if model_assumptions:
        warnings.append(f"{len(model_assumptions)} assumption(s) made by the model are not "
                        "confirmed; check them before approving")
    for task in plan.tasks:
        if task.complexity == "large" and task.status not in (COMPLETED,):
            warnings.append(f"{task.id} is large; consider splitting it")
    if plan.analysis.risks:
        warnings.append(f"{len(plan.analysis.risks)} risk(s) identified")
    if plan.stale:
        warnings.append(f"Plan may be out of date: {plan.stale}")
    return ValidationReport(tuple(errors), tuple(warnings))
