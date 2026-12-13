"""Autonomy level definitions (Phase 9.1). Policy rules are unchanged; levels affect approvers only."""

from __future__ import annotations

SUGGEST_ONLY = "suggest_only"
APPROVE_EACH_ACTION = "approve_each_action"
APPROVE_PLAN = "approve_plan"
POLICY_BOUNDED = "policy_bounded"

AUTONOMY_LEVELS = (SUGGEST_ONLY, APPROVE_EACH_ACTION, APPROVE_PLAN, POLICY_BOUNDED)
DEFAULT_AUTONOMY_LEVEL = APPROVE_EACH_ACTION

_LEVEL_LABELS = {
    SUGGEST_ONLY: "suggest only (no tool execution)",
    APPROVE_EACH_ACTION: "approve each protected action",
    APPROVE_PLAN: "approved plan: non-destructive tools auto-approved",
    POLICY_BOUNDED: "policy-bounded: sequential coordination with delegated approvals",
}


def validate_level(value: str) -> str:
    """Return a normalised level or raise ValueError."""
    if not isinstance(value, str):
        raise ValueError("autonomy level must be text")
    level = value.strip().lower().replace("-", "_")
    if level not in AUTONOMY_LEVELS:
        raise ValueError(
            f"unsupported autonomy level {value!r}; choose one of: {', '.join(AUTONOMY_LEVELS)}"
        )
    return level


def describe_level(level: str) -> str:
    """Return a short human-readable description."""
    return _LEVEL_LABELS.get(level, level)


def allows_task_execution(level: str) -> bool:
    """Return False when tool-driven task runs must be refused."""
    return level != SUGGEST_ONLY


def allows_tool_auto_approval(level: str, *, plan_approved: bool) -> bool:
    """Return True when non-destructive protected tools may be pre-approved by configuration."""
    if not plan_approved:
        return False
    return level in (APPROVE_PLAN, POLICY_BOUNDED)


def allows_coordinate_without_extra_plan_prompt(level: str) -> bool:
    """Return True when policy-bounded coordination is intended."""
    return level == POLICY_BOUNDED