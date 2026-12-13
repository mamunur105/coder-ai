"""Tests for terminal UI presentation helpers."""

import unittest

from coder_ai.agent.schema import (
    EXEC_SUCCEEDED,
    Task,
    TaskExecution,
    TaskVerification,
    VerificationCheckResult,
    VERIF_PASSED,
)
from coder_ai.ui.approval import ApprovalScreen
from coder_ai.ui.presenter import format_verification, summarize_task_run_result
from coder_ai.tools.permissions import ApprovalRequest, PermissionLevel


class PresenterTests(unittest.TestCase):
    """Summaries must stay concise and omit bodies."""

    def test_verification_message(self) -> None:
        record = TaskVerification(
            "t0", "t1", VERIF_PASSED,
            (VerificationCheckResult("pytest", 0, False, False, True),),
            "All 1 check(s) passed.", False, None, for_run_id="abc",
        )
        self.assertIn("passed", format_verification(record))

    def test_safe_arguments_hide_content(self) -> None:
        request = ApprovalRequest(
            "write_file", PermissionLevel.WRITE_REQUIRES_APPROVAL,
            "replace", "a.py", {"path": "a.py", "content": "x" * 500},
            "impact", destructive=True,
        )
        safe = ApprovalScreen._safe_arguments(request.arguments)
        self.assertIn("characters", safe["content"])
        self.assertNotIn("xxx", str(safe["content"]))


if __name__ == "__main__":
    unittest.main()