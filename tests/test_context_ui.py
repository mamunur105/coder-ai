"""Tests for project context and conversation memory in the Textual UI, with mocked Ollama."""

import tempfile
import unittest
from pathlib import Path

import audit_isolation  # noqa: F401  Keeps tests off the real audit journal.

from coder_ai.config.settings import Settings
from coder_ai.context.manager import ContextManager
from coder_ai.context.store import ContextStore
from coder_ai.providers.ollama import OllamaProvider
from coder_ai.tools import ToolRuntime, Workspace
from coder_ai.tools.capability import CAP_TEXT_ONLY, CAP_VERIFIED
from coder_ai.ui.app import CoderApp
from test_context import FakeOllama, write
from test_tool_ui import FixedGate
from test_tools import ScriptedClient, reply, tool_call

MODEL = "test-model:1b"


class ContextUITestCase(unittest.IsolatedAsyncioTestCase):
    """Build apps for a temporary project with a temporary context store."""

    def setUp(self) -> None:
        """Create a small project."""
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name).resolve()
        self.root = base / "shop"
        write(self.root, "pyproject.toml", '[project]\nname = "shop"\ndependencies = ["flask"]\n')
        write(self.root, "shop/invoice.py", "def render_invoice(order):\n    return order.total\n")
        self.store = ContextStore(base / "store")

    def context(self) -> ContextManager:
        """Return a context manager for the project, without git."""
        return ContextManager(Workspace(self.root), self.store, use_git=False)

    def app(self, client=None, gate: FixedGate | None = None) -> CoderApp:
        """Return an app with context, optional tools and a fake Ollama client."""
        tools = ToolRuntime(Workspace(self.root), gate) if gate is not None else None
        app = CoderApp(Settings(model=MODEL), tools=tools, context=self.context())
        app.provider = OllamaProvider(client or FakeOllama(MODEL, replies=["first answer", "second answer"]))
        return app

    @staticmethod
    def log_text(app: CoderApp) -> str:
        """Return the conversation log as plain text."""
        return "\n".join(line.text for line in app.query_one("#conversation").lines)

    async def wait_for(self, pilot, condition, attempts: int = 150) -> None:
        """Pause until a condition holds."""
        for _ in range(attempts):
            await pilot.pause(0.02)
            if condition():
                return
        self.fail("condition was not met in time")

    async def ready(self, pilot) -> None:
        """Wait for the project context to load."""
        await self.wait_for(pilot, lambda: "Project context:" in self.log_text(pilot.app))

    async def send(self, pilot, text: str) -> None:
        """Enter a prompt and press Enter."""
        await pilot.click("#prompt")
        pilot.app.query_one("#prompt").value = text
        await pilot.press("enter")


class ContextChatTests(ContextUITestCase):
    """Plain chat with project context and memory, as used when tools are disabled."""

    async def test_requests_carry_context_and_history(self) -> None:
        """The second request includes the first exchange and project facts."""
        app = self.app()
        async with app.run_test() as pilot:
            await self.ready(pilot)
            self.assertIn("Project context: shop (Python), 2 files indexed (complete).", self.log_text(app))
            await self.send(pilot, "explain render_invoice")
            await self.wait_for(pilot, lambda: "first answer" in self.log_text(app))
            await self.send(pilot, "and make it shorter")
            await self.wait_for(pilot, lambda: "second answer" in self.log_text(app))
            status = str(app.query_one("#context-status").render())
        first, second = app.provider.client.requests
        self.assertEqual(first[0]["role"], "system")
        self.assertNotIn("Flask", first[0]["content"])  # Context is data, not system (4.2).
        self.assertIn("Flask (found in pyproject.toml)", first[-2]["content"])
        self.assertIn("1| def render_invoice(order):", first[-2]["content"])
        self.assertEqual(first[-1], {"role": "user", "content": "explain render_invoice"})
        self.assertEqual([message["content"] for message in second[1:3]] + [second[-1]["content"]],
                         ["explain render_invoice", "first answer", "and make it shorter"])
        self.assertIn("<<<CODER-AI-DATA", second[-2]["content"])
        self.assertIn("Project: shop (Python) · context: complete, fresh · session: 4 messages (saved)",
                      status)
        self.assertIn("(assumed window)", status)
        self.assertEqual(app.last_answer, "second answer")

    async def test_session_is_resumed_on_restart(self) -> None:
        """A new app for the same project continues the saved conversation."""
        app = self.app()
        async with app.run_test() as pilot:
            await self.ready(pilot)
            await self.send(pilot, "remember the invoice task")
            await self.wait_for(pilot, lambda: "first answer" in self.log_text(app))
        again = self.app(FakeOllama(MODEL, replies=["resumed answer"]))
        async with again.run_test() as pilot:
            await self.ready(pilot)
            self.assertIn("Continuing your previous conversation in this project (2 messages)",
                          self.log_text(again))
            await self.send(pilot, "what was the task?")
            await self.wait_for(pilot, lambda: "resumed answer" in self.log_text(again))
        request = again.provider.client.requests[0]
        self.assertEqual(request[1]["content"], "remember the invoice task")
        self.assertIn("Active task (from your first message): remember the invoice task",
                      request[-2]["content"])

    async def test_text_only_model_gets_context_without_tools(self) -> None:
        """With tools disabled by the gate, chat still carries project context and no tools."""
        client = ScriptedClient([reply("context answer")], MODEL)
        app = self.app(client, FixedGate(CAP_TEXT_ONLY))
        async with app.run_test() as pilot:
            await self.ready(pilot)
            await self.wait_for(pilot, lambda: app.capability is not None)
            await self.send(pilot, "where is render_invoice?")
            await self.wait_for(pilot, lambda: "context answer" in self.log_text(app))
        self.assertFalse(app.tools_active())
        self.assertEqual(len(client.requests), 1)
        self.assertIsNone(client.requests[0]["tools"])
        self.assertIn("render_invoice", client.requests[0]["messages"][-2]["content"])
        self.assertNotIn("render_invoice", client.requests[0]["messages"][0]["content"])

    async def test_tool_turns_reuse_the_context(self) -> None:
        """When tools are verified, the tool session gets the same context and history."""
        client = ScriptedClient([reply(calls=[tool_call("list_files")]), reply("listed")], MODEL)
        app = self.app(client, FixedGate(CAP_VERIFIED))
        async with app.run_test() as pilot:
            await self.ready(pilot)
            await self.wait_for(pilot, lambda: app.capability is not None)
            await self.send(pilot, "list the invoice files")
            await self.wait_for(pilot, lambda: "listed" in self.log_text(app))
        messages = client.requests[0]["messages"]
        self.assertEqual([message["role"] for message in messages[:1]], ["system"])
        self.assertNotIn("Flask", messages[0]["content"])
        self.assertIn("Flask (found in pyproject.toml)", messages[-2]["content"])
        self.assertIn("<<<CODER-AI-DATA", messages[-2]["content"])
        self.assertEqual(messages[-1]["content"], "list the invoice files")
        self.assertIsNotNone(client.requests[0]["tools"])
        session = app.context.session
        self.assertEqual([turn.content for turn in session.turns], ["list the invoice files", "listed"])
        self.assertEqual(session.tool_results[0]["tool"], "list_files")

    async def test_oversized_request_is_refused_not_cut(self) -> None:
        """A message too large for the window is reported and not sent."""
        app = self.app()
        async with app.run_test() as pilot:
            await self.ready(pilot)
            app.query_one("#prompt").value = "x" * 12000
            await pilot.press("enter")
            await self.wait_for(pilot, lambda: "It was not sent" in self.log_text(app))
            self.assertFalse(app.query_one("#prompt").disabled)
        self.assertEqual(app.provider.client.requests, [])
        self.assertEqual(app.context.session.turns, [])


class CommandTests(ContextUITestCase):
    """Slash commands for project and session context."""

    async def test_project_session_and_help_commands(self) -> None:
        """Show information without sending anything to the model."""
        app = self.app()
        async with app.run_test() as pilot:
            await self.ready(pilot)
            for command in ("/help", "/project", "/task Build invoices", "/decide Use PDF",
                            "/todo Pick a font", "/session", "/context"):
                await self.send(pilot, command)
                await pilot.pause()
            text = self.log_text(app)
        for part in ("/refresh", "Type:         Python (found in pyproject.toml)",
                     "Active task: Build invoices", "Recorded: Use PDF", "1. Pick a font",
                     "No request has been sent yet"):
            self.assertIn(part, text)
        self.assertEqual(app.provider.client.requests, [])
        self.assertEqual(app.context.session.decisions, ["Use PDF"])

    async def test_new_and_clear(self) -> None:
        """/new starts a fresh session; /clear erases the current one and the screen."""
        app = self.app()
        async with app.run_test() as pilot:
            await self.ready(pilot)
            await self.send(pilot, "hello")
            await self.wait_for(pilot, lambda: "first answer" in self.log_text(app))
            old_id = app.context.session.id
            await self.send(pilot, "/new")
            await pilot.pause()
            self.assertNotEqual(app.context.session.id, old_id)
            self.assertEqual(app.context.session.turns, [])
            await self.send(pilot, "/todo check totals")
            await self.send(pilot, "/clear")
            await pilot.pause()
            self.assertTrue(app.context.session.empty)
            self.assertNotIn("hello", self.log_text(app))
            self.assertEqual(app.conversation_history, [])

    async def test_refresh_reports_changes(self) -> None:
        """/refresh rescans and lists what changed."""
        app = self.app()
        async with app.run_test() as pilot:
            await self.ready(pilot)
            write(self.root, "shop/tax.py", "def tax():\n    pass\n")
            await self.send(pilot, "/refresh")
            await self.wait_for(pilot, lambda: "Refreshed:" in self.log_text(app))
            self.assertIn("Added: shop/tax.py", self.log_text(app))

    async def test_unknown_slash_text_is_sent_as_a_prompt(self) -> None:
        """Only known commands are intercepted."""
        app = self.app()
        async with app.run_test() as pilot:
            await self.ready(pilot)
            await self.send(pilot, "/usr/bin is missing")
            await self.wait_for(pilot, lambda: "first answer" in self.log_text(app))
        self.assertEqual(app.provider.client.requests[0][-1]["content"], "/usr/bin is missing")

    async def test_refused_folder_keeps_unsaved_memory(self) -> None:
        """In a refused folder, chat still remembers turns for this run and says so."""
        app = CoderApp(Settings(model=MODEL),
                       context=ContextManager.for_folder(Path.home(), self.store))
        app.provider = OllamaProvider(FakeOllama(MODEL, replies=["one", "two"]))
        async with app.run_test() as pilot:
            await self.wait_for(pilot, lambda: "Project context is off" in self.log_text(app))
            await self.send(pilot, "first")
            await self.wait_for(pilot, lambda: "one" in self.log_text(app))
            await self.send(pilot, "second")
            await self.wait_for(pilot, lambda: "two" in self.log_text(app))
            status = str(app.query_one("#context-status").render())
        self.assertEqual(app.provider.client.requests[1][1]["content"], "first")
        self.assertIn("Project: none (context off)", status)
        self.assertIn("(not saved)", status)
        self.assertFalse(self.store.root.exists())


if __name__ == "__main__":
    unittest.main()
