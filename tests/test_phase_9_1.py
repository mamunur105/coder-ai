"""Phase 9.1: autonomy, regression verification, reporting and recovery."""

import unittest

import audit_isolation  # noqa: F401

from coder_ai.agent.execution_report import REPORT_SCHEMA_VERSION, build_task_report
from coder_ai.agent.progress import TransitionError, require_verification_or_override
from coder_ai.agent.recovery import ExecutionLock, ExecutionLockError, assess_task_recovery
from coder_ai.agent.regression import (
    archive_verification_before_new_run,
    gate_completion_verification,
    heal_stale_verifications,
    verification_applies_to_execution,
)
from coder_ai.agent.schema import (
    EXEC_INTERRUPTED,
    EXEC_SUCCEEDED,
    PLAN_APPROVED,
    Task,
    TaskExecution,
    TaskVerification,
    VerificationCheckResult,
    VERIF_PASSED,
)
from coder_ai.autonomy.approver import AutonomyApprover
from coder_ai.autonomy.config import load_autonomy_settings, validate_level
from coder_ai.autonomy.context import plan_is_approved, task_execution_context
from coder_ai.autonomy.levels import (
    APPROVE_EACH_ACTION,
    APPROVE_PLAN,
    POLICY_BOUNDED,
    SUGGEST_ONLY,
    allows_task_execution,
    allows_tool_auto_approval,
)
from coder_ai.autonomy.config import AutonomySettings
from coder_ai.tools.permissions import ApprovalRequest, PermissionLevel


class AutonomyTests(unittest.TestCase):
    """Autonomy configuration and approver behaviour."""

    def test_default_level(self) -> None:
        settings = load_autonomy_settings(environ={})
        self.assertEqual(settings.level, APPROVE_EACH_ACTION)

    def test_invalid_level_rejected(self) -> None:
        with self.assertRaises(ValueError):
            validate_level("full_auto")

    def test_suggest_only_blocks_execution_flag(self) -> None:
        self.assertFalse(allows_task_execution(SUGGEST_ONLY))
        self.assertTrue(allows_task_execution(APPROVE_PLAN))

    def test_auto_approval_only_in_task_context(self) -> None:
        called = []

        def human(_request: ApprovalRequest) -> bool:
            called.append(1)
            return False

        approver = AutonomyApprover(human, AutonomySettings(APPROVE_PLAN))
        request = ApprovalRequest(
            "create_file", PermissionLevel.WRITE_REQUIRES_APPROVAL,
            "write", "a.txt", {"path": "a.txt"}, "impact", destructive=False)
        self.assertFalse(approver(request))
        self.assertEqual(called, [1])
        with task_execution_context(plan_approved=True):
            self.assertTrue(plan_is_approved())
            self.assertTrue(approver(request))
        self.assertEqual(called, [1])

    def test_destructive_always_asks_human(self) -> None:
        auto_calls = []

        def human(_request: ApprovalRequest) -> bool:
            auto_calls.append(1)
            return True

        approver = AutonomyApprover(human, AutonomySettings(POLICY_BOUNDED))
        request = ApprovalRequest(
            "write_file", PermissionLevel.WRITE_REQUIRES_APPROVAL,
            "replace", "a.txt", {}, "impact", destructive=True)
        with task_execution_context(plan_approved=True):
            approver(request)
        self.assertEqual(auto_calls, [1])


class RegressionVerificationTests(unittest.TestCase):
    """Verification tied to execution runs."""

    def _task(self, run_id: str = "abc", ver_run: str = "abc") -> Task:
        execution = TaskExecution(
            run_id, "task-t1-abc", "t0", "t1", EXEC_SUCCEEDED, 2, "ok")
        verification = TaskVerification(
            "t2", "t3", VERIF_PASSED,
            (VerificationCheckResult("pytest", 0, False, False, True),),
            "passed", False, None, for_run_id=ver_run)
        return Task(
            "T1", "p1", "t", "d", "o", "high", "ready", (), (), (), (), (), "pytest",
            "small", "t0", "t0", execution=execution, verification_record=verification)

    def test_applies_when_run_ids_match(self) -> None:
        self.assertTrue(verification_applies_to_execution(self._task()))

    def test_stale_after_new_execution(self) -> None:
        task = self._task(ver_run="old")
        self.assertFalse(verification_applies_to_execution(task))

    def test_gate_refuses_stale(self) -> None:
        with self.assertRaises(TransitionError):
            gate_completion_verification(self._task(ver_run="old"))

    def test_archive_moves_history(self) -> None:
        task = self._task()
        updated = archive_verification_before_new_run(task)
        self.assertIsNone(updated.verification_record)
        self.assertEqual(len(updated.verification_history), 1)


class ExecutionReportTests(unittest.TestCase):
    """Structured reports omit secrets."""

    def test_report_schema_and_redaction(self) -> None:
        from coder_ai.agent.schema import Plan

        task = Task(
            "T1", "plan", "title", "d", "o", "high", "completed", (), (), (), (), (), "pytest",
            "small", "t0", "t0")
        plan = Plan(
            "12345678-1234-5678-1234-567812345678", "proj", "req", PLAN_APPROVED, "s",
            "t0", "t0", "model")
        report = build_task_report(plan, task, provider_id="ollama", model="m")
        self.assertEqual(report["schema_version"], REPORT_SCHEMA_VERSION)
        text = str(report)
        self.assertNotIn("BEGIN PRIVATE", text)
        self.assertIsNone(report["execution"])


class RecoveryTests(unittest.TestCase):
    """Recovery assessment and locks."""

    def test_interrupted_is_recoverable(self) -> None:
        task = Task(
            "T1", "p", "t", "d", "o", "high", "ready", (), (), (), (), (), "none",
            "small", "t0", "t0",
            execution=TaskExecution("r", "cs", "t0", "t1", EXEC_INTERRUPTED, 0, "stopped"))
        assessment = assess_task_recovery(task)
        self.assertTrue(assessment.may_use_recover_flag)

    def test_duplicate_lock(self) -> None:
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "plan-t1.lock"
            with ExecutionLock(path):
                with self.assertRaises(ExecutionLockError):
                    ExecutionLock(path).acquire()