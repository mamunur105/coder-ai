"""AI supervisor role: structured evaluation without tool execution (Phase 8.2)."""

from coder_ai.supervisor.evaluate import evaluate_task
from coder_ai.supervisor.types import SupervisorDecision

__all__ = ("SupervisorDecision", "evaluate_task")