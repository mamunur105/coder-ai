"""Phase 8.1: plan-task AI reviewer workflow."""

from __future__ import annotations

import json
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import audit_isolation  # noqa: F401

from coder_ai.providers.egress_gate import EgressGate, gate_operational, set_gate_operational
from coder_ai.providers.claude_code.reviewer import create_claude_code_reviewer
from coder_ai.review.config import AUTO_PROVIDER, ReviewerSettings, load_reviewer_settings
from coder_ai.review.findings import ReviewParseError, parse_findings_payload
from coder_ai.review.workflow import ReviewWorkflowError, run_task_ai_review
from coder_ai.agent.schema import VERIF_PASSED, TaskVerification, VerificationCheckResult, now
from dataclasses import replace

from test_agent import AgentTestCase
from test_audit_integration import Journaled


class FindingsSchemaTests(unittest.TestCase):
    """Structured findings parsing and validation."""

    def test_full_schema_parses(self) -> None:
        payload = json.dumps({
            "findings": [{
                "id": "SEC-1",
                "severity": "warn",
                "category": "security",
                "title": "Missing check",
                "explanation": "Explain",
                "remediation": "Add test",
                "confidence": "medium",
            }],
        })
        parsed = parse_findings_payload(payload)
        self.assertEqual(parsed.findings[0].finding_id, "SEC-1")
        self.assertEqual(parsed.findings[0].category, "security")

    def test_legacy_claim_still_works(self) -> None:
        payload = '{"findings": [{"severity": "info", "claim": "Looks fine"}]}'
        parsed = parse_findings_payload(payload)
        self.assertEqual(parsed.findings[0].title, "Looks fine")

    def test_malformed_output_rejected(self) -> None:
        with self.assertRaises(ReviewParseError):
            parse_findings_payload('{"findings": [{"severity": "nope"}]}')


class ReviewWorkflowTests(Journaled, AgentTestCase):
    """Ordering, egress and task integration."""

    def setUp(self) -> None:
        Journaled.setUp(self)
        AgentTestCase.setUp(self)
        self._gate = gate_operational()
        set_gate_operational(True)

    def tearDown(self) -> None:
        set_gate_operational(self._gate)
        AgentTestCase.tearDown(self)
        Journaled.tearDown(self)

    def _verified_plan(self):
        plans = self.approved()
        task = plans.plan.task("T1")
        assert task is not None
        verification = TaskVerification(
            now(), now(), VERIF_PASSED,
            (VerificationCheckResult("pytest", 0, False, False, True),),
            "passed", False, None,
        )
        updated = replace(task, verification_record=verification)
        plan = replace(plans.plan, tasks=tuple(
            updated if item.id == task.id else item for item in plans.plan.tasks))
        plans._save(plan)
        return plans

    def _fake_claude(self, directory: Path, body: str) -> Path:
        help_text = (
            "-p, --print\n--tools\n--setting-sources\n--no-session-persistence\n"
            "--output-format\n--strict-mcp-config\n--permission-prompts\n"
        )
        script = directory / "claude"
        script.write_text(
            "#!/bin/sh\n"
            'if [ "$1" = "--version" ]; then echo "claude-test 9.9.9"; exit 0; fi\n'
            f'if [ "$1" = "--help" ]; then printf "%s" "{help_text}"; exit 0; fi\n'
            f'if [ "$1" = "-p" ]; then printf "%s" {json.dumps(body)}; exit 0; fi\n'
            "exit 1\n",
            encoding="utf-8",
        )
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
        return script

    def test_verification_required_before_review(self) -> None:
        plans = self.approved()
        with self.assertRaises(ReviewWorkflowError):
            plans.run_ai_review("T1", egress_approver=lambda _view: True)

    def test_review_after_verification_stores_findings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            body = json.dumps({"findings": [{"severity": "info", "claim": "ok"}]})
            binary = self._fake_claude(Path(tmp), body)
            reviewer = create_claude_code_reviewer(
                lambda _view: True,
                executable=str(binary),
            )
            plans = self._verified_plan()
            outcome = run_task_ai_review(
                plans.plan,
                "T1",
                plans.context.workspace.root,
                reviewer,
                provider_id="claude-code",
                project_id=plans.context.project_id,
            )
            task = outcome.plan.task("T1")
            assert task is not None and task.ai_review is not None
            self.assertEqual(task.ai_review.status, "passed")
            self.assertEqual(len(task.ai_review.findings), 1)

    def test_gemini_not_auto_selected(self) -> None:
        from coder_ai.routing.router import TaskRouter

        plans = self._verified_plan()
        task = plans.plan.task("T1")
        assert task is not None
        review_task = replace(
            task,
            title="Code review only",
            objective="Perform a read-only code review of the changes.",
        )
        router = TaskRouter(mock.MagicMock())
        decision = router.route_review(review_task)
        self.assertNotEqual(decision.reviewer_id, "gemini-cli")

    def test_verification_failure_blocks_ai_review_in_workflow(self) -> None:
        plans = self.approved()
        task = plans.plan.task("T1")
        assert task is not None
        verification = TaskVerification(
            now(), now(), "failed",
            (VerificationCheckResult("pytest", 1, False, False, False),),
            "failed", False, None,
        )
        updated = replace(task, verification_record=verification)
        plan = replace(plans.plan, tasks=(updated,))
        with self.assertRaises(ReviewWorkflowError):
            run_task_ai_review(
                plan, "T1", plans.context.workspace.root,
                mock.MagicMock(), provider_id="claude-code", project_id="p",
            )


class ReviewerConfigTests(unittest.TestCase):
    """Configuration parsing."""

    def test_defaults(self) -> None:
        with mock.patch("coder_ai.review.config.config_path", return_value=Path("/no/file")):
            settings = load_reviewer_settings()
        self.assertFalse(settings.enabled)
        self.assertEqual(settings.provider, AUTO_PROVIDER)