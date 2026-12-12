"""Phase 4.5: allowlisted commands without a shell (ADR-026)."""

import os
import shutil
import stat
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import audit_isolation  # noqa: F401

from coder_ai.tools.bounded_process import KILL_WAIT_SECONDS, run_bounded
from coder_ai.tools.builtin.commands import command_tool_specs
from coder_ai.tools.executor import ToolExecutor, TurnState
from coder_ai.tools.permissions import PermissionLevel, deny_all
from coder_ai.tools.registry import ToolRegistry
from coder_ai.tools.results import STATUS_REJECTED, STATUS_SUCCESS, STATUS_TIMEOUT
from coder_ai.tools.safe_command import CommandError, plan_command, resolve_executable
from coder_ai.tools.schema import ToolCall, ToolSpec
from coder_ai.tools.workspace import Workspace
from test_audit_integration import Journaled

CANARY = "CANARY-COMMAND-OUTPUT"
POSIX = os.name == "posix"
SLEEP = shutil.which("sleep")
PYTHON3 = shutil.which("python3")


class BoundedProcessTests(unittest.TestCase):
    """A hanging process is killed with its process group."""

    @unittest.skipUnless(POSIX and SLEEP, "needs POSIX and sleep")
    def test_hanging_command_is_stopped(self) -> None:
        """run_bounded returns timed_out and the child does not keep running."""
        deadline = 0.35
        started = time.perf_counter()
        output = run_bounded([SLEEP, "30"], "/", {"PATH": os.path.dirname(SLEEP)}, deadline)
        elapsed = time.perf_counter() - started
        self.assertTrue(output.timed_out)
        self.assertLess(elapsed, deadline + KILL_WAIT_SECONDS + 1.0)


class CommandPlanTests(unittest.TestCase):
    """Allowlist planning refuses escapes and unknown commands."""

    def setUp(self) -> None:
        """Create a disposable project."""
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.workspace = Workspace(self.root)

    def test_unknown_command_is_refused(self) -> None:
        """Only allowlisted ids are accepted."""
        with self.assertRaises(CommandError):
            plan_command(self.workspace, {"command": "rm", "path": "."})

    @unittest.skipUnless(PYTHON3, "needs python3")
    def test_python_version_plan(self) -> None:
        """python_version resolves to an absolute trusted python3."""
        plan = plan_command(self.workspace, {"command": "python_version", "path": "."})
        self.assertEqual(plan.command_id, "python_version")
        self.assertTrue(plan.argv[0].startswith("/"))
        self.assertIn("python", Path(plan.argv[0]).name)

    def test_traversal_in_pytest_path_is_refused(self) -> None:
        """pytest path must stay inside the project."""
        with self.assertRaises(CommandError):
            plan_command(self.workspace, {"command": "pytest", "path": "../outside"})


class CommandExecutionTests(Journaled):
    """Approved commands run; denials and timeouts behave correctly."""

    def setUp(self) -> None:
        """Create a project and an executor with a recording approver."""
        super().setUp()
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.workspace = Workspace(self.root)
        self.asked: list = []
        self.registry = ToolRegistry()
        for spec in command_tool_specs(self.workspace):
            self.registry.register(spec)
        self.executor = ToolExecutor(self.registry, self._approve)
        self.addCleanup(self.executor.close)

    def _approve(self, request):
        """Record and approve every command request."""
        self.asked.append(request)
        return True

    def invoke(self, **arguments):
        """Execute run_project_command."""
        return self.executor.execute(ToolCall("run_project_command", arguments), TurnState())

    @unittest.skipUnless(PYTHON3, "needs python3")
    def test_python_version_runs_after_approval(self) -> None:
        """An approved command runs and records a protected run."""
        result = self.invoke(command="python_version")
        self.assertEqual(result.status, STATUS_SUCCESS)
        self.assertIn("Python", result.content["stdout"] + result.content["stderr"])
        self.assertEqual(len(self.asked), 1)
        self.assertEqual(self.asked[0].permission, PermissionLevel.COMMAND_REQUIRES_APPROVAL)
        self.assertIn("python", self.asked[0].impact)
        self.assertNotIn(CANARY, self.journal_text())
        self.assertEqual(self.outcomes("tool.protected_run"), ["requested", "succeeded"])
        self.assertEqual(self.records("policy.decided")[-1]["metadata"]["reason"],
                         "command_requires_approval")

    def test_denied_without_approver(self) -> None:
        """Nobody to approve: the command is rejected and never runs."""
        executor = ToolExecutor(self.registry)
        self.addCleanup(executor.close)
        result = executor.execute(
            ToolCall("run_project_command", {"command": "python_version"}), TurnState())
        self.assertEqual(result.status, STATUS_REJECTED)
        self.assertIn("nobody can approve", result.error)
        self.assertEqual(self.outcomes("tool.protected_run"), [])

    @unittest.skipUnless(POSIX and SLEEP, "needs POSIX sleep")
    def test_command_timeout_records_timed_out(self) -> None:
        """A command that hangs is stopped and recorded as timed_out."""
        sleep_path = resolve_executable("sleep", self.workspace.root)

        def hang(args):
            """Run sleep longer than the plan timeout."""
            from coder_ai.tools.safe_command import CommandPlan, run_planned
            plan = CommandPlan("sleep", (sleep_path, "20"), "sleep", False, 0.2)
            return run_planned(self.workspace, plan)

        registry = ToolRegistry()
        registry.register(ToolSpec(
            "run_project_command", "test", PermissionLevel.COMMAND_REQUIRES_APPROVAL,
            hang, timeout_seconds=5.0, prepare=lambda args: None,
            describe=lambda args: ("x", "y", "z")))
        executor = ToolExecutor(registry, lambda request: True)
        self.addCleanup(executor.close)
        result = executor.execute(ToolCall("run_project_command", {}), TurnState())
        self.assertEqual(result.status, STATUS_TIMEOUT)
        self.assertEqual(self.outcomes("tool.protected_run"), ["requested", "timed_out"])

    def test_prepare_refuses_missing_pytest(self) -> None:
        """If pytest is not on the restricted PATH, the call is rejected before asking."""
        with mock.patch("coder_ai.tools.safe_command._SEARCH_PATH", ("/bin",)):
            result = self.invoke(command="pytest", path=".")
        self.assertEqual(result.status, STATUS_REJECTED)
        self.assertEqual(self.asked, [])


if __name__ == "__main__":
    unittest.main()