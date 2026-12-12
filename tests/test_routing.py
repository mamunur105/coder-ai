"""Phase 7.1: task analysis and provider/model routing."""

from __future__ import annotations

import unittest
from datetime import UTC, datetime
from unittest import mock

import audit_isolation  # noqa: F401

from coder_ai.agent.schema import Task
from coder_ai.audit import events as audit_events
from coder_ai.model_registry import ModelRegistry
from coder_ai.providers.base import ProviderInfo
from coder_ai.providers.ollama import OllamaProvider
from coder_ai.routing.analysis import analyze_task, classify_category, required_capabilities
from coder_ai.routing.audit import record_routing_decision
from coder_ai.routing.router import TaskRouter
from coder_ai.routing.types import ROUTING_REASONS, CAP_NATIVE_TOOL_CALLING
from coder_ai.tools.capability import CAP_VERIFIED, Capability
from test_audit_integration import Journaled
from test_tools import ScriptedClient


def _task(**overrides: object) -> Task:
    """Build a minimal valid task for routing tests."""
    now = datetime.now(UTC).replace(microsecond=0).isoformat()
    base = dict(
        id="T1",
        plan_id="plan-1",
        title="Add helper",
        description="Implement a small helper.",
        objective="Implement parse_json in utils.py",
        priority="medium",
        status="ready",
        depends_on=(),
        files=(),
        required_information=(),
        constraints=(),
        acceptance_criteria=("tests pass",),
        verification="run:pytest",
        complexity="medium",
        created_at=now,
        updated_at=now,
    )
    base.update(overrides)
    return Task(**base)  # type: ignore[arg-type]


class TaskAnalysisTests(unittest.TestCase):
    """Deterministic classification."""

    def test_implementation_requires_tools(self) -> None:
        task = _task()
        analysis = analyze_task(task)
        self.assertEqual(analysis.category, "implementation")
        self.assertEqual(analysis.role, "executor")
        self.assertIn(CAP_NATIVE_TOOL_CALLING, analysis.required_capabilities)

    def test_review_task_is_reviewer_role(self) -> None:
        task = _task(
            title="Code review",
            objective="Code review: check auth changes",
            description="Review the diff for security issues.",
            verification="",
        )
        self.assertEqual(classify_category(task), "review")
        analysis = analyze_task(task)
        self.assertEqual(analysis.role, "reviewer")
        caps = required_capabilities(task, role="reviewer", category="review")
        self.assertEqual(caps, ("external_review_cli",))

    def test_verification_only_category(self) -> None:
        task = _task(
            title="Run tests",
            objective="Run the test suite and report results.",
            description="Execute pytest and report.",
            verification="run:pytest",
        )
        analysis = analyze_task(task)
        self.assertEqual(analysis.category, "verification")


class TaskRouterTests(Journaled):
    """Routing decisions and audit."""

    def setUp(self) -> None:
        super().setUp()
        client = ScriptedClient([], "test-model:1b")
        self.provider = OllamaProvider(client)
        self.registry = ModelRegistry(self.provider)
        self.capability = Capability("test-model:1b", CAP_VERIFIED, "runtime")
        self.model = "test-model:1b"

    def test_local_execution_selected(self) -> None:
        router = TaskRouter(self.registry, self.capability)
        task = _task()
        decision = router.route_execution(task, self.provider, self.model, self.capability)
        self.assertEqual(decision.outcome, "selected")
        self.assertEqual(decision.provider_id, "ollama")
        self.assertEqual(decision.reason, "local_executor_selected")

    def test_review_task_refuses_execution(self) -> None:
        router = TaskRouter(self.registry, self.capability)
        task = _task(objective="Code review: API layer", title="Review API")
        decision = router.route_execution(task, self.provider, self.model, self.capability)
        self.assertEqual(decision.outcome, "refused")
        self.assertEqual(decision.reason, "not_execution_task")

    def test_missing_tool_calling_refused(self) -> None:
        router = TaskRouter(self.registry)
        task = _task()
        cap = Capability(self.model, "text_only", "runtime")
        decision = router.route_execution(task, self.provider, self.model, cap)
        self.assertEqual(decision.outcome, "refused")
        self.assertEqual(decision.reason, "tool_calling_missing")

    def test_no_silent_provider_switch(self) -> None:
        """Non-local provider is refused, not rerouted."""
        info = ProviderInfo("cloud", "Cloud", local=False, endpoint="https://example")
        cloud = mock.Mock(spec=OllamaProvider)
        cloud.info = info
        router = TaskRouter(ModelRegistry(cloud))
        task = _task()
        decision = router.route_execution(
            task, cloud, "gpt", Capability("gpt", CAP_VERIFIED, "runtime"),
        )
        self.assertEqual(decision.outcome, "refused")
        self.assertEqual(decision.provider_id, "cloud")

    def test_routing_audit_event(self) -> None:
        router = TaskRouter(self.registry, self.capability)
        task = _task()
        decision = router.route_execution(task, self.provider, self.model, self.capability)
        record_routing_decision(decision, plan_id="plan-1", project_id="proj")
        types = [event["type"] for event in self.records()]
        self.assertIn("routing.decided", types)
        routing = next(event for event in self.records() if event["type"] == "routing.decided")
        self.assertEqual(routing["metadata"]["task"], "T1")
        self.assertNotIn("prompt", str(routing["metadata"]))

    @mock.patch("coder_ai.routing.reviewers.probe_claude_cli")
    @mock.patch("coder_ai.routing.reviewers.probe_codex_cli")
    @mock.patch("coder_ai.routing.reviewers.probe_gemini_cli")
    def test_gemini_not_auto_routed(self, gemini, codex, claude) -> None:
        claude.return_value = mock.Mock(enabled=False, reason="missing")
        codex.return_value = mock.Mock(enabled=False, reason="missing")
        gemini.return_value = mock.Mock(enabled=True, reason="")
        router = TaskRouter(self.registry, self.capability)
        task = _task(objective="Code review: security", title="Review")
        decision = router.route_review(task)
        self.assertEqual(decision.outcome, "no_match")
        self.assertEqual(decision.reason, "gemini_not_auto_routed")

    @mock.patch("coder_ai.routing.reviewers.probe_claude_cli")
    @mock.patch("coder_ai.routing.reviewers.probe_codex_cli")
    @mock.patch("coder_ai.routing.reviewers.probe_gemini_cli")
    def test_explicit_gemini_allowed_with_warning(self, gemini, codex, claude) -> None:
        for probe in (claude, codex, gemini):
            probe.return_value = mock.Mock(enabled=True, reason="")
        router = TaskRouter(self.registry, self.capability)
        task = _task(objective="Code review", title="Review")
        decision = router.route_review(task, reviewer_id="gemini-cli")
        self.assertEqual(decision.outcome, "selected")
        self.assertEqual(decision.reason, "reviewer_explicit_unverified")

    @mock.patch("coder_ai.routing.reviewers.probe_claude_cli")
    @mock.patch("coder_ai.routing.reviewers.probe_codex_cli")
    @mock.patch("coder_ai.routing.reviewers.probe_gemini_cli")
    def test_reviewer_never_executor(self, gemini, codex, claude) -> None:
        claude.return_value = mock.Mock(enabled=True, reason="")
        codex.return_value = mock.Mock(enabled=False, reason="")
        gemini.return_value = mock.Mock(enabled=False, reason="")
        router = TaskRouter(self.registry, self.capability)
        task = _task(objective="Code review", title="Review")
        exec_decision = router.route_execution(task, self.provider, self.model, self.capability)
        self.assertEqual(exec_decision.outcome, "refused")
        review_decision = router.route_review(task)
        self.assertEqual(review_decision.outcome, "selected")
        self.assertEqual(review_decision.reviewer_id, "claude-code")


class CatalogueSyncTests(unittest.TestCase):
    """Routing reason codes match the audit catalogue."""

    def test_routing_reasons_match_audit(self) -> None:
        self.assertEqual(ROUTING_REASONS, audit_events.ROUTING_REASONS)


if __name__ == "__main__":
    unittest.main()