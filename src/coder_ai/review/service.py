"""Run an external review for a plan task."""

from __future__ import annotations

from pathlib import Path

from coder_ai.agent.schema import Plan
from coder_ai.review.base import ReviewResult
from coder_ai.review.build import packet_for_task
from coder_ai.review.packet import ReviewPacket
from coder_ai.providers.claude_code.reviewer import ClaudeCodeReviewer, ReviewerError


def run_claude_review(
    reviewer: ClaudeCodeReviewer,
    packet: ReviewPacket,
) -> ReviewResult:
    """Run one Claude Code review."""
    return reviewer.review(packet)


def run_claude_review_for_task(
    reviewer: ClaudeCodeReviewer,
    plan: Plan,
    task_id: str,
    workspace: Path,
) -> ReviewResult:
    """Build a packet from a plan task and run Claude Code review."""
    packet = packet_for_task(plan, task_id, workspace)
    return run_claude_review(reviewer, packet)