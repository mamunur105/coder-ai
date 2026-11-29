"""Revise a plan: keep finished work and your requirements, re-check everything else."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any

from coder_ai.agent.decomposer import ModelPlan, build_task
from coder_ai.agent.planner import (
    PlannerReply,
    analysis_from,
    items,
    merge_items,
    project_facts,
    questions_from,
)
from coder_ai.agent.progress import record, update_readiness
from coder_ai.agent.schema import (
    CANCELLED,
    COMPLETED,
    IN_PROGRESS,
    PENDING,
    PLAN_APPROVED,
    PLAN_COMPLETED,
    PLAN_DRAFT,
    PLAN_REJECTED,
    SOURCE_MODEL,
    SOURCE_USER,
    Plan,
    Task,
    now,
)
from coder_ai.context.manager import ContextManager

# Tasks that a revision never changes: work you finished or started, and cancelled history.
LOCKED = (COMPLETED, IN_PROGRESS)
COMPARED_FIELDS = ("title", "description", "objective", "priority", "depends_on", "files",
                   "required_information", "constraints", "acceptance_criteria", "verification",
                   "complexity")


@dataclass(frozen=True)
class PlanChanges:
    """What a revision changed, by task ID."""

    added: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()
    changed: tuple[str, ...] = ()
    kept: tuple[str, ...] = ()
    ignored: tuple[str, ...] = ()

    @property
    def material(self) -> bool:
        """Return True if tasks were added, removed or changed."""
        return bool(self.added or self.removed or self.changed)

    def summary(self) -> str:
        """Return the changes in one line."""
        parts = [f"{label}: {', '.join(ids)}" for label, ids in (
            ("added", self.added), ("removed", self.removed), ("changed", self.changed))
            if ids]
        if self.kept:
            parts.append(f"kept finished or started: {', '.join(self.kept)}")
        if self.ignored:
            parts.append(f"ignored model changes to finished or started: {', '.join(self.ignored)}")
        return "; ".join(parts) if parts else "no task changes"

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible dictionary."""
        return {"added": list(self.added), "removed": list(self.removed),
                "changed": list(self.changed), "kept": list(self.kept),
                "ignored": list(self.ignored), "material": self.material}


def replan_message(plan: Plan, change: str) -> str:
    """Return the user message asking the model to revise the remaining work."""
    def line(task: Task) -> str:
        """Return one compact task line."""
        deps = f" (after {', '.join(task.depends_on)})" if task.depends_on else ""
        return f"- {task.id}: {task.title}{deps}"

    finished = [line(task) for task in plan.tasks if task.status == COMPLETED]
    started = [line(task) for task in plan.tasks if task.status == IN_PROGRESS]
    remaining = [line(task) for task in plan.tasks if task.status not in (*LOCKED, CANCELLED)]
    mine = [item.text for item in (*plan.requirements, *plan.constraints) if item.source == SOURCE_USER]
    answered = [q for q in plan.questions if q.answer is not None]
    sections = [f"Original development request:\n{plan.request}",
                f"Current plan (revision {plan.revision}): {plan.summary}"]
    if finished:
        sections.append("Finished tasks (do not change or repeat them):\n" + "\n".join(finished))
    if started:
        sections.append("Task in progress (do not change it):\n" + "\n".join(started))
    if remaining:
        sections.append("Remaining tasks:\n" + "\n".join(remaining))
    if mine:
        sections.append("Requirements from the user (keep all of them):\n"
                        + "\n".join(f"- {text}" for text in mine))
    if answered:
        sections.append("Answers from the user:\n" + "\n".join(
            f"- Q: {q.text}\n  A: {q.answer}" for q in answered))
    sections.append(f"Change requested by the user:\n{change}")
    sections.append("Return the full list of remaining tasks only. Keep the id of each remaining "
                    "task you keep; give new tasks new ids. Tasks may depend on finished tasks.")
    return "\n\n".join(sections)


def replan_problems(plan: Plan) -> Callable[[ModelPlan], Sequence[str]]:
    """Return a check for a revision: dependencies must exist and must not loop."""
    locked = {task.id for task in plan.tasks if task.status in LOCKED}

    def check(proposal: ModelPlan) -> list[str]:
        """Return problems with the proposed remaining tasks."""
        problems = []
        ids = [task.id for task in proposal.tasks if task.id not in locked]
        duplicates = sorted({task_id for task_id in ids if ids.count(task_id) > 1})
        if duplicates:
            problems.append(f"task id(s) used more than once: {', '.join(duplicates)}")
        known = set(ids) | locked
        for task in proposal.tasks:
            missing = [dep for dep in task.depends_on if dep not in known]
            if missing and task.id not in locked:
                problems.append(f"{task.id} depends on unknown {', '.join(missing)}")
        return problems

    return check


def _same(old: Task, new: Task) -> bool:
    """Return True if a revision left a task's content unchanged."""
    return all(getattr(old, name) == getattr(new, name) for name in COMPARED_FIELDS)


def revise(plan: Plan, reply: PlannerReply, context: ContextManager,
           change: str) -> tuple[Plan, PlanChanges, list[str]]:
    """Return the revised plan, what changed and notes about dropped files.

    Completed and in-progress tasks are kept exactly as they are, cancelled tasks stay as
    history, open tasks the model left out are cancelled (not deleted), and your
    requirements are kept. A material change to an approved plan returns it to draft.
    """
    proposal = reply.proposal
    revision = plan.revision + 1
    locked = {task.id: task for task in plan.tasks if task.status in LOCKED}
    open_old = {task.id: task for task in plan.tasks if task.status not in (*LOCKED, CANCELLED)}
    used = {task.id for task in plan.tasks}
    proposals = [task for task in proposal.tasks if task.id not in locked]
    ignored = tuple(task.id for task in proposal.tasks if task.id in locked)

    mapping: dict[str, str] = {}
    taken = set(used)
    for task in proposals:
        if task.id in open_old:
            mapping[task.id] = task.id
    next_number = max((int(name[1:]) for name in taken), default=0)
    for task in proposals:
        if task.id in mapping:
            continue
        if task.id in taken:
            # New task reusing an existing ID: give it the next free number.
            while f"T{next_number}" in taken:
                next_number += 1
            mapping[task.id] = f"T{next_number}"
        else:
            mapping[task.id] = task.id
        taken.add(mapping[task.id])

    notes: list[str] = list(proposal.notes)
    rebuilt: dict[str, Task] = {}
    added, changed = [], []
    for task in proposals:
        new_id = mapping[task.id]
        deps = tuple(mapping.get(dep, dep) for dep in task.depends_on)
        built, task_notes = build_task(task, new_id, plan.id, deps, context.workspace,
                                       context.index, revision)
        notes += task_notes
        old = open_old.get(new_id)
        if old is None:
            added.append(new_id)
            rebuilt[new_id] = built
        elif _same(old, built):
            rebuilt[new_id] = old
        else:
            changed.append(new_id)
            rebuilt[new_id] = replace(built, created_at=old.created_at, status=PENDING,
                                      status_reason=None)
    removed = tuple(task_id for task_id in open_old if task_id not in rebuilt)
    stamp = now()
    tasks: list[Task] = []
    for task in plan.tasks:
        if task.id in rebuilt:
            tasks.append(rebuilt.pop(task.id))
        elif task.id in removed:
            tasks.append(replace(task, status=CANCELLED, updated_at=stamp,
                                 status_reason=f"removed in revision {revision}"))
        else:
            tasks.append(task)
    tasks.extend(rebuilt.values())

    changes = PlanChanges(tuple(added), removed, tuple(changed), tuple(locked), ignored)
    user = SOURCE_USER
    revised = replace(
        plan, revision=revision, summary=proposal.summary,
        analysis=analysis_from(proposal, project_facts(context)),
        requirements=merge_items([i for i in plan.requirements if i.source == user], proposal.requirements),
        constraints=merge_items([i for i in plan.constraints if i.source == user], proposal.constraints),
        assumptions=items(proposal.assumptions, SOURCE_MODEL),
        questions=questions_from(proposal, plan.questions),
        tasks=tuple(tasks), planning_error=None, stale=None)
    revised = record(revised, "replanned", f"{change} — {changes.summary()}")
    if changes.material and plan.status in (PLAN_APPROVED, PLAN_COMPLETED, PLAN_REJECTED):
        revised = replace(revised, status=PLAN_DRAFT)
        revised = record(revised, "plan", "The revision changes the tasks, so the plan needs your "
                                          "approval again")
    if revised.status == PLAN_APPROVED:
        revised = update_readiness(revised)
    return revised, changes, notes
