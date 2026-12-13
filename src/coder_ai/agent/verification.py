"""Deterministic task verification using allowlisted commands (Phase 5.3, ADR-029)."""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, replace
from typing import Any

from coder_ai import audit
from coder_ai.agent.progress import PlanError, record, transition
from coder_ai.agent.schema import (
    COMPLETED,
    EXEC_SUCCEEDED,
    IN_PROGRESS,
    PLAN_APPROVED,
    READY,
    SOURCE_VERIFICATION,
    Plan,
    Task,
    TaskVerification,
    VerificationCheckResult,
    VERIF_CANCELLED,
    VERIF_FAILED,
    VERIF_PASSED,
    VERIF_UNAVAILABLE,
    now,
)
from coder_ai.audit import AuditEvent, Outcome, Resource, ResourceKind
from coder_ai.tools.safe_command import CommandError, plan_command, run_planned
from coder_ai.tools.schema import ToolTimeout
from coder_ai.tools.workspace import Workspace

_COMPONENT = audit.actor("task_verifier")
_RUN_TEST = re.compile(r"(?i)\b(?:run|execute)\s+(?:the\s+)?(?:unit\s+)?tests?\b")
_EXPLICIT = re.compile(r"(?i)\b(?:pytest|python_version)\b")
_STRUCTURED = re.compile(r"(?i)^(?:run|command)\s*:\s*(pytest|python_version)(?:\s+(\S+))?\s*$")


@dataclass(frozen=True)
class ParsedCheck:
    """One allowlisted command to run."""

    command_id: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class VerifyTaskResult:
    """Outcome of one verification pass."""

    plan: Plan
    task_id: str
    verification: TaskVerification


def heal_interrupted_verifications(plan: Plan) -> Plan:
    """Mark stale running verification records as failed."""
    updated: list[Task] = []
    changed = False
    for task in plan.tasks:
        from coder_ai.agent.schema import VERIF_RUNNING

        if task.verification_record is not None and task.verification_record.status == VERIF_RUNNING:
            changed = True
            ended = replace(
                task.verification_record,
                status=VERIF_FAILED,
                ended_at=now(),
                summary="Verification stopped unexpectedly; run `coder plan verify` again.",
            )
            updated.append(replace(task, verification_record=ended))
        else:
            updated.append(task)
    if not changed:
        return plan
    return record(replace(plan, tasks=tuple(updated)), "verification",
                  "Marked interrupted verification after restart")


def parse_verification_checks(task: Task) -> tuple[ParsedCheck, ...] | None:
    """Return allowlisted checks parsed from task.verification, or None if unavailable."""
    text = (task.verification or "").strip()
    if not text:
        return None
    stripped = text.splitlines()[0].strip()
    match = _STRUCTURED.match(stripped)
    if match:
        command_id = match.group(1).lower()
        path = match.group(2)
        args: dict[str, Any] = {"command": command_id}
        if command_id == "pytest" and path:
            args["path"] = path
        return (ParsedCheck(command_id, args),)

    lowered = stripped.lower()
    if lowered in ("none", "manual", "manual only", "skip", "n/a"):
        return None

    checks: list[ParsedCheck] = []
    if "python_version" in lowered or "python --version" in lowered:
        checks.append(ParsedCheck("python_version", {"command": "python_version"}))
    if re.search(r"(?i)\bpytest\b", stripped):
        path = _pytest_path(task, stripped)
        checks.append(ParsedCheck("pytest", {"command": "pytest", "path": path}))
    elif _RUN_TEST.search(stripped):
        checks.append(ParsedCheck("pytest", {"command": "pytest", "path": _pytest_path(task, stripped)}))

    if not checks:
        return None
    seen: dict[str, ParsedCheck] = {}
    for check in checks:
        seen.setdefault(check.command_id, check)
    return tuple(seen.values())


def _pytest_path(task: Task, text: str) -> str:
    """Pick a pytest path from explicit text or task files."""
    on = re.search(r"(?i)\bpytest\s+(?:on|at|for)\s+(\S+)", text)
    if on:
        return on.group(1).rstrip(".,;")
    for ref in task.files:
        if ref.path.endswith(".py") or "/" in ref.path:
            parent = "/".join(ref.path.split("/")[:-1])
            return parent or "."
    return "."


def _run_check(workspace: Workspace, check: ParsedCheck,
               cancel: threading.Event | None) -> VerificationCheckResult:
    if cancel is not None and cancel.is_set():
        return VerificationCheckResult(check.command_id, None, False, True, False)
    try:
        planned = plan_command(workspace, check.arguments)
        result = run_planned(workspace, planned)
        exit_code = int(result["exit_code"])
        passed = exit_code == 0
        return VerificationCheckResult(check.command_id, exit_code, False, False, passed)
    except ToolTimeout:
        return VerificationCheckResult(check.command_id, None, True, False, False)
    except CommandError:
        return VerificationCheckResult(check.command_id, None, False, False, False)


def verify_task(
    plan: Plan,
    task_id: str,
    workspace: Workspace,
    *,
    cancel: threading.Event | None = None,
    auto_complete: bool = True,
) -> VerifyTaskResult:
    """Run deterministic checks for one task; optionally mark it completed when they pass."""
    if plan.status != PLAN_APPROVED:
        raise PlanError(f"The plan is {plan.status}.")
    task = plan.task(task_id)
    if task is None:
        raise PlanError(f"No task {task_id.upper()} in this plan")
    if task.status not in (IN_PROGRESS, READY):
        raise PlanError(f"{task.id} is {task.status.replace('_', ' ')}; verification applies to "
                        "tasks in progress.")
    if task.execution is None or task.execution.status != EXEC_SUCCEEDED:
        raise PlanError(f"{task.id} has no successful execution to verify. Run "
                        f"`coder plan run {task.id}` first.")

    parsed = parse_verification_checks(task)
    started = now()
    if parsed is None:
        from coder_ai.agent.regression import audit_regression_snapshot, stamp_verification_run_id

        finished = stamp_verification_run_id(
            task,
            TaskVerification(
                started, started, VERIF_UNAVAILABLE, (),
                "No allowlisted verification command was recognized in this task's verification step.",
                overridden=False, override_note=None),
        )
        plan = _set_task(plan, replace(task, verification_record=finished))
        plan = record(plan, "verification", f"{task.id} verification unavailable")
        _audit_verify(plan, task.id, finished)
        audit_regression_snapshot(plan, plan.task(task.id) or task, finished)
        return VerifyTaskResult(plan, task.id, finished)

    checks: list[VerificationCheckResult] = []
    for item in parsed:
        if cancel is not None and cancel.is_set():
            checks.append(VerificationCheckResult(item.command_id, None, False, True, False))
            break
        checks.append(_run_check(workspace, item, cancel))

    ended = now()
    if any(item.cancelled for item in checks):
        status, summary = VERIF_CANCELLED, "Verification cancelled."
    elif all(item.passed for item in checks):
        status, summary = VERIF_PASSED, f"All {len(checks)} check(s) passed."
    else:
        failed = [c.command_id for c in checks if not c.passed]
        status, summary = VERIF_FAILED, f"Check(s) failed: {', '.join(failed)}."

    from coder_ai.agent.regression import audit_regression_snapshot, stamp_verification_run_id

    finished = stamp_verification_run_id(
        task,
        TaskVerification(
            started, ended, status, tuple(checks), summary, overridden=False, override_note=None),
    )
    plan = _set_task(plan, replace(task, verification_record=finished))
    plan = record(plan, "verification", f"{task.id} verification {status}")
    _audit_verify(plan, task.id, finished)
    audit_regression_snapshot(plan, plan.task(task.id) or replace(task, verification_record=finished),
                              finished)

    if auto_complete and status == VERIF_PASSED:
        plan = transition(plan, task.id, COMPLETED, note=summary, completed_by=SOURCE_VERIFICATION)
    return VerifyTaskResult(plan, task.id, finished)


def _audit_verify(plan: Plan, task_id: str, verification: TaskVerification) -> None:
    passed = sum(1 for c in verification.checks if c.passed)
    audit.get_journal().record(AuditEvent(
        "task.verified",
        Outcome.SUCCEEDED if verification.status == VERIF_PASSED else Outcome.FAILED
        if verification.status == VERIF_FAILED else Outcome.CANCELLED
        if verification.status == VERIF_CANCELLED else Outcome.REFUSED,
        _COMPONENT,
        resource=Resource(ResourceKind.PLAN, audit.identifier(plan.id)),
        project_id=audit.project_ref(plan.project_id),
        metadata={"task": task_id, "checks": len(verification.checks), "passed": passed,
                  "status": verification.status},
    ))


def audit_override(plan: Plan, task_id: str, note: str) -> None:
    """Record that verification was skipped by explicit user override."""
    audit.get_journal().record(AuditEvent(
        "task.verification_overridden",
        Outcome.SUCCEEDED,
        audit.USER,
        resource=Resource(ResourceKind.PLAN, audit.identifier(plan.id)),
        project_id=audit.project_ref(plan.project_id),
        metadata={"task": task_id, "note_length": len(note.strip())},
    ))


def _set_task(plan: Plan, task: Task) -> Plan:
    return replace(plan, tasks=tuple(task if item.id == task.id else item for item in plan.tasks))