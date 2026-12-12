"""Phase 6.1: Claude Code prompt-only reviewer (ADR-031)."""

from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from coder_ai.providers.claude_code.reviewer import ReviewerError

import audit_isolation  # noqa: F401

from coder_ai.providers.claude_code.environment import claude_code_environment
from coder_ai.providers.claude_code.invoke import build_review_argv, run_review_cli
from coder_ai.providers.claude_code.probe import locate_claude, probe_claude_cli, validate_invocation_argv
from coder_ai.providers.claude_code.reviewer import create_claude_code_reviewer
from coder_ai.providers.egress_gate import EgressGate, gate_operational, set_gate_operational
from coder_ai.review.findings import ReviewParseError, parse_findings_payload
from coder_ai.review.packet import ReviewPacket
from test_audit_integration import Journaled

_HELP = """
-p, --print
--tools
--setting-sources
--no-session-persistence
--output-format
--strict-mcp-config
--permission-prompts
"""


class ClaudeCodeReviewerTests(Journaled):
    """Reviewer obeys egress, audit and argv boundaries."""

    def setUp(self) -> None:
        super().setUp()
        self._previous_gate = gate_operational()
        set_gate_operational(True)

    def tearDown(self) -> None:
        set_gate_operational(self._previous_gate)
        super().tearDown()

    def _fake_claude(self, directory: Path) -> Path:
        script = directory / "claude"
        script.write_text(
            "#!/bin/sh\n"
            'if [ "$1" = "--version" ]; then echo "claude-test 9.9.9"; exit 0; fi\n'
            'if [ "$1" = "--help" ]; then cat <<EOF\n' + _HELP + "\nEOF\n exit 0; fi\n"
            'if [ "$1" = "-p" ]; then echo \'{"findings":[]}\'; exit 0; fi\n'
            "exit 1\n",
            encoding="utf-8",
        )
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
        return script

    def test_probe_enables_when_help_ok(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            binary = self._fake_claude(Path(tmp))
            probe = probe_claude_cli(str(binary))
            self.assertTrue(probe.enabled)
            self.assertEqual(probe.version, "claude-test 9.9.9")

    def test_probe_disabled_when_help_missing_flags(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "claude"
            script.write_text("#!/bin/sh\necho no flags\n", encoding="utf-8")
            script.chmod(script.stat().st_mode | stat.S_IEXEC)
            probe = probe_claude_cli(str(script))
            self.assertFalse(probe.enabled)

    def test_environment_strips_anthropic_key(self) -> None:
        env = claude_code_environment({"HOME": "/tmp/h", "ANTHROPIC_API_KEY": "sk-test", "USER": "u"})
        self.assertEqual(env.get("HOME"), "/tmp/h")
        self.assertNotIn("ANTHROPIC_API_KEY", env)

    def test_build_review_argv_forbids_bare(self) -> None:
        argv = build_review_argv("/bin/claude", "hello")
        self.assertIn("--tools", argv)
        self.assertIn("", argv)
        self.assertIn("user", argv)
        with self.assertRaises(ValueError):
            validate_invocation_argv(["claude", "--bare", "-p", "x"])

    def test_findings_parser(self) -> None:
        payload = json.dumps({"findings": [{"severity": "warn", "claim": "check this"}]})
        parsed = parse_findings_payload(payload)
        self.assertEqual(len(parsed.findings), 1)
        with self.assertRaises(ReviewParseError):
            parse_findings_payload("{}")

    def test_review_with_egress_and_audit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            binary = self._fake_claude(Path(tmp))
            probe = probe_claude_cli(str(binary))
            reviewer = create_claude_code_reviewer(lambda _view: True, probe=probe)
            packet = ReviewPacket(title="t", body="body")
            result = reviewer.review(packet)
            self.assertEqual(len(result.findings.findings), 0)
            types = [event["type"] for event in self.records()]
            self.assertIn("review.requested", types)
            self.assertIn("egress.requested", types)
            self.assertIn("review.completed", types)

    def test_review_refused_without_approver(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            binary = self._fake_claude(Path(tmp))
            probe = probe_claude_cli(str(binary))
            reviewer = create_claude_code_reviewer(None, probe=probe)
            with self.assertRaises(ReviewerError):
                reviewer.review(ReviewPacket(title="t", body="x"))

    @mock.patch("coder_ai.providers.claude_code.invoke.run_bounded")
    def test_run_review_cli_uses_temp_cwd(self, run_bounded: mock.Mock) -> None:
        from coder_ai.tools.bounded_process import BoundedOutput

        run_bounded.return_value = BoundedOutput(0, b'{"findings":[]}', b"", False, False)
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / "claude"
            binary.write_text("#!/bin/sh\n", encoding="utf-8")
            run_review_cli(str(binary), "prompt", environ={"HOME": tmp})
        _argv, cwd, env, _timeout = run_bounded.call_args[0]
        self.assertTrue(str(cwd).startswith(tempfile.gettempdir()))
        self.assertNotEqual(Path(cwd), Path.cwd())
        self.assertNotIn("ANTHROPIC_API_KEY", env)


class LocateClaudeTests(unittest.TestCase):
    def test_locate_none_when_missing(self) -> None:
        self.assertIsNone(locate_claude("/nonexistent/claude"))


if __name__ == "__main__":
    unittest.main()