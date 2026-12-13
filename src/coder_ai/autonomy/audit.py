"""Audit helpers for autonomy (Phase 9.1)."""

from __future__ import annotations

from coder_ai import audit
from coder_ai.audit import AuditEvent, Outcome

_COMPONENT = audit.actor("autonomy")


def record_auto_tool_approval(tool: str, permission: str, *, destructive: bool, level: str) -> None:
    """Record that configuration auto-approved one protected tool call request."""
    audit.get_journal().record(
        AuditEvent(
            "autonomy.auto_approved",
            Outcome.ALLOWED,
            _COMPONENT,
            metadata={
                "tool": tool,
                "permission": permission,
                "destructive": destructive,
                "level": level,
            },
        )
    )


def record_level_changed(previous: str, new: str, *, source: str) -> None:
    """Record an autonomy level change."""
    audit.get_journal().record(
        AuditEvent(
            "autonomy.changed",
            Outcome.SUCCEEDED,
            audit.USER,
            metadata={"previous": previous, "level": new, "source": source},
        )
    )