"""Run an external review for a plan task."""

from __future__ import annotations

from pathlib import Path

from coder_ai.agent.schema import Plan
from coder_ai.review.base import ReviewProvider, ReviewResult
from coder_ai.review.build import packet_for_task
from coder_ai.review.packet import ReviewPacket


def run_review(reviewer: ReviewProvider, packet: ReviewPacket) -> ReviewResult:
    """Run one external reviewer."""
    return reviewer.review(packet)


def run_review_for_task(
    reviewer: ReviewProvider,
    plan: Plan,
    task_id: str,
    workspace: Path,
    *,
    require_verification_passed: bool = False,
) -> ReviewResult:
    """Build a packet from a plan task and run external review."""
    packet = packet_for_task(
        plan, task_id, workspace, require_verification_passed=require_verification_passed)
    return run_review(reviewer, packet)


def run_claude_review(reviewer: ReviewProvider, packet: ReviewPacket) -> ReviewResult:
    """Backward-compatible alias for run_review."""
    return run_review(reviewer, packet)


def run_claude_review_for_task(
    reviewer: ReviewProvider,
    plan: Plan,
    task_id: str,
    workspace: Path,
) -> ReviewResult:
    """Backward-compatible alias for run_review_for_task."""
    return run_review_for_task(reviewer, plan, task_id, workspace)