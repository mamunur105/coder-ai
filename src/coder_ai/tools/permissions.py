"""Permission levels and approval decisions; policies are fixed in code."""

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import Any


class PermissionLevel(Enum):
    """What a tool may do; only READ_ONLY runs without asking."""

    READ_ONLY = "read_only"
    WRITE_REQUIRES_APPROVAL = "write_requires_approval"
    COMMAND_REQUIRES_APPROVAL = "command_requires_approval"
    EXTERNAL_REQUIRES_APPROVAL = "external_requires_approval"

    @property
    def needs_approval(self) -> bool:
        """Return True for every level except read-only."""
        return self is not PermissionLevel.READ_ONLY


@dataclass(frozen=True)
class ApprovalRequest:
    """Everything the user sees before approving a protected action."""

    tool: str
    permission: PermissionLevel
    action: str
    target: str
    arguments: dict[str, Any]
    impact: str
    destructive: bool


# An approver returns True only for an explicit approval.
Approver = Callable[[ApprovalRequest], bool]


def deny_all(request: ApprovalRequest) -> bool:
    """Reject every protected action; the default when no person can answer."""
    del request
    return False
