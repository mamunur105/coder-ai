"""Publish step for file writes, closed when a tool call reaches its time limit.

The executor cannot stop a worker thread (Architecture R-07). A write tool may keep
preparing a temporary file after the time limit, but it publishes that file only inside
commit_or_abort. The executor sets the abort flag under the same lock, so a publish that
has not started does not start, and a publish that has started is allowed to finish
rather than being reported as a timeout while it is still replacing the file.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from contextvars import ContextVar

from coder_ai.tools.schema import ToolError

CommitGate = tuple[threading.Lock, threading.Event]

# Set by the executor for the worker that is running one tool call.
commit_gate: ContextVar[CommitGate | None] = ContextVar("coder_ai_write_commit", default=None)

# How long to wait for a publish that has already entered the lock.
COMMIT_LOCK_WAIT = 2.0


class WriteAborted(ToolError):
    """The file was not published because the tool's time limit had already been reached."""


def commit_or_abort(publish: Callable[[], None]) -> None:
    """Run publish if this call has not timed out.

    Outside the executor (no gate installed) publish runs immediately. That path is for
    the executor's own worker, which always installs the gate before calling a handler.
    """
    gate = commit_gate.get()
    if gate is None:
        publish()
        return
    lock, abort = gate
    with lock:
        if abort.is_set():
            raise WriteAborted(
                "Not written: the time limit was reached before the file was replaced.")
        publish()
