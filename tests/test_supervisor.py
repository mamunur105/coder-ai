"""Phase 8.2: deterministic AI supervisor."""

from __future__ import annotations

import unittest
from dataclasses import replace

from coder_ai.agent.schema import (
    EXEC_FAILED,
    EXEC_SUCCEEDED,
    VERIF_FAILED,
    VERIF_PASSED,
    TaskAiReview,
    TaskExecution,
    TaskVerification,
    VerificationCheckResult,
    StoredReviewFinding,
    now,
)
from coder_ai.supervisor.evaluate import evaluate_task
from coder_ai.supervisor.types import SUPERVISOR_REASONS


class SupervisorEvaluationTests(unittest.TestCase):
    """Supervisor rules from structured task state."""

    def _execution(self, status: str) -> TaskExecution:
        return TaskExecution("r1", "cs1", now(), now(), status, 0, "x")

    def test_verification_failure_never_completes(self) -> None:
        task = unittest.mock.MagicMock()
        task.depends_on = ()
        task.id = "T1"
        task.execution = self._execution(EXEC_SUCCEEDED)
        task.verification_record = TaskVerification(
            now(), now(), VERIF_FAILED,
            (VerificationCheckResult("pytest", 1, False, False, False),),
            "fail", False, None)
        task.ai_review = None
        task.failure_history = ()
        task.retry_state = None
        decision = evaluate_task(task)
        self.assertFalse(decision.may_mark_complete)
        self.assertTrue(decision.requires_user)
        self.assertEqual(decision.primary_reason, "verification_failed")

    def test_blocking_review_findings_need_user(self) -> None:
        task = unittest.mock.MagicMock()
        task.depends_on = ()
        task.id = "T1"
        task.execution = self._execution(EXEC_SUCCEEDED)
        task.verification_record = TaskVerification(
            now(), now(), VERIF_PASSED,
            (VerificationCheckResult("pytest", 0, False, False, True),),
            "ok", False, None)
        task.ai_review = TaskAiReview(
            now(), now(), "failed", "claude-code",
            (StoredReviewFinding("F1", "error", "security", "t", "e"),),
            "blocking",
        )
        task.failure_history = ()
        task.retry_state = None
        decision = evaluate_task(task)
        self.assertFalse(decision.may_mark_complete)
        self.assertEqual(decision.primary_reason, "review_findings_blocking")

    def test_accept_on_verification_only(self) -> None:
        task = unittest.mock.MagicMock()
        task.depends_on = ()
        task.execution = self._execution(EXEC_SUCCEEDED)
        task.verification_record = TaskVerification(
            now(), now(), VERIF_PASSED, (), "ok", False, None)
        task.ai_review = None
        task.failure_history = ()
        task.retry_state = None
        decision = evaluate_task(task)
        self.assertTrue(decision.may_mark_complete)
        self.assertEqual(decision.outcome, "accept")

    def test_reason_codes_in_catalogue(self) -> None:
        from coder_ai.audit.events import SUPERVISOR_REASONS_META

        self.assertTrue(SUPERVISOR_REASONS.issubset(SUPERVISOR_REASONS_META))