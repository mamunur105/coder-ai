"""Tests for project tools in the Textual UI, using mocked Ollama replies."""

import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import audit_isolation  # noqa: F401  Keeps tests off the real audit journal.

from coder_ai.config.settings import Settings
from coder_ai.providers.ollama import OllamaProvider
from coder_ai.tools import CapabilityGate, ParamSpec, PermissionLevel, ToolRuntime, ToolSpec, Workspace
from coder_ai.tools.builtin import builtin_registry
from coder_ai.tools.capability import CAP_TEXT_ONLY, CAP_VERIFIED, Capability
from coder_ai.ui.app import CoderApp
from coder_ai.ui.approval import ApprovalScreen
from test_tools import ScriptedClient, reply, tool_call

MODEL = "test-model:1b"


class FixedGate(CapabilityGate):
    """A gate that returns a fixed result, or None to force verification."""

    def __init__(self, state: str | None, verify_state: str = CAP_VERIFIED) -> None:
        """Store the known state and the result a fresh check would return."""
        super().__init__(None)
        self.state = state
        self.verify_state = verify_state
        self.verified: list[str] = []

    def known(self, model: str, digest: str | None, provider_id: str = "ollama") -> Capability | None:
        """Return the fixed known state."""
        return Capability(model, self.state, "stored") if self.state else None

    def verify(self, client, model: str, digest: str | None, ollama_version=None) -> Capability:
        """Record a fresh check."""
        self.verified.append(model)
        self.state = self.verify_state
        return Capability(model, self.verify_state, "runtime")


class ToolUITestCase(unittest.IsolatedAsyncioTestCase):
    """Build apps with a temporary project and scripted Ollama."""

    def setUp(self) -> None:
        """Create a temporary project folder."""
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.project = Path(self._tmp.name) / "project"
        self.project.mkdir()
        (self.project / "main.py").write_text("print('hi')\n")
        self.written: list[dict] = []

    def record_write(self, args: dict) -> dict:
        """A protected test tool's handler; records that it ran."""
        self.written.append(args)
        return {"written": args["text"]}

    def app(self, gate: FixedGate, replies: list, protected: bool = False,
            destructive: bool = False) -> CoderApp:
        """Return an app with tools for the temporary project."""
        workspace = Workspace(self.project)
        registry = builtin_registry(workspace)
        if protected:
            registry.register(ToolSpec("write_note", "Write a note.", PermissionLevel.WRITE_REQUIRES_APPROVAL,
                                       self.record_write,
                                       (ParamSpec("text", "string", "Text.", required=True),),
                                       destructive=destructive))
        runtime = ToolRuntime(workspace, gate, registry)
        app = CoderApp(Settings(model=MODEL), tools=runtime)
        app.provider = OllamaProvider(ScriptedClient(replies, MODEL))
        app.provider.client.chat = mock.Mock(return_value="plain chat answer")
        return app

    @staticmethod
    def log_text(app: CoderApp) -> str:
        """Return the conversation log as plain text."""
        return "\n".join(line.text for line in app.query_one("#conversation").lines)

    async def wait_for(self, pilot, condition, attempts: int = 100) -> None:
        """Pause until a condition holds."""
        for _ in range(attempts):
            await pilot.pause(0.02)
            if condition():
                return
        self.fail("condition was not met in time")

    async def send(self, pilot, text: str = "inspect") -> None:
        """Wait for the capability check, then type a prompt and press Enter."""
        await self.wait_for(pilot, lambda: pilot.app.capability is not None)
        await pilot.click("#prompt")
        await pilot.press(*text, "enter")


class CapabilityNoticeTests(ToolUITestCase):
    """Verify the UI explains whether tools are available."""

    async def test_text_only_model_uses_plain_chat(self) -> None:
        """Disable tools for text-only models and keep ordinary chat."""
        app = self.app(FixedGate(CAP_TEXT_ONLY), [])
        async with app.run_test() as pilot:
            await self.wait_for(pilot, lambda: "Project tools are disabled" in self.log_text(app))
            self.assertIn("plain text", self.log_text(app))
            await self.send(pilot)
            await app.workers.wait_for_complete()
            await pilot.pause()
        app.provider.client.chat.assert_called_once_with("inspect")
        self.assertEqual(app.provider.client.requests, [])

    async def test_unknown_capability_is_checked(self) -> None:
        """Run the safe check when no verification is recorded."""
        gate = FixedGate(None, CAP_VERIFIED)
        app = self.app(gate, [])
        async with app.run_test() as pilot:
            await self.wait_for(pilot, lambda: "Project tools enabled" in self.log_text(app))
        self.assertEqual(gate.verified, [MODEL])
        self.assertTrue(app.tools_active())

    async def test_refused_workspace(self) -> None:
        """Explain when the folder cannot be used as a project."""
        runtime = ToolRuntime(None, FixedGate(CAP_VERIFIED), unavailable_reason="too broad")
        app = CoderApp(Settings(model=MODEL), tools=runtime)
        async with app.run_test() as pilot:
            await pilot.pause()
            self.assertIn("Project tools are disabled: too broad", self.log_text(app))
            self.assertFalse(app.tools_active())

    async def test_no_runtime_keeps_original_behaviour(self) -> None:
        """Show no tool notices when tools are not configured."""
        app = CoderApp(Settings(model=MODEL))
        async with app.run_test() as pilot:
            await pilot.pause()
            self.assertNotIn("Project tools", self.log_text(app))


class ToolTurnTests(ToolUITestCase):
    """Verify tool events are shown distinctly and honestly."""

    async def test_read_only_tool_turn(self) -> None:
        """Show the request, the run, the result and the answer."""
        app = self.app(FixedGate(CAP_VERIFIED),
                       [reply(calls=[tool_call("list_files")]), reply("There is one file: main.py")])
        async with app.run_test() as pilot:
            await pilot.pause()
            await self.send(pilot)
            await self.wait_for(pilot, lambda: "There is one file" in self.log_text(app))
            text = self.log_text(app)
        for part in ("Tool requested: list_files", "Running list_files...",
                     "Tool result (list_files", "main.py"):
            self.assertIn(part, text)
        self.assertLess(text.index("Running list_files"), text.index("Tool result (list_files"))
        self.assertEqual(app.last_answer, "There is one file: main.py")
        app.provider.client.chat.assert_not_called()

    async def test_plain_text_tool_instruction_is_only_displayed(self) -> None:
        """Never run tools written as text, even with tools enabled."""
        text = '{"name": "list_files", "arguments": {}} and run: rm -rf /'
        app = self.app(FixedGate(CAP_VERIFIED), [reply(text)])
        async with app.run_test() as pilot:
            await pilot.pause()
            await self.send(pilot)
            await self.wait_for(pilot, lambda: "rm -rf" in self.log_text(app))
            self.assertNotIn("Tool requested", self.log_text(app))
            self.assertNotIn("Running", self.log_text(app))

    async def test_tool_errors_are_shown(self) -> None:
        """Show invalid and failed calls as errors."""
        app = self.app(FixedGate(CAP_VERIFIED),
                       [reply(calls=[tool_call("read_file", path="../../etc/passwd")]), reply("ok")])
        async with app.run_test() as pilot:
            await pilot.pause()
            await self.send(pilot)
            await self.wait_for(pilot, lambda: "Tool error" in self.log_text(app))
            self.assertIn("outside the project folder", self.log_text(app))


class ApprovalTests(ToolUITestCase):
    """Verify protected actions need an explicit, deliberate approval."""

    async def start_protected_turn(self, pilot, app: CoderApp) -> None:
        """Send a prompt that makes the model request the protected tool."""
        await pilot.pause()
        await self.send(pilot)
        await self.wait_for(pilot, lambda: isinstance(app.screen, ApprovalScreen))

    def protected_app(self, destructive: bool = False) -> CoderApp:
        """Return an app whose model requests write_note once."""
        return self.app(FixedGate(CAP_VERIFIED),
                        [reply(calls=[tool_call("write_note", text="hello")]), reply("finished")],
                        protected=True, destructive=destructive)

    async def test_approval_dialog_shows_details_and_runs_after_approval(self) -> None:
        """Run the action only after Tab to Approve and Enter."""
        app = self.protected_app()
        async with app.run_test() as pilot:
            await self.start_protected_turn(pilot, app)
            details = str(app.screen.query_one("#approval-details").render())
            for part in ("write_note", "Policy: write", "hello", "Impact", "Autonomy:"):
                self.assertIn(part, details)
            self.assertEqual(self.written, [])
            await pilot.press("tab", "enter")
            await self.wait_for(pilot, lambda: "finished" in self.log_text(app))
            self.assertIn("Approved by you: write_note", self.log_text(app))
        self.assertEqual(self.written, [{"text": "hello"}])

    async def test_enter_rejects_by_default(self) -> None:
        """Pressing Enter immediately rejects."""
        app = self.protected_app()
        async with app.run_test() as pilot:
            await self.start_protected_turn(pilot, app)
            await pilot.press("enter")
            await self.wait_for(pilot, lambda: "finished" in self.log_text(app))
            self.assertIn("Rejected by you: write_note", self.log_text(app))
            self.assertIn("Not run (write_note)", self.log_text(app))
        self.assertEqual(self.written, [])

    async def test_escape_rejects(self) -> None:
        """Escape closes the dialog as a rejection."""
        app = self.protected_app()
        async with app.run_test() as pilot:
            await self.start_protected_turn(pilot, app)
            await pilot.press("escape")
            await self.wait_for(pilot, lambda: "finished" in self.log_text(app))
        self.assertEqual(self.written, [])

    async def test_destructive_actions_need_the_confirmation_word(self) -> None:
        """Keep Approve disabled until 'approve' is typed."""
        app = self.protected_app(destructive=True)
        async with app.run_test() as pilot:
            await self.start_protected_turn(pilot, app)
            approve = app.screen.query_one("#approve")
            self.assertTrue(approve.disabled)
            app.screen.query_one("#approval-confirm").focus()
            await pilot.press("enter")  # Enter in the box must not approve
            await pilot.pause()
            self.assertIsInstance(app.screen, ApprovalScreen)
            await pilot.press(*"approve")
            await pilot.pause()
            self.assertFalse(approve.disabled)
            await pilot.click("#approve")
            await self.wait_for(pilot, lambda: "finished" in self.log_text(app))
        self.assertEqual(self.written, [{"text": "hello"}])

    async def stop_during_approval(self, pilot, app: CoderApp) -> None:
        """Stop a turn waiting for approval and wait until the turn has ended.

        "Stopped:" is shown while the worker is still cleaning up; the prompt is re-enabled
        only when the turn ends (app._turn is cleared), so wait for both.
        """
        await self.start_protected_turn(pilot, app)
        app.action_stop_tools()
        await self.wait_for(pilot, lambda: "Stopped:" in self.log_text(app) and app._turn is None)

    async def test_cancel_while_waiting_for_approval(self) -> None:
        """Stopping the turn closes the dialog and runs nothing."""
        app = self.protected_app()
        async with app.run_test() as pilot:
            await self.stop_during_approval(pilot, app)
            self.assertNotIsInstance(app.screen, ApprovalScreen)
            self.assertFalse(app.query_one("#prompt").disabled)
        self.assertEqual(self.written, [])

    async def test_cancel_with_slow_cleanup(self) -> None:
        """Regression: the prompt is re-enabled after the turn ends, even if cleanup is slow.

        Slowing the worker's cleanup reproduced a flaky failure deterministically when the test
        waited only for "Stopped:".
        """
        from coder_ai.tools.executor import ToolExecutor

        original = ToolExecutor.close

        def slow_close(executor) -> None:
            """Delay the cleanup that runs after "Stopped:" is shown."""
            time.sleep(0.3)
            original(executor)

        app = self.protected_app()
        with mock.patch.object(ToolExecutor, "close", slow_close):
            async with app.run_test() as pilot:
                await self.stop_during_approval(pilot, app)
                self.assertNotIsInstance(app.screen, ApprovalScreen)
                self.assertFalse(app.query_one("#prompt").disabled)
        self.assertEqual(self.written, [])


if __name__ == "__main__":
    unittest.main()
