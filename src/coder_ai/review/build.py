"""Build review packets from plan tasks (ADR-031 Option A)."""

from __future__ import annotations

from pathlib import Path

from coder_ai.agent.schema import VERIF_PASSED, Plan, Task
from coder_ai.review.packet import ReviewPacket
from coder_ai.tools.safe_git import GitError, SafeGit


def _verification_section(task: Task) -> str:
    record = task.verification_record
    if not record:
        return "## Verification evidence\n_No deterministic verification record for this task._\n"
    passed = sum(1 for item in record.checks if item.passed)
    lines = [
        f"Status: {record.status}",
        f"Checks: {passed}/{len(record.checks)} passed",
        f"Summary: {record.summary}",
    ]
    return "## Verification evidence\n" + "\n".join(lines) + "\n"


def _task_section(task: Task) -> str:
    parts = [
        f"## Task {task.id}: {task.title}",
        f"Status: {task.status}",
        "",
        "### Description",
        task.description.strip() or "_No description._",
        "",
        "### Acceptance",
        "\n".join(f"- {item}" for item in task.acceptance_criteria) or "_Not specified._",
        "",
        "### Verification criteria (plan)",
        task.verification.strip() or "_Not specified._",
        "",
    ]
    return "\n".join(parts)


def _git_section(root: Path) -> str:
    try:
        git = SafeGit(root, executable="git")
    except GitError:
        return "## Repository changes\n_Git inspection unavailable._\n"
    status = git.status()
    diff = git.diff_summary()
    parts = ["## Repository changes"]
    if status is None:
        parts.append("_Not a Git repository._")
    else:
        branch = status.branch or "(detached or unknown)"
        parts.append(f"Branch: {branch}")
        if status.changes:
            parts.append(f"Changed paths ({len(status.changes)}):")
            for change in status.changes[:50]:
                parts.append(f"- {change['status']} {change['path']}")
            if len(status.changes) > 50:
                parts.append(f"- … and {len(status.changes) - 50} more")
        else:
            parts.append("Working tree clean (porcelain).")
    if diff:
        parts.extend(["", "### Diff (bounded)", "```diff", diff, "```"])
    return "\n".join(parts) + "\n"


def packet_for_task(
    plan: Plan,
    task_id: str,
    workspace: Path,
    *,
    require_verification_passed: bool = False,
) -> ReviewPacket:
    """Assemble a review packet for one plan task."""
    task = next((item for item in plan.tasks if item.id == task_id), None)
    if task is None:
        raise ValueError(f"No task {task_id!r} in plan {plan.id!r}.")
    if require_verification_passed:
        record = task.verification_record
        if record is None or record.status != VERIF_PASSED:
            raise ValueError(
                f"Task {task_id} must pass deterministic verification before building a review packet.",
            )
    body = "\n".join([
        _task_section(task),
        _verification_section(task),
        _git_section(workspace),
        "## Instructions for reviewer",
        'Return JSON only: {"findings": [{"id": "F1", "severity": "info|warn|error|critical", '
        '"category": "general", "title": "…", "explanation": "…", "file": "optional path", '
        '"line": 0, "evidence": "…", "remediation": "…", "confidence": "low|medium|high"}]}',
        "Do not modify files or run commands; review the packet only.",
    ])
    return ReviewPacket(title=task.title, body=body, task_id=task_id)