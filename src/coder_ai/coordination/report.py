"""Plan coordination reports (Phase 8.3)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class TaskCoordinationEntry:
    """How one task was handled during coordination."""

    task_id: str
    action: str
    detail: str


@dataclass(frozen=True)
class CoordinationReport:
    """Summary of a sequential multi-task coordination run."""

    attempted: int
    succeeded: int
    failed: int
    skipped: int
    blocked: int
    stopped_reason: str | None
    entries: tuple[TaskCoordinationEntry, ...]

    def summary(self) -> str:
        """Return a one-line human-readable summary."""
        base = (
            f"Coordination: {self.succeeded}/{self.attempted} succeeded, "
            f"{self.failed} failed, {self.skipped} skipped, {self.blocked} blocked."
        )
        if self.stopped_reason:
            return f"{base} Stopped: {self.stopped_reason}"
        return base