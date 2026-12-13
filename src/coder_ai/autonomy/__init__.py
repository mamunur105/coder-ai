"""Autonomy levels for controlled task execution (Phase 9.1)."""

from coder_ai.autonomy.approver import AutonomyApprover, task_execution_context
from coder_ai.autonomy.config import (
    AUTONOMY_LEVELS,
    DEFAULT_AUTONOMY_LEVEL,
    AutonomySettings,
    load_autonomy_settings,
    save_autonomy_level,
    validate_level,
)
from coder_ai.autonomy.levels import (
    APPROVE_EACH_ACTION,
    APPROVE_PLAN,
    POLICY_BOUNDED,
    SUGGEST_ONLY,
    allows_task_execution,
    allows_tool_auto_approval,
    describe_level,
)

__all__ = [
    "AUTONOMY_LEVELS",
    "APPROVE_EACH_ACTION",
    "APPROVE_PLAN",
    "AutonomyApprover",
    "AutonomySettings",
    "DEFAULT_AUTONOMY_LEVEL",
    "POLICY_BOUNDED",
    "SUGGEST_ONLY",
    "allows_task_execution",
    "allows_tool_auto_approval",
    "describe_level",
    "load_autonomy_settings",
    "save_autonomy_level",
    "task_execution_context",
    "validate_level",
]