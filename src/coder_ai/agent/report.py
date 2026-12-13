"""Readable and JSON views of plans. Planned work is never reported as done."""

from typing import Any

from coder_ai.agent.dependencies import DependencyError, DependencyGraph
from coder_ai.agent.progress import execution_order, next_task, progress
from coder_ai.agent.replanner import PlanChanges
from coder_ai.agent.schema import (
    BLOCKED,
    CANCELLED,
    COMPLETED,
    FAILED,
    IN_PROGRESS,
    PENDING,
    PLAN_DRAFT,
    READY,
    Plan,
    Task,
)
from coder_ai.agent.validator import validate_plan

NOT_VERIFIED = ("Task states are set by you unless verification passed and CODER AI marked a "
                "task completed. See verified_by_coder_ai in JSON output.")
STATUS_LABELS = {PENDING: "pending", READY: "ready", IN_PROGRESS: "in progress",
                 BLOCKED: "blocked", COMPLETED: "completed (marked by you)", FAILED: "failed",
                 CANCELLED: "cancelled"}


def _status(plan: Plan) -> str:
    """Return the plan status with what it is waiting for."""
    if plan.planning_error:
        return f"{plan.status} (planning failed)"
    if plan.status == PLAN_DRAFT:
        if plan.blocking_questions:
            return f"draft, waiting for {len(plan.blocking_questions)} answer(s)"
        return "draft, waiting for your approval"
    return plan.status


def status_line(plan: Plan | None) -> str:
    """Return one line for the terminal UI."""
    from coder_ai.autonomy.config import load_autonomy_settings

    autonomy = load_autonomy_settings().level
    if plan is None:
        return f"Plan: none (/plan create REQUEST) · Autonomy: {autonomy}"
    counts = progress(plan)
    parts = [f"Plan: {plan.summary[:60]}", _status(plan),
             f"{counts.done}/{counts.total - counts.counts[CANCELLED]} done",
             f"autonomy: {autonomy}"]
    for status in (BLOCKED, FAILED):
        if counts.counts[status]:
            parts.append(f"{counts.counts[status]} {status}")
    following = next_task(plan)
    if following is not None:
        parts.append(f"next: {following.id} {following.title[:40]}")
    return " · ".join(parts)


def format_task(task: Task, detail: bool = True) -> str:
    """Return one task, briefly or with every field."""
    deps = f" after {', '.join(task.depends_on)}" if task.depends_on else ""
    head = f"{task.id} [{STATUS_LABELS[task.status]}] {task.title} ({task.priority} priority, " \
           f"{task.complexity}){deps}"
    if task.status_reason:
        head += f" — {task.status_reason}"
    if not detail:
        return head
    lines = [head, f"    Objective: {task.objective}", f"    {task.description}"]
    for label, values in (("Acceptance", task.acceptance_criteria),
                          ("Needs", task.required_information), ("Constraints", task.constraints)):
        lines += [f"    {label}: {value}" for value in values]
    lines.append(f"    Verify: {task.verification}")
    if task.files:
        lines.append("    Files: " + ", ".join(ref.describe() for ref in task.files))
    if task.completion is not None:
        note = f": {task.completion.note}" if task.completion.note else ""
        lines.append(f"    Marked done by you at {task.completion.at}{note}")
    return "\n".join(lines)


def _graph_lines(plan: Plan) -> list[str]:
    """Return the execution order and independent groups."""
    try:
        graph = DependencyGraph(plan.tasks)
        order = graph.order()
        groups = [group for group in graph.levels() if len(group) > 1]
    except DependencyError as error:
        return [f"Order:        cannot be determined ({error})"]
    lines = [f"Order:        {' -> '.join(order)}"]
    if groups:
        lines.append("Independent:  " + "; ".join(", ".join(group) for group in groups)
                     + " (no dependency between them; still done one at a time)")
    return lines


def format_plan(plan: Plan, detail: bool = True) -> str:
    """Return the whole plan for review."""
    lines = [f"Plan {plan.id} (revision {plan.revision}) — {_status(plan)}",
             f"Request:      {plan.request}", f"Summary:      {plan.summary}"]
    if plan.planning_error:
        lines.append(f"Problem:      {plan.planning_error}")
    analysis = plan.analysis
    for label, value in (("Goal", analysis.goal), ("Outcome", analysis.expected_outcome),
                         ("Scope", analysis.scope)):
        if plan.tasks or value != "unknown":
            lines.append(f"{label + ':':<14}{value}")
    for label, values in (("Project", analysis.project_facts), ("Requirement", plan.requirements),
                          ("Constraint", plan.constraints), ("Assumption", plan.assumptions)):
        lines += [f"{label + ':':<14}{item.describe()}" for item in values]
    lines += [f"Risk:         {risk}" for risk in analysis.risks]
    for question in plan.questions:
        state = f"answered: {question.answer}" if question.answer is not None else \
            ("needs your answer" if question.blocking else "optional")
        lines.append(f"Question {question.number}:   {question.text} ({state})")
    if plan.tasks:
        lines.append("")
        lines.append(f"Tasks ({len(plan.tasks)}):")
        lines += [format_task(task, detail) for task in plan.tasks]
        lines.append("")
        lines += _graph_lines(plan)
        lines.append(f"Verification: {analysis.verification_strategy}")
    report = validate_plan(plan)
    lines += [f"Error:        {error}" for error in report.errors]
    lines += [f"Warning:      {warning}" for warning in report.warnings]
    if plan.status == PLAN_DRAFT:
        lines.append("Nothing is approved until you approve it (plan approve).")
    return "\n".join(lines)


def format_status(plan: Plan) -> str:
    """Return the progress report: counts, open questions, dependencies and the next task."""
    counts = progress(plan)
    report = validate_plan(plan)
    lines = [f"Request:      {plan.request}", f"Plan:         {plan.summary} ({_status(plan)}, "
             f"revision {plan.revision})",
             f"Tasks:        {counts.total} total, {counts.done} completed, "
             f"{counts.counts[PENDING] + counts.counts[READY]} pending, "
             f"{counts.counts[IN_PROGRESS]} in progress, {counts.counts[BLOCKED]} blocked, "
             f"{counts.counts[FAILED]} failed, {counts.counts[CANCELLED]} cancelled"]
    for task in plan.tasks:
        lines.append("  " + format_task(task, detail=False))
    lines += _graph_lines(plan)
    lines += [f"Assumption:   {item.text}" for item in plan.assumptions]
    lines += [f"Question {q.number}:   {q.text}" for q in plan.open_questions]
    lines.append(f"Verification: {plan.analysis.verification_strategy}")
    lines += [f"Error:        {error}" for error in report.errors]
    following = next_task(plan)
    if following is not None:
        lines.append(f"Next:         {following.id} {following.title}")
    elif plan.status == PLAN_DRAFT:
        lines.append("Next:         review the plan, then approve it, request changes or reject it")
    lines.append(NOT_VERIFIED)
    return "\n".join(lines)


def format_list(plans: list[Plan], active_id: str | None) -> str:
    """Return one line per saved plan."""
    if not plans:
        return "No saved plans for this project."
    lines = []
    for plan in plans:
        counts = progress(plan)
        marker = "*" if plan.id == active_id else " "
        lines.append(f"{marker} {plan.id}  {_status(plan):<34} {counts.done}/{counts.total} done  "
                     f"{plan.summary[:60]}")
    return "\n".join(lines)


def format_next(plan: Plan) -> str:
    """Return the next task in full, or why there is none."""
    following = next_task(plan)
    if following is not None:
        return "Next task:\n" + format_task(following)
    if plan.status == PLAN_DRAFT:
        return "The plan is a draft. Approve it first (plan approve)."
    counts = progress(plan)
    if counts.counts[BLOCKED] or counts.counts[FAILED]:
        return "No task is ready: blocked or failed tasks are waiting for you (plan status)."
    return f"No task is ready; the plan is {plan.status}."


def format_plan_changes(changes: PlanChanges | None, notes: list[str]) -> str:
    """Return what a revision changed and anything that was dropped from the model's reply."""
    lines = [f"Changes: {changes.summary()}"] if changes is not None else []
    lines += [f"Note: {note}" for note in notes]
    return "\n".join(lines)


def plan_json(plan: Plan) -> dict[str, Any]:
    """Return the plan with its validation, progress and order, as JSON-compatible data."""
    return {**plan.to_dict(), "validation": validate_plan(plan).to_dict(),
            "progress": progress(plan).to_dict(), "execution_order": execution_order(plan),
            "verified_by_coder_ai": _verified_by_coder_ai(plan)}


def _verified_by_coder_ai(plan: Plan) -> bool:
    """Return True when every completed task was finished by deterministic verification."""
    from coder_ai.agent.schema import COMPLETED, SOURCE_VERIFICATION

    completed = [task for task in plan.tasks if task.status == COMPLETED]
    if not completed:
        return False
    return all(task.completion is not None and task.completion.by == SOURCE_VERIFICATION
               for task in completed)
