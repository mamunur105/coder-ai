"""Phase 8.3: sequential multi-task coordination."""

from __future__ import annotations

import unittest
import unittest.mock

import audit_isolation  # noqa: F401

from coder_ai.agent.dependencies import DependencyGraph
from coder_ai.agent.schema import COMPLETED, FAILED, READY
from test_agent import AgentTestCase, two_tasks


class CoordinationOrderingTests(unittest.TestCase):
    """Dependency order and blocking rules."""

    def test_dependency_order_two_tasks(self) -> None:
        import json
        from coder_ai.agent.decomposer import parse_model_plan, build_tasks

        proposal = parse_model_plan(two_tasks())
        tasks, _ = build_tasks(proposal, "p", None, None)
        order = DependencyGraph(tasks).order()
        self.assertEqual(order.index("T1"), 0)
        self.assertLess(order.index("T1"), order.index("T2"))


class CoordinationIntegrationTests(AgentTestCase):
    """Coordinator skips and blocks without duplicate runs."""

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

    def test_completed_task_skipped_in_coordination(self) -> None:
        from coder_ai.coordination.coordinator import coordinate_plan_sequential
        from coder_ai.providers.base import ProviderError
        from coder_ai.providers.ollama import OllamaProvider
        from coder_ai.tools.capability import CAP_VERIFIED, Capability
        from test_tools import ScriptedClient, reply

        plans = self.approved()
        from dataclasses import replace

        plan = plans.plan
        task = plan.task("T1")
        assert task is not None
        plan = replace(
            plan,
            tasks=tuple(
                replace(task, status=COMPLETED) if item.id == "T1" else item
                for item in plan.tasks
            ),
        )
        plans._save(plan)

        client = ScriptedClient([reply("T2 done")])
        capability = Capability("test-model:1b", CAP_VERIFIED, "t", "ok")
        registry = __import__("coder_ai.tools.builtin", fromlist=["builtin_registry"]).builtin_registry(
            plans.context.workspace)
        outcome = coordinate_plan_sequential(
            plans, provider=OllamaProvider(client), model="test-model:1b",
            registry=registry, approver=lambda _request: True, capability=capability,
            verify=False)
        self.assertGreaterEqual(outcome.report.skipped, 1)
        self.assertEqual(outcome.report.attempted, 1)