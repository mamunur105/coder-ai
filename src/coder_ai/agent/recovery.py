"""Crash recovery and safe task resumption (Phase 9.1)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from coder_ai.agent.schema import (
    EXEC_FAILED,
    EXEC_INTERRUPTED,
    EXEC_RUNNING,
    EXEC_SUCCEEDED,
    Task,
    TaskExecution,
)


class RecoveryState(str, Enum):
    """How a task run may be resumed."""

    NOT_APPLICABLE = "not_applicable"
    RECOVERABLE = "recoverable"
    BLOCKED_RUNNING = "blocked_running"
    NEEDS_INTERVENTION = "needs_intervention"
    COMPLETE = "complete"


@dataclass(frozen=True)
class RecoveryAssessment:
    """Whether and how to resume a task."""

    state: RecoveryState
    message: str
    may_use_recover_flag: bool
    requires_fresh_approval_for_destructive: bool = True


def assess_task_recovery(task: Task) -> RecoveryAssessment:
    """Classify recovery options from persisted task execution state."""
    execution = task.execution
    if execution is None:
        return RecoveryAssessment(
            RecoveryState.NOT_APPLICABLE,
            "No execution record; start with `coder plan run`.",
            may_use_recover_flag=False,
        )
    if execution.status == EXEC_SUCCEEDED:
        return RecoveryAssessment(
            RecoveryState.COMPLETE,
            "Last run succeeded; verify or mark done instead of re-running.",
            may_use_recover_flag=False,
        )
    if execution.status == EXEC_INTERRUPTED:
        return RecoveryAssessment(
            RecoveryState.RECOVERABLE,
            "Interrupted run. Inspect the project, roll back if needed, then "
            f"`coder plan run {task.id} --recover`.",
            may_use_recover_flag=True,
        )
    if execution.status == EXEC_RUNNING:
        return RecoveryAssessment(
            RecoveryState.NEEDS_INTERVENTION,
            "Run still marked in progress (stale). Restart CODER AI or reload the plan to mark "
            f"interrupted, then use --recover on {task.id}.",
            may_use_recover_flag=False,
        )
    if execution.status in (EXEC_FAILED,):
        return RecoveryAssessment(
            RecoveryState.NOT_APPLICABLE,
            "Last run failed; fix the issue and run again without --recover.",
            may_use_recover_flag=False,
        )
    return RecoveryAssessment(
        RecoveryState.NOT_APPLICABLE,
        f"Execution status is {execution.status}; run again when the task is ready.",
        may_use_recover_flag=False,
    )


def execution_lock_path(store_root: Path, plan_id: str, task_id: str) -> Path:
    """Return the path for a per-task execution lock file."""
    folder = store_root / "execution-locks"
    return folder / f"{plan_id}-{task_id.lower()}.lock"


class ExecutionLockError(RuntimeError):
    """Raised when another process holds the task execution lock."""


class ExecutionLock:
    """Advisory lock preventing concurrent runs of the same task."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._handle = None

    def acquire(self) -> None:
        """Create the lock file exclusively."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
        try:
            fd = os.open(str(self._path), flags, 0o600)
        except FileExistsError as error:
            raise ExecutionLockError(
                f"{self._path.name} is held; another run may be in progress."
            ) from error
        self._handle = fd
        os.write(fd, f"pid={os.getpid()}\n".encode())

    def release(self) -> None:
        """Remove the lock file."""
        if self._handle is not None:
            os.close(self._handle)
            self._handle = None
        try:
            self._path.unlink(missing_ok=True)
        except OSError:
            pass

    def __enter__(self) -> "ExecutionLock":
        self.acquire()
        return self

    def __exit__(self, *_args: object) -> None:
        self.release()


def validate_recover_request(task: Task, *, recover: bool) -> None:
    """Raise PlanError when --recover is invalid."""
    from coder_ai.agent.progress import PlanError

    assessment = assess_task_recovery(task)
    if recover and not assessment.may_use_recover_flag:
        raise PlanError(assessment.message)
    if task.execution is not None and task.execution.status == EXEC_INTERRUPTED and not recover:
        raise PlanError(assessment.message)


def clear_interrupted_execution(task: Task) -> Task:
    """Clear an interrupted execution record so a new run may start."""
    from dataclasses import replace

    if task.execution is None or task.execution.status != EXEC_INTERRUPTED:
        return task
    return replace(task, execution=None)