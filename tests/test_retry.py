"""Phase 7.2: failure classification and bounded retries."""

from __future__ import annotations

import unittest
import unittest.mock

import audit_isolation  # noqa: F401

from coder_ai.agent.failure import (
    FailureClassification,
    classify_execution_failure,
    classify_for_task,
    classify_plan_state_error,
    classify_verification_failure,
)
from coder_ai.agent.retry_policy import (
    MAX_AUTOMATIC_RETRIES,
    clear_execution_for_retry,
    decide_automatic_retry,
)
from coder_ai.agent.runner import TaskRunResult
from coder_ai.agent.schema import (
    EXEC_CANCELLED,
    EXEC_FAILED,
    EXEC_SUCCEEDED,
    VERIF_FAILED,
    TaskExecution,
    TaskVerification,
    VerificationCheckResult,
    now,
)
from coder_ai.tools.results import STATUS_REJECTED, STATUS_SUCCESS, ToolResult
from coder_ai.tools.session import TurnOutcome
from test_agent import AgentTestCase, PlanningOllama
from test_tools import ScriptedClient, reply


class FailureClassificationTests(unittest.TestCase):
    """Deterministic failure categories."""

    def _result(
        self,
        status: str,
        *,
        tool_calls: int = 0,
        outcome: TurnOutcome | None = None,
        error: str | None = None,
    ) -> TaskRunResult:
        execution = TaskExecution(
            "r1", "task-t1-abcd", now(), now(), status, tool_calls, "summary")
        return TaskRunResult(None, "T1", outcome, execution, error)

    def test_policy_denial_from_tool_result(self) -> None:
        outcome = TurnOutcome(results=[ToolResult("write_file", STATUS_REJECTED)])
        failure = classify_execution_failure(self._result(EXEC_FAILED, outcome=outcome))
        self.assertEqual(failure.category, "policy_denial")
        self.assertFalse(failure.retryable)

    def test_provider_error_without_tools_is_retryable(self) -> None:
        outcome = TurnOutcome(error="Ollama request failed: connection reset")
        failure = classify_execution_failure(
            self._result(EXEC_FAILED, outcome=outcome))
        self.assertEqual(failure.category, "provider_execution_error")
        self.assertTrue(failure.retryable)

    def test_provider_error_after_tools_not_retryable(self) -> None:
        outcome = TurnOutcome(
            error="Ollama request failed: connection reset",
            results=[ToolResult("list_files", STATUS_SUCCESS)],
        )
        failure = classify_for_task(
            unittest.mock.MagicMock(),
            self._result(EXEC_FAILED, tool_calls=1, outcome=outcome),
        )
        self.assertFalse(failure.retryable)

    def test_cancelled_not_retryable(self) -> None:
        failure = classify_execution_failure(self._result(EXEC_CANCELLED))
        self.assertEqual(failure.category, "task_cancelled")

    def test_verification_failure_category(self) -> None:
        record = TaskVerification(
            now(), now(), VERIF_FAILED,
            (VerificationCheckResult("pytest", 1, False, False, False),),
            "failed", False, None,
        )
        failure = classify_verification_failure(record)
        self.assertEqual(failure.category, "verification_failure")

    def test_plan_state_interrupted(self) -> None:
        failure = classify_plan_state_error("Task has an interrupted run.")
        self.assertEqual(failure.category, "interrupted_execution")


class RetryPolicyTests(unittest.TestCase):
    """Retry limits and eligibility."""

    def test_safe_failure_retries_until_limit(self) -> None:
        from dataclasses import replace

        from coder_ai.agent.schema import Task, TaskRetryState

        base = unittest.mock.MagicMock(spec=Task)
        base.retry_state = None
        classification = FailureClassification(
            "provider_execution_error", True, "test")
        decision = decide_automatic_retry(classification, base, allow_retry=True)
        self.assertEqual(decision.action, "retry")

        base.retry_state = TaskRetryState(MAX_AUTOMATIC_RETRIES, "provider_execution_error", now())
        decision = decide_automatic_retry(classification, base, allow_retry=True)
        self.assertEqual(decision.action, "stop")
        self.assertEqual(decision.reason, "retry_limit")

    def test_policy_denial_never_retries(self) -> None:
        task = unittest.mock.MagicMock()
        task.retry_state = None
        classification = FailureClassification("policy_denial", False, "denied")
        decision = decide_automatic_retry(classification, task, allow_retry=True)
        self.assertEqual(decision.action, "stop")


class RetryIntegrationTests(AgentTestCase):
    """Execution retry loop without provider switching."""

    def setUp(self) -> None:
        super().setUp()
        from coder_ai.tools.safe_command import CommandPlan

        self._cmd_patch = unittest.mock.patch(
            "coder_ai.agent.verification.run_planned",
            return_value={"command": "pytest", "exit_code": 0, "stdout": "", "stderr": "",
                          "output_truncated": False, "timed_out": False})
        self._plan_patch = unittest.mock.patch(
            "coder_ai.agent.verification.plan_command",
            return_value=CommandPlan("pytest", ("pytest", "-q"), "pytest", False, 30.0))
        self._cmd_patch.start()
        self._plan_patch.start()
        self.addCleanup(self._cmd_patch.stop)
        self.addCleanup(self._plan_patch.stop)

    def test_retryable_provider_failure_then_success(self) -> None:
        from coder_ai.providers.base import ProviderError
        from coder_ai.providers.ollama import OllamaProvider
        from coder_ai.tools.capability import CAP_VERIFIED, Capability
        from test_tools import ScriptedClient

        plans = self.approved()
        client = ScriptedClient([ProviderError("connection reset"), reply("Finished on retry.")])
        provider = OllamaProvider(client)
        capability = Capability("test-model:1b", CAP_VERIFIED, "t", "ok")
        registry = __import__("coder_ai.tools.builtin", fromlist=["builtin_registry"]).builtin_registry(
            plans.context.workspace)
        result = plans.run_task(
            "T1", provider, "test-model:1b", registry, lambda _request: True,
            capability, verify=False)
        self.assertEqual(result.execution.status, EXEC_SUCCEEDED)
        self.assertGreaterEqual(result.retry_rounds, 1)
        task = result.plan.task("T1")
        assert task is not None
        self.assertGreaterEqual(task.retry_state.retries_used if task.retry_state else 0, 1)

    def test_no_retry_when_disabled_flag(self) -> None:
        from coder_ai.providers.base import ProviderError
        from coder_ai.providers.ollama import OllamaProvider
        from coder_ai.tools.capability import CAP_VERIFIED, Capability

        plans = self.approved()
        client = ScriptedClient([ProviderError("down"), reply("ok")])
        provider = OllamaProvider(client)
        capability = Capability("test-model:1b", CAP_VERIFIED, "t", "ok")
        registry = __import__("coder_ai.tools.builtin", fromlist=["builtin_registry"]).builtin_registry(
            plans.context.workspace)
        result = plans.run_task(
            "T1", provider, "test-model:1b", registry, lambda _request: True,
            capability, verify=False, allow_retry=False)
        self.assertEqual(result.execution.status, EXEC_FAILED)
        self.assertEqual(result.retry_rounds, 0)