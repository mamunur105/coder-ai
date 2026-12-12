"""Optional task metadata while recording changesets (Phase 5.2)."""

from __future__ import annotations

import contextvars
from dataclasses import dataclass

_task_scope: contextvars.ContextVar["TaskScope | None"] = contextvars.ContextVar(
    "coder_ai_task_scope", default=None)


@dataclass(frozen=True)
class TaskScope:
    """Plan and task ids for changesets created during a task run."""

    plan_id: str
    task_id: str
    run_id: str


def task_scope(plan_id: str, task_id: str, run_id: str) -> contextvars.Token:
    """Set task metadata for changeset manifests in this context."""
    return _task_scope.set(TaskScope(plan_id, task_id, run_id))


def clear_task_scope(token: contextvars.Token) -> None:
    """Restore the previous task scope."""
    _task_scope.reset(token)


def current_task_scope() -> TaskScope | None:
    """Return active task metadata, if any."""
    return _task_scope.get()