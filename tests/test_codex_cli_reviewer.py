"""Phase 6.2: OpenAI Codex CLI prompt-only reviewer (ADR-035)."""

from __future__ import annotations

import json
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import audit_isolation  # noqa: F401

from coder_ai.providers.codex_cli.environment import codex_cli_environment
from coder_ai.providers.codex_cli.invoke import build_review_argv, run_review_cli
from coder_ai.providers.codex_cli.output import extract_agent_text, parse_codex_findings
from coder_ai.providers.codex_cli.probe import probe_codex_cli, validate_invocation_argv
from coder_ai.providers.codex_cli.reviewer import create_codex_cli_reviewer
from coder_ai.providers.egress_gate import gate_operational, set_gate_operational
from coder_ai.review.base import ReviewerError
from coder_ai.review.findings import ReviewParseError
from coder_ai.review.packet import ReviewPacket
from test_audit_integration import Journaled

_TOP_HELP = "\nexec\n"
_EXEC_HELP = """
--sandbox
--json
--ignore-user-config
--ephemeral
read-only
"""


class CodexCliReviewerTests(Journaled):
    """Codex reviewer obeys egress, audit and argv boundaries."""

    def setUp(self) -> None:
        super().setUp()
        self._previous_gate = gate_operational()
        set_gate_operational(True)

    def tearDown(self) -> None:
        set_gate_operational(self._previous_gate)
        super().tearDown()

    def _fake_codex(self, directory: Path, *, logged_in: bool = True) -> Path:
        script = directory / "codex"
        auth_exit = "0" if logged_in else "1"
        findings = json.dumps({"findings": []})
        jsonl = json.dumps(
            {"type": "item.completed", "item": {"type": "agent_message", "text": findings}},
        )
        script.write_text(
            "#!/bin/sh\n"
            'if [ "$1" = "--version" ]; then echo "codex-test 1.2.3"; exit 0; fi\n'
            'if [ "$1" = "--help" ]; then printf "%s" "' + _TOP_HELP.replace('"', '\\"') + '"; exit 0; fi\n'
            'if [ "$1" = "login" ] && [ "$2" = "status" ]; then exit ' + auth_exit + "; fi\n"
            'if [ "$1" = "exec" ]; then\n'
            '  if [ "$2" = "--help" ]; then printf "%s" "' + _EXEC_HELP.replace('"', '\\"').replace("\n", "\\n") + '"; exit 0; fi\n'
            f'  echo \'{jsonl}\'; exit 0; fi\n'
            "exit 1\n",
            encoding="utf-8",
        )
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
        return script

    def test_probe_enables_when_help_and_login_ok(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            binary = self._fake_codex(Path(tmp))
            probe = probe_codex_cli(str(binary))
            self.assertTrue(probe.enabled)
            self.assertEqual(probe.version, "codex-test 1.2.3")

    def test_probe_disabled_when_not_logged_in(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            binary = self._fake_codex(Path(tmp), logged_in=False)
            probe = probe_codex_cli(str(binary))
            self.assertFalse(probe.enabled)
            self.assertIn("login", probe.reason.lower())

    def test_environment_strips_openai_key(self) -> None:
        env = codex_cli_environment({"HOME": "/tmp/h", "OPENAI_API_KEY": "sk-test", "USER": "u"})
        self.assertEqual(env.get("HOME"), "/tmp/h")
        self.assertNotIn("OPENAI_API_KEY", env)

    def test_build_review_argv_forbids_yolo(self) -> None:
        argv = build_review_argv("/bin/codex", "hello")
        self.assertEqual(argv[1], "exec")
        self.assertIn("read-only", argv)
        with self.assertRaises(ValueError):
            validate_invocation_argv(["codex", "exec", "--yolo", "x"])
        with self.assertRaises(ValueError):
            validate_invocation_argv(["codex", "exec", "--sandbox", "workspace-write", "x"])

    def test_parse_codex_jsonl(self) -> None:
        payload = json.dumps({"findings": [{"severity": "info", "claim": "ok"}]})
        line = json.dumps(
            {"type": "item.completed", "item": {"type": "agent_message", "text": payload}},
        )
        text = extract_agent_text(line + "\n")
        parsed = parse_codex_findings(line + "\n")
        self.assertEqual(len(parsed.findings), 1)
        with self.assertRaises(ReviewParseError):
            parse_codex_findings("not json at all\n")

    def test_review_with_egress_and_audit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            binary = self._fake_codex(Path(tmp))
            probe = probe_codex_cli(str(binary))
            reviewer = create_codex_cli_reviewer(lambda _view: True, probe=probe)
            result = reviewer.review(ReviewPacket(title="t", body="body"))
            self.assertEqual(len(result.findings.findings), 0)
            types = [event["type"] for event in self.records()]
            self.assertIn("review.requested", types)
            self.assertIn("egress.requested", types)
            self.assertIn("review.completed", types)

    def test_review_refused_without_approver(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            binary = self._fake_codex(Path(tmp))
            probe = probe_codex_cli(str(binary))
            reviewer = create_codex_cli_reviewer(None, probe=probe)
            with self.assertRaises(ReviewerError):
                reviewer.review(ReviewPacket(title="t", body="x"))

    @mock.patch("coder_ai.providers.codex_cli.invoke.run_bounded")
    def test_run_review_cli_uses_temp_cwd(self, run_bounded: mock.Mock) -> None:
        from coder_ai.tools.bounded_process import BoundedOutput

        run_bounded.return_value = BoundedOutput(0, b"", b"", False, False)
        run_review_cli("/bin/codex", "prompt")
        run_bounded.assert_called_once()
        work_dir = run_bounded.call_args[0][1]
        self.assertIn("coder-ai-codex-review", work_dir)


if __name__ == "__main__":
    unittest.main()