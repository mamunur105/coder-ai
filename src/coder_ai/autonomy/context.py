"""Execution context markers for autonomy decisions."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar

_task_execution: ContextVar[bool] = ContextVar("coder_task_execution", default=False)
_plan_approved: ContextVar[bool] = ContextVar("coder_plan_approved", default=False)
_coordinate_run: ContextVar[bool] = ContextVar("coder_coordinate_run", default=False)


def in_task_execution() -> bool:
    """Return True inside an approved plan task run."""
    return _task_execution.get()


def plan_is_approved() -> bool:
    """Return True when the active run is under an approved plan."""
    return _plan_approved.get()


def in_coordinate_run() -> bool:
    """Return True during sequential plan coordination."""
    return _coordinate_run.get()


@contextmanager
def task_execution_context(*, plan_approved: bool):
    """Mark the current thread as executing a task under an approved plan."""
    tok_exec = _task_execution.set(True)
    tok_plan = _plan_approved.set(plan_approved)
    try:
        yield
    finally:
        _task_execution.reset(tok_exec)
        _plan_approved.reset(tok_plan)


@contextmanager
def coordinate_context():
    """Mark sequential multi-task coordination."""
    tok = _coordinate_run.set(True)
    try:
        yield
    finally:
        _coordinate_run.reset(tok)