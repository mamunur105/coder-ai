"""Phase 6.3: Google Gemini CLI prompt-only reviewer (ADR-036)."""

from __future__ import annotations

import json
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import audit_isolation  # noqa: F401

from coder_ai.providers.gemini_cli.constants import AUTH_PROBE_PROMPT
from coder_ai.providers.gemini_cli.environment import gemini_cli_environment
from coder_ai.providers.gemini_cli.invoke import build_review_argv, run_review_cli, validate_invocation_argv
from coder_ai.providers.gemini_cli.output import parse_gemini_json
from coder_ai.providers.gemini_cli.probe import locate_gemini, probe_gemini_cli
from coder_ai.providers.gemini_cli.reviewer import create_gemini_cli_reviewer
from coder_ai.providers.egress_gate import gate_operational, set_gate_operational
from coder_ai.review.base import ReviewerError
from coder_ai.review.findings import ReviewParseError
from coder_ai.review.packet import ReviewPacket
from test_audit_integration import Journaled

_HELP = """
--prompt
--approval-mode
plan
--output-format
json
--extensions
none
"""


class GeminiCliReviewerTests(Journaled):
    """Gemini reviewer obeys egress, audit and argv boundaries."""

    def setUp(self) -> None:
        super().setUp()
        self._previous_gate = gate_operational()
        set_gate_operational(True)

    def tearDown(self) -> None:
        set_gate_operational(self._previous_gate)
        super().tearDown()

    def _fake_gemini(self, directory: Path, *, logged_in: bool = True) -> Path:
        script = directory / "gemini"
        findings = json.dumps({"findings": []})
        payload = json.dumps({
            "response": findings,
            "stats": {"files": {"totalLinesAdded": 0, "totalLinesRemoved": 0}},
        })
        auth_fail = json.dumps({"error": {"type": "AuthError", "message": "not logged in"}})
        logged_flag = "0" if logged_in else "1"
        script.write_text(
            "#!/bin/sh\n"
            'LOGGED_IN=' + logged_flag + "\n"
            'if [ "$1" = "-v" ]; then echo "0.70.0"; exit 0; fi\n'
            'if [ "$1" = "--help" ]; then printf "%s" "' + _HELP.replace('"', '\\"') + '"; exit 0; fi\n'
            'if [ "$1" = "-p" ]; then\n'
            '  if [ "$LOGGED_IN" = "1" ]; then echo \'' + auth_fail + "'; exit 1; fi\n"
            '  echo \'' + payload.replace("'", "'\\''") + "'; exit 0; fi\n"
            "exit 1\n",
            encoding="utf-8",
        )
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
        return script

    def test_probe_enables_when_help_and_auth_ok(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            binary = self._fake_gemini(Path(tmp))
            probe = probe_gemini_cli(str(binary))
            self.assertTrue(probe.enabled)
            self.assertEqual(probe.version, "0.70.0")

    def test_probe_disabled_when_not_logged_in(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            binary = self._fake_gemini(Path(tmp), logged_in=False)
            probe = probe_gemini_cli(str(binary))
            self.assertFalse(probe.enabled)
            self.assertIn("logged in", probe.reason.lower())

    def test_environment_strips_gemini_key(self) -> None:
        env = gemini_cli_environment({"HOME": "/tmp/h", "GEMINI_API_KEY": "k", "USER": "u"})
        self.assertEqual(env.get("HOME"), "/tmp/h")
        self.assertNotIn("GEMINI_API_KEY", env)

    def test_build_review_argv_uses_plan_mode_and_no_extensions(self) -> None:
        argv = build_review_argv("/bin/gemini", "hello")
        self.assertIn("--approval-mode", argv)
        self.assertIn("plan", argv)
        self.assertIn("-e", argv)
        self.assertIn("none", argv)
        with self.assertRaises(ValueError):
            validate_invocation_argv(["gemini", "-y", "-p", "x"])

    def test_auth_probe_argv_uses_probe_prompt(self) -> None:
        argv = build_review_argv("/bin/gemini", AUTH_PROBE_PROMPT)
        self.assertIn(AUTH_PROBE_PROMPT, argv)

    def test_parse_gemini_json_and_malformed(self) -> None:
        inner = json.dumps({"findings": [{"severity": "info", "claim": "ok"}]})
        outer = json.dumps({"response": inner, "stats": {"files": {"totalLinesAdded": 0}}})
        parsed = parse_gemini_json(outer)
        self.assertEqual(len(parsed.findings), 1)
        with self.assertRaises(ReviewParseError):
            parse_gemini_json('{"error":{"type":"AuthError","message":"x"}}')
        with self.assertRaises(ReviewParseError):
            parse_gemini_json('{"response":"x","warnings":["blocked"]}')

    def test_review_with_egress_and_audit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            binary = self._fake_gemini(Path(tmp))
            probe = probe_gemini_cli(str(binary))
            reviewer = create_gemini_cli_reviewer(lambda _view: True, probe=probe)
            result = reviewer.review(ReviewPacket(title="t", body="body"))
            self.assertEqual(len(result.findings.findings), 0)
            types = [event["type"] for event in self.records()]
            self.assertIn("review.requested", types)
            self.assertIn("egress.requested", types)
            self.assertIn("review.completed", types)

    def test_review_refused_without_approver(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            binary = self._fake_gemini(Path(tmp))
            probe = probe_gemini_cli(str(binary))
            reviewer = create_gemini_cli_reviewer(None, probe=probe)
            with self.assertRaises(ReviewerError):
                reviewer.review(ReviewPacket(title="t", body="x"))

    @mock.patch("coder_ai.providers.gemini_cli.invoke.run_bounded")
    def test_run_review_cli_uses_temp_cwd_not_project(self, run_bounded: mock.Mock) -> None:
        from coder_ai.tools.bounded_process import BoundedOutput

        run_bounded.return_value = BoundedOutput(0, b"{}", b"", False, False)
        project = Path(tempfile.mkdtemp())
        sentinel = project / "unchanged.txt"
        sentinel.write_text("before", encoding="utf-8")
        before = sentinel.read_text(encoding="utf-8")
        run_review_cli("/bin/gemini", "prompt", environ={"HOME": str(project)})
        self.assertEqual(sentinel.read_text(encoding="utf-8"), before)
        _argv, cwd, env, _timeout = run_bounded.call_args[0]
        self.assertTrue(str(cwd).startswith(tempfile.gettempdir()))
        self.assertNotIn("GEMINI_API_KEY", env)

    @mock.patch("coder_ai.providers.gemini_cli.invoke.run_bounded")
    def test_timeout_fails_safely(self, run_bounded: mock.Mock) -> None:
        from coder_ai.tools.bounded_process import BoundedOutput

        run_bounded.return_value = BoundedOutput(None, b"", b"", True, False)
        with tempfile.TemporaryDirectory() as tmp:
            binary = self._fake_gemini(Path(tmp))
            probe = probe_gemini_cli(str(binary))
            reviewer = create_gemini_cli_reviewer(lambda _view: True, probe=probe)
            with self.assertRaises(ReviewerError):
                reviewer.review(ReviewPacket(title="t", body="x"))


class LocateGeminiTests(unittest.TestCase):
    def test_locate_none_when_missing(self) -> None:
        self.assertIsNone(locate_gemini("/nonexistent/gemini"))


if __name__ == "__main__":
    unittest.main()