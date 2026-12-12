"""Deterministic task analysis for routing (Phase 7.1)."""

from __future__ import annotations

from coder_ai.agent.schema import FILE_NEW, Task
from coder_ai.routing.types import (
    CAP_DETERMINISTIC_VERIFICATION,
    CAP_EXTERNAL_REVIEW_CLI,
    CAP_LOCAL_EXECUTION,
    CAP_NATIVE_TOOL_CALLING,
    TASK_CATEGORIES,
    TASK_ROLES,
    TaskAnalysis,
)

_REVIEW_HINTS = (
    "code review",
    "review only",
    "reviewer",
    "read-only review",
    "review the",
)
_IMPL_HINTS = (
    "implement",
    "add ",
    "create ",
    "fix ",
    "refactor",
    "write ",
    "update ",
    "build ",
    "develop ",
)
_RESEARCH_HINTS = ("investigate", "research", "explore", "spike", "evaluate options")


def _text_blob(task: Task) -> str:
    """Combine task fields used for keyword classification."""
    parts = [task.title, task.objective, task.description, " ".join(task.constraints)]
    return "\n".join(parts).lower()


def classify_category(task: Task) -> str:
    """Return a coarse task category from plan fields only."""
    blob = _text_blob(task)
    verification = task.verification.strip().lower()
    if any(hint in blob for hint in _REVIEW_HINTS):
        return "review"
    if any(hint in blob for hint in _RESEARCH_HINTS):
        return "research"
    if verification and ("pytest" in verification or verification.startswith("run:")):
        if not any(hint in blob for hint in _IMPL_HINTS):
            return "verification"
    if any(hint in blob for hint in _IMPL_HINTS):
        return "implementation"
    if any(ref.state == FILE_NEW for ref in task.files):
        return "implementation"
    return "general"


def classify_role(category: str) -> str:
    """Map category to executor or reviewer role."""
    if category == "review":
        return "reviewer"
    return "executor"


def required_capabilities(task: Task, *, role: str, category: str) -> tuple[str, ...]:
    """Return capability tokens routing must satisfy."""
    caps: list[str] = []
    if role == "reviewer":
        caps.append(CAP_EXTERNAL_REVIEW_CLI)
        return tuple(caps)
    caps.append(CAP_LOCAL_EXECUTION)
    if category in ("implementation", "general"):
        caps.append(CAP_NATIVE_TOOL_CALLING)
    if task.verification.strip():
        caps.append(CAP_DETERMINISTIC_VERIFICATION)
    return tuple(caps)


def analyze_task(task: Task) -> TaskAnalysis:
    """Classify one task without calling any model."""
    category = classify_category(task)
    if category not in TASK_CATEGORIES:
        category = "general"
    role = classify_role(category)
    if role not in TASK_ROLES:
        role = "executor"
    complexity = task.complexity if task.complexity in ("small", "medium", "large", "unknown") else "unknown"
    caps = required_capabilities(task, role=role, category=category)
    return TaskAnalysis(task.id, category, complexity, role, caps)