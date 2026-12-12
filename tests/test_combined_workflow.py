"""Integration: execution, retry, verification, and AI review ordering."""

from __future__ import annotations

import stat
import tempfile
import json
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

import audit_isolation  # noqa: F401

from coder_ai.agent.schema import (
    VERIF_PASSED,
    TaskAiReview,
    TaskVerification,
    VerificationCheckResult,
    now,
)
from coder_ai.providers.base import ProviderError
from coder_ai.providers.claude_code.reviewer import create_claude_code_reviewer
from coder_ai.providers.egress_gate import gate_operational, set_gate_operational
from coder_ai.providers.ollama import OllamaProvider
from coder_ai.review.workflow import TaskReviewOutcome
from coder_ai.tools.capability import CAP_VERIFIED, Capability
from test_agent import AgentTestCase
from test_audit_integration import Journaled
from test_tools import ScriptedClient, reply


class CombinedWorkflowTests(Journaled, AgentTestCase):
    """End-to-end ordering without live network CLIs."""

    def setUp(self) -> None:
        Journaled.setUp(self)
        AgentTestCase.setUp(self)
        self._gate = gate_operational()
        set_gate_operational(True)
        from coder_ai.tools.safe_command import CommandPlan

        self._cmd_patch = mock.patch(
            "coder_ai.agent.verification.run_planned",
            return_value={"command": "pytest", "exit_code": 0, "stdout": "", "stderr": "",
                          "output_truncated": False, "timed_out": False})
        self._plan_patch = mock.patch(
            "coder_ai.agent.verification.plan_command",
            return_value=CommandPlan("pytest", ("pytest", "-q"), "pytest", False, 30.0))
        self._cmd_patch.start()
        self._plan_patch.start()
        self.addCleanup(self._cmd_patch.stop)
        self.addCleanup(self._plan_patch.stop)

    def tearDown(self) -> None:
        set_gate_operational(self._gate)
        AgentTestCase.tearDown(self)
        Journaled.tearDown(self)

    def test_verification_failure_blocks_review(self) -> None:
        plans = self.approved()
        client = ScriptedClient([reply("done")])
        capability = Capability("test-model:1b", CAP_VERIFIED, "t", "ok")
        registry = __import__("coder_ai.tools.builtin", fromlist=["builtin_registry"]).builtin_registry(
            plans.context.workspace)
        with mock.patch("coder_ai.agent.verification.run_planned", return_value={
            "command": "pytest", "exit_code": 1, "stdout": "", "stderr": "fail",
            "output_truncated": False, "timed_out": False,
        }):
            result = plans.run_task(
                "T1", OllamaProvider(client), "test-model:1b", registry,
                lambda _request: True, capability, ai_review=True,
                egress_approver=lambda _view: True)
        self.assertNotEqual(result.verification.status, VERIF_PASSED)
        self.assertIsNone(result.ai_review)

    def test_retry_succeeds_without_provider_switch(self) -> None:
        plans = self.approved()
        client = ScriptedClient([ProviderError("down"), reply("recovered")])
        capability = Capability("test-model:1b", CAP_VERIFIED, "t", "ok")
        registry = __import__("coder_ai.tools.builtin", fromlist=["builtin_registry"]).builtin_registry(
            plans.context.workspace)
        def fake_review(plan, task_id, workspace, settings, **kwargs):
            record = TaskAiReview(now(), now(), "passed", "claude-code", (), "mocked")
            return TaskReviewOutcome(plan, task_id, record)

        with mock.patch("coder_ai.review.workflow.review_plan_task", side_effect=fake_review) as review:
            result = plans.run_task(
                "T1", OllamaProvider(client), "test-model:1b", registry,
                lambda _request: True, capability, verify=True, ai_review=True,
                egress_approver=lambda _view: True)
            review.assert_called_once()
        self.assertEqual(result.execution.status, "succeeded")
        self.assertGreaterEqual(result.retry_rounds, 1)