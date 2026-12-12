"""Phase 5.3: deterministic task verification (ADR-029)."""

import threading
import unittest
import unittest.mock

import audit_isolation  # noqa: F401

from coder_ai.agent import PlanError
from coder_ai.agent.progress import TransitionError, transition
from coder_ai.agent.schema import (
    COMPLETED,
    EXEC_SUCCEEDED,
    IN_PROGRESS,
    SOURCE_VERIFICATION,
    VERIF_FAILED,
    VERIF_PASSED,
    VERIF_UNAVAILABLE,
)
from coder_ai.agent.verification import parse_verification_checks, verify_task
from coder_ai.providers.ollama import OllamaProvider
from coder_ai.tools.builtin import builtin_registry
from coder_ai.tools.capability import CAP_VERIFIED, Capability
from coder_ai.tools.schema import ToolTimeout
from test_agent import AgentTestCase, make_task
from test_tools import ScriptedClient, reply, tool_call


class ParseVerificationTests(unittest.TestCase):
    """Conservative parsing of plan verification text."""

    def _task(self, text: str):
        from dataclasses import replace

        return replace(make_task("T1"), verification=text)

    def test_pytest_explicit(self) -> None:
        checks = parse_verification_checks(self._task("run:pytest shop"))
        self.assertIsNotNone(checks)
        assert checks is not None
        self.assertEqual(checks[0].command_id, "pytest")
        self.assertEqual(checks[0].arguments["path"], "shop")

    def test_run_tests_heuristic(self) -> None:
        checks = parse_verification_checks(self._task("run the unit tests"))
        self.assertIsNotNone(checks)

    def test_unrecognized_is_unavailable(self) -> None:
        self.assertIsNone(parse_verification_checks(self._task("look at it manually")))


class VerifyTaskTests(AgentTestCase):
    """Verification gates completion."""

    def setUp(self) -> None:
        super().setUp()
        self.mock_result = {"command": "pytest", "exit_code": 0, "stdout": "", "stderr": "",
                            "output_truncated": False, "timed_out": False}
        from coder_ai.tools.safe_command import CommandPlan

        self._plan = CommandPlan("pytest", ("pytest", "-q"), "pytest", False, 30.0)
        self._plan_patch = unittest.mock.patch(
            "coder_ai.agent.verification.plan_command", return_value=self._plan)
        self._patch = unittest.mock.patch(
            "coder_ai.agent.verification.run_planned",
            return_value=self.mock_result)
        self._plan_patch.start()
        self._patch.start()
        self.addCleanup(self._plan_patch.stop)
        self.addCleanup(self._patch.stop)

    def _capability(self) -> Capability:
        return Capability("test-model:1b", CAP_VERIFIED, "test", "verified for tests")

    def _run_t1(self, plans):
        client = ScriptedClient([
            reply(calls=[tool_call("list_files", path="shop")]),
            reply("ok"),
        ], "test-model:1b")
        return plans.run_task(
            "T1", OllamaProvider(client), "test-model:1b",
            builtin_registry(plans.context.workspace), lambda _: True, self._capability(),
            verify=True)

    def test_successful_run_verifies_and_completes(self) -> None:
        plans = self.approved()
        result = self._run_t1(plans)
        self.assertEqual(result.execution.status, EXEC_SUCCEEDED)
        self.assertIsNotNone(result.verification)
        assert result.verification is not None
        self.assertEqual(result.verification.status, VERIF_PASSED)
        task = plans.plan.task("T1")
        assert task is not None
        self.assertEqual(task.status, COMPLETED)
        assert task.completion is not None
        self.assertEqual(task.completion.by, SOURCE_VERIFICATION)

    def test_failed_exit_does_not_complete(self) -> None:
        self.mock_result["exit_code"] = 1
        plans = self.approved()
        result = self._run_t1(plans)
        assert result.verification is not None
        self.assertEqual(result.verification.status, VERIF_FAILED)
        self.assertEqual(plans.plan.task("T1").status, IN_PROGRESS)

    def test_timeout_is_failure(self) -> None:
        def _timeout(*_a, **_k):
            raise ToolTimeout("timed out")

        self._patch.stop()
        patch = unittest.mock.patch("coder_ai.agent.verification.run_planned", side_effect=_timeout)
        patch.start()
        self.addCleanup(patch.stop)
        plans = self.approved()
        result = self._run_t1(plans)
        assert result.verification is not None
        self.assertEqual(result.verification.status, VERIF_FAILED)
        self.assertFalse(result.verification.checks[0].passed)

    def test_manual_done_refused_without_override(self) -> None:
        plans = self.approved()
        plans.task_action("start", "T1")
        with self.assertRaises((PlanError, TransitionError)):
            plans.task_action("done", "T1", "looks good")

    def test_override_allows_done_and_audits(self) -> None:
        plans = self.approved()
        plans.task_action("start", "T1")
        task = plans.task_action("done", "T1", "checked myself", override_verification=True)
        self.assertEqual(task.status, COMPLETED)

    def test_unavailable_verification_blocks_completion(self) -> None:
        from dataclasses import replace

        plans = self.approved()
        task = plans.plan.task("T1")
        assert task is not None
        plan = replace(plans.plan, tasks=tuple(
            replace(task, verification="manual visual check only")
            if t.id == task.id else t for t in plans.plan.tasks))
        plans._save(plan)
        result = self._run_t1(plans)
        assert result.verification is not None
        self.assertEqual(result.verification.status, VERIF_UNAVAILABLE)
        self.assertEqual(plans.plan.task("T1").status, IN_PROGRESS)

    def test_no_verify_flag_skips_checks(self) -> None:
        plans = self.approved()
        result = plans.run_task(
            "T1", OllamaProvider(ScriptedClient([
                reply(calls=[tool_call("list_files", path="shop")]), reply("ok")],
                                 "test-model:1b")),
            "test-model:1b", builtin_registry(plans.context.workspace), lambda _: True,
            self._capability(), verify=False)
        self.assertIsNone(result.verification)
        self.assertEqual(plans.plan.task("T1").status, IN_PROGRESS)

    def test_cancel_during_verify(self) -> None:
        from coder_ai.agent.schema import EXEC_SUCCEEDED, TaskExecution, VERIF_CANCELLED

        cancel = threading.Event()
        cancel.set()
        plans = self.approved()
        task = plans.plan.task("T1")
        assert task is not None
        from dataclasses import replace
        from coder_ai.agent.schema import now as ts

        execution = TaskExecution("r", "task-t1-abc", ts(), ts(), EXEC_SUCCEEDED, 1, "ok")
        plan = replace(plans.plan, tasks=tuple(
            replace(task, status=IN_PROGRESS, execution=execution)
            if t.id == task.id else t for t in plans.plan.tasks))
        plans._save(plan)
        result = verify_task(plans.plan, "T1", plans.context.workspace, cancel=cancel,
                             auto_complete=False)
        self.assertEqual(result.verification.status, VERIF_CANCELLED)


if __name__ == "__main__":
    unittest.main()