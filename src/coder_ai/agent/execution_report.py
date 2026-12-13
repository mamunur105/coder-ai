"""Structured task and plan execution reports (Phase 9.1)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from coder_ai.agent.recovery import assess_task_recovery
from coder_ai.agent.regression import verification_applies_to_execution, verification_summary
from coder_ai.agent.schema import (
    COMPLETED,
    EXEC_SUCCEEDED,
    PLAN_APPROVED,
    Plan,
    Task,
    VERIF_PASSED,
)

REPORT_SCHEMA_VERSION = 1
_UNAVAILABLE = None  # JSON null sentinel in builders


def _rel(path: str | None) -> str | None:
    """Strip obvious home prefixes from paths for reports."""
    if not path:
        return None
    text = path.replace("\\", "/")
    if text.startswith("/Users/") or text.startswith("/home/"):
        parts = text.split("/")
        return "/.../" + "/".join(parts[3:]) if len(parts) > 4 else text
    return text


def _finding_counts(task: Task) -> dict[str, int | None]:
    review = task.ai_review
    if review is None:
        return {"status": None, "total": None, "critical": None, "error": None, "warn": None}
    critical = error = warn = 0
    for item in review.findings:
        sev = (item.severity or "").lower()
        if sev in ("critical", "blocker"):
            critical += 1
        elif sev in ("error", "high"):
            error += 1
        elif sev in ("warn", "warning", "medium"):
            warn += 1
    return {
        "status": review.status,
        "total": len(review.findings),
        "critical": critical,
        "error": error,
        "warn": warn,
    }


def build_task_report(
    plan: Plan,
    task: Task,
    *,
    provider_id: str | None = None,
    model: str | None = None,
    retry_rounds: int | None = None,
    failure_category: str | None = None,
    next_steps: str | None = None,
) -> dict[str, Any]:
    """Return a JSON-serialisable task execution report without secrets or source bodies."""
    execution = task.execution
    verification = task.verification_record
    applies = verification_applies_to_execution(task)
    recovery = assess_task_recovery(task)
    retry = task.retry_state
    supervisor = task.supervisor
    report: dict[str, Any] = {
        "schema_version": REPORT_SCHEMA_VERSION,
        "plan_id": plan.id,
        "plan_status": plan.status,
        "task_id": task.id,
        "title": task.title,
        "task_status": task.status,
        "autonomy_note": "Autonomy affects approvers only; policy rules are unchanged.",
        "execution": _UNAVAILABLE,
        "verification": _UNAVAILABLE,
        "verification_applies": applies,
        "verification_history_count": len(task.verification_history),
        "ai_review": _finding_counts(task),
        "supervisor": _UNAVAILABLE,
        "retry": _UNAVAILABLE,
        "recovery": {
            "state": recovery.state.value,
            "may_use_recover": recovery.may_use_recover_flag,
            "guidance": recovery.message,
        },
        "failure_category": failure_category,
        "next_steps": next_steps,
        "approval_required": {
            "destructive_tools": True,
            "external_egress": True,
            "plan_approval": plan.status != PLAN_APPROVED,
        },
    }
    if execution is not None:
        report["execution"] = {
            "status": execution.status,
            "run_id": execution.run_id,
            "changeset_id": execution.changeset_id,
            "started_at": execution.started_at,
            "ended_at": execution.ended_at,
            "tool_calls": execution.tool_calls,
            "summary_present": bool(execution.summary.strip()),
        }
    if provider_id or model or plan.model:
        report["executor"] = {
            "provider": provider_id or _UNAVAILABLE,
            "model": model or plan.model,
        }
    if retry_rounds is not None or retry is not None:
        report["retry"] = {
            "automatic_rounds": retry_rounds if retry_rounds is not None else 0,
            "retries_used": retry.retries_used if retry else 0,
            "last_failure_category": retry.last_failure_category if retry else _UNAVAILABLE,
        }
    if verification is not None:
        passed_checks = sum(1 for item in verification.checks if item.passed)
        report["verification"] = {
            "status": verification.status,
            "for_run_id": verification.for_run_id,
            "stale": not applies,
            "summary": verification.summary,
            "checks_run": len(verification.checks),
            "checks_passed": passed_checks,
            "overridden": verification.overridden,
            "limited_coverage": verification.status == VERIF_PASSED,
            "coverage_note": verification_summary(verification),
        }
    if supervisor is not None:
        report["supervisor"] = {
            "outcome": supervisor.outcome,
            "primary_reason": supervisor.primary_reason,
            "requires_user": supervisor.requires_user,
            "may_mark_complete": supervisor.may_mark_complete,
        }
    completed = task.status == COMPLETED
    report["completion"] = {
        "marked_complete": completed,
        "verified_gate_satisfied": applies and verification is not None
        and verification.status == VERIF_PASSED,
    }
    return report


def format_task_report_text(report: dict[str, Any]) -> str:
    """Render a human-readable task report."""
    lines = [
        f"Task {report['task_id']}: {report['title']}",
        f"Status: {report['task_status']}",
    ]
    execution = report.get("execution")
    if execution and execution is not _UNAVAILABLE:
        lines.append(
            f"Execution: {execution['status']} ({execution['tool_calls']} tool calls, "
            f"changeset {execution['changeset_id']})"
        )
    else:
        lines.append("Execution: not available")
    verification = report.get("verification")
    if verification and verification is not _UNAVAILABLE:
        stale = " (stale)" if verification.get("stale") else ""
        lines.append(
            f"Verification: {verification['status']}{stale} — {verification['summary']}"
        )
    else:
        lines.append("Verification: not available")
    review = report.get("ai_review") or {}
    if review.get("status"):
        lines.append(
            f"AI review: {review['status']} ({review.get('total', 0)} findings)"
        )
    supervisor = report.get("supervisor")
    if supervisor and supervisor is not _UNAVAILABLE:
        lines.append(
            f"Supervisor: {supervisor['outcome']} — {supervisor['primary_reason']}"
        )
    recovery = report.get("recovery", {})
    if recovery:
        lines.append(f"Recovery: {recovery.get('state')} — {recovery.get('guidance')}")
    if report.get("next_steps"):
        lines.append(f"Next: {report['next_steps']}")
    return "\n".join(lines)


@dataclass(frozen=True)
class PlanExecutionReport:
    """Reports for every task in a plan."""

    plan_id: str
    plan_status: str
    tasks: tuple[dict[str, Any], ...]

    def to_dict(self) -> dict[str, Any]:
        """Return JSON-compatible data."""
        return {
            "schema_version": REPORT_SCHEMA_VERSION,
            "plan_id": self.plan_id,
            "plan_status": self.plan_status,
            "tasks": list(self.tasks),
        }


def build_plan_report(plan: Plan, **kwargs: Any) -> PlanExecutionReport:
    """Build reports for all tasks."""
    entries = tuple(build_task_report(plan, task, **kwargs) for task in plan.tasks)
    return PlanExecutionReport(plan.id, plan.status, entries)