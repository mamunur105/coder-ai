"""Approver wrapper applying autonomy levels without changing the policy engine."""

from __future__ import annotations

from collections.abc import Callable

from coder_ai.autonomy.audit import record_auto_tool_approval
from coder_ai.autonomy.config import AutonomySettings, load_autonomy_settings
from coder_ai.autonomy.context import in_task_execution, plan_is_approved
from coder_ai.autonomy.levels import allows_tool_auto_approval
from coder_ai.tools.permissions import ApprovalRequest, Approver, PermissionLevel

# Re-export for runner imports.
from coder_ai.autonomy.context import task_execution_context  # noqa: F401


class AutonomyApprover:
    """Wrap a human approver; never interpret model text as authorization."""

    def __init__(
        self,
        base: Approver,
        settings: AutonomySettings | None = None,
    ) -> None:
        self._base = base
        self._settings = settings or load_autonomy_settings()

    @property
    def settings(self) -> AutonomySettings:
        """Return the effective settings."""
        return self._settings

    def __call__(self, request: ApprovalRequest) -> bool:
        """Return True only when policy would ASK and autonomy or the user allows it."""
        if request.permission is PermissionLevel.EXTERNAL_REQUIRES_APPROVAL:
            return self._base(request) is True
        if request.destructive:
            return self._base(request) is True
        level = self._settings.level
        if (
            allows_tool_auto_approval(level, plan_approved=plan_is_approved())
            and in_task_execution()
        ):
            record_auto_tool_approval(
                request.tool,
                request.permission.value,
                destructive=request.destructive,
                level=level,
            )
            return True
        return self._base(request) is True


def wrap_approver(base: Approver, settings: AutonomySettings | None = None) -> Approver:
    """Return an approver that applies autonomy rules around base."""
    return AutonomyApprover(base, settings)