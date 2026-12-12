"""Safety-net tests for the CODER AI Textual application."""

import ast
import html
import re
import subprocess
import unittest
from pathlib import Path
from unittest import mock

import audit_isolation  # noqa: F401  Keeps tests off the real audit journal.

import coder_ai.ui.app as app_module
from coder_ai.config.settings import Settings
from coder_ai.providers.credentials import child_environment
from coder_ai.ui.app import CoderApp, clipboard_command

CODER_SOURCE = Path(app_module.__file__).read_text(encoding="utf-8")


def screen_text(app: CoderApp) -> str:
    """Return the text actually drawn on screen, with whitespace collapsed."""
    svg = app.export_screenshot()
    texts = re.findall(r">([^<]*)</text>", svg)
    return " ".join(html.unescape(" ".join(texts)).replace("\xa0", " ").split())


class SourceStructureTests(unittest.TestCase):
    """Guard against structural regressions in the UI module."""

    def test_no_duplicate_methods_in_classes(self) -> None:
        """Ensure no class defines the same method twice."""
        tree = ast.parse(CODER_SOURCE)
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                names = [
                    item.name
                    for item in node.body
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                ]
                duplicates = {name for name in names if names.count(name) > 1}
                self.assertFalse(duplicates, f"{node.name}: {duplicates}")


class ClipboardCommandTests(unittest.TestCase):
    """Verify platform-aware clipboard command selection."""

    def test_macos_uses_pbcopy(self) -> None:
        """Select pbcopy on macOS."""
        with mock.patch("coder_ai.ui.app.shutil.which", return_value="/usr/bin/pbcopy"):
            self.assertEqual(clipboard_command("darwin"), (["pbcopy"], "utf-8"))

    def test_windows_uses_clip_with_utf16(self) -> None:
        """Select clip with UTF-16 input on Windows."""
        with mock.patch("coder_ai.ui.app.shutil.which", return_value="C:/clip.exe"):
            self.assertEqual(clipboard_command("win32"), (["clip"], "utf-16"))

    def test_linux_prefers_first_available_tool(self) -> None:
        """Skip missing Linux tools and pick the first one installed."""

        def which(name: str) -> str | None:
            """Pretend only xclip is installed."""
            return "/usr/bin/xclip" if name == "xclip" else None

        with mock.patch("coder_ai.ui.app.shutil.which", side_effect=which):
            self.assertEqual(
                clipboard_command("linux"),
                (["xclip", "-selection", "clipboard"], "utf-8"),
            )

    def test_returns_none_when_no_tool_installed(self) -> None:
        """Return None so the app can fall back to OSC 52."""
        with mock.patch("coder_ai.ui.app.shutil.which", return_value=None):
            self.assertIsNone(clipboard_command("linux"))


def local_tags(model: str) -> mock.Mock:
    """Return an /api/tags stand-in listing one local model, read before each request."""
    return mock.Mock(return_value={"models": [{"name": model, "digest": "sha256:app"}]})


class CoderAppTests(unittest.IsolatedAsyncioTestCase):
    """Exercise the app headlessly without a running Ollama server."""

    async def test_app_mounts_expected_widgets(self) -> None:
        """Mount the app and find its core widgets."""
        app = CoderApp()
        async with app.run_test():
            for widget_id in ("#conversation", "#prompt", "#status"):
                self.assertIsNotNone(app.query_one(widget_id))

    async def test_app_uses_default_settings(self) -> None:
        """Default to the local Qwen Coder model when no settings are given."""
        app = CoderApp()
        self.assertEqual(app.provider.model, "qwen2.5-coder:7b")
        self.assertEqual(app.provider.info.endpoint, "http://localhost:11434")

    async def test_app_uses_configured_settings(self) -> None:
        """Pass a custom Ollama host and model through to the client."""
        app = CoderApp(Settings(ollama_host="http://gpu-box:11434", model="llama3:8b"))
        self.assertEqual(app.provider.model, "llama3:8b")
        self.assertEqual(app.provider.info.endpoint, "http://gpu-box:11434")

    async def test_help_text_shows_ctrl_q_exit(self) -> None:
        """Advertise Ctrl+Q, the key Textual uses to quit."""
        app = CoderApp()
        async with app.run_test():
            self.assertIn("Ctrl+Q: Exit", str(app.query_one("#help").render()))

    async def test_prompt_round_trip_records_answer(self) -> None:
        """Submit a prompt and record the mocked model answer."""
        app = CoderApp()
        app.provider.client.chat = mock.Mock(return_value="def hello(): pass")
        app.provider.client.tags = local_tags("qwen2.5-coder:7b")
        async with app.run_test() as pilot:
            await pilot.click("#prompt")
            await pilot.press(*"hi", "enter")
            await app.workers.wait_for_complete()
            await pilot.pause()

        app.provider.client.chat.assert_called_once_with("hi")
        self.assertEqual(app.last_answer, "def hello(): pass")
        self.assertEqual(
            app.conversation_history,
            ["You:\nhi", "AI (qwen2.5-coder:7b):\ndef hello(): pass"],
        )

    async def test_copy_conversation_uses_real_newlines(self) -> None:
        """Join conversation entries with real blank lines."""
        app = CoderApp()
        app.conversation_history = ["You:\nhi", "Qwen:\nhello"]
        with mock.patch.object(CoderApp, "copy_text") as copy_text:
            async with app.run_test() as pilot:
                await pilot.click("#copy-chat")

        copy_text.assert_called_once_with(
            "You:\nhi\n\nQwen:\nhello", "Conversation copied!"
        )

    async def test_copy_answer_warns_when_empty(self) -> None:
        """Warn instead of copying when there is no answer yet."""
        app = CoderApp()
        with mock.patch.object(CoderApp, "copy_text") as copy_text:
            async with app.run_test() as pilot:
                await pilot.click("#copy-answer")

        copy_text.assert_not_called()

    async def test_copy_text_runs_native_command(self) -> None:
        """Pipe encoded text into the native clipboard command."""
        app = CoderApp()
        with (
            mock.patch("coder_ai.ui.app.clipboard_command", return_value=(["pbcopy"], "utf-8")),
            mock.patch("coder_ai.ui.app.subprocess.run") as run,
        ):
            async with app.run_test():
                app.copy_text("héllo", "Copied!")

        run.assert_called_once_with(
            ["pbcopy"], input="héllo".encode("utf-8"), check=True, timeout=5,
            env=child_environment(),
        )

    async def test_copy_text_reports_clipboard_failure(self) -> None:
        """Show an error notification when the clipboard command fails."""
        app = CoderApp()
        error = subprocess.CalledProcessError(1, ["pbcopy"])
        with (
            mock.patch("coder_ai.ui.app.clipboard_command", return_value=(["pbcopy"], "utf-8")),
            mock.patch("coder_ai.ui.app.subprocess.run", side_effect=error),
            mock.patch.object(CoderApp, "notify") as notify,
        ):
            async with app.run_test():
                app.copy_text("text", "Copied!")

        notify.assert_called_once()
        self.assertEqual(notify.call_args.kwargs.get("severity"), "error")


class StatusIndicatorTests(unittest.IsolatedAsyncioTestCase):
    """Verify the status line reports only real configuration and state."""

    @staticmethod
    def status_of(app: CoderApp) -> str:
        """Return the plain text currently shown in the status widget."""
        return str(app.query_one("#status").render())

    @staticmethod
    def conversation_of(app: CoderApp) -> str:
        """Return the plain text written to the conversation log."""
        return "\n".join(line.text for line in app.query_one("#conversation").lines)

    async def test_status_shows_configured_model(self) -> None:
        """Display the model from settings, not a hardcoded name."""
        app = CoderApp(Settings(model="llama3:8b"))
        async with app.run_test():
            status = self.status_of(app)
        self.assertIn("Local AI: llama3:8b", status)
        self.assertNotIn("Qwen", status)

    async def test_status_never_claims_claude_supervisor(self) -> None:
        """Report the external supervisor as not configured."""
        app = CoderApp()
        async with app.run_test():
            status = self.status_of(app)
        self.assertIn("External Supervisor: Not configured", status)
        self.assertNotIn("Claude", status)
        self.assertNotIn("Supervisor: Claude", CODER_SOURCE)

    async def test_startup_does_not_claim_connection(self) -> None:
        """Avoid saying 'connected' or 'ready' before Ollama has answered."""
        app = CoderApp()
        async with app.run_test() as pilot:
            await pilot.pause()
            text = (self.status_of(app) + "\n" + self.conversation_of(app)).lower()
        self.assertNotIn("connected", text)
        self.assertNotIn("ready", text)
        self.assertIn("qwen2.5-coder:7b", text)

    async def test_status_after_success_and_failure(self) -> None:
        """Show 'connected' only after a reply, and an error after a failure."""
        app = CoderApp(Settings(model="llama3:8b"))
        app.provider.client.chat = mock.Mock(side_effect=["ok", OSError("refused")])
        app.provider.client.tags = local_tags("llama3:8b")
        async with app.run_test() as pilot:
            await pilot.click("#prompt")
            await pilot.press(*"one", "enter")
            await app.workers.wait_for_complete()
            await pilot.pause()
            after_success = self.status_of(app)

            await pilot.press(*"two", "enter")
            await app.workers.wait_for_complete()
            await pilot.pause()
            after_failure = self.status_of(app)

        self.assertIn("Local AI: llama3:8b (connected)", after_success)
        self.assertIn("llama3:8b (connection error, check Ollama)", after_failure)
        for status in (after_success, after_failure):
            self.assertIn("External Supervisor: Not configured", status)
        self.assertEqual(app.conversation_history[1], "AI (llama3:8b):\nok")

    async def test_missing_model_is_reported_and_not_sent(self) -> None:
        """Show 'Not configured' and never call Ollama without a model."""
        app = CoderApp(Settings(model=""))
        app.provider.client.chat = mock.Mock()
        async with app.run_test() as pilot:
            await pilot.click("#prompt")
            await pilot.press(*"hi", "enter")
            await pilot.pause()
            status = self.status_of(app)
            text = self.conversation_of(app)

        self.assertIn("Local AI: Not configured", status)
        self.assertIn("No local model configured.", text)
        app.provider.client.chat.assert_not_called()
        self.assertEqual(app.conversation_history, [])

    async def test_status_is_fully_visible_at_narrow_and_wide_widths(self) -> None:
        """Wrap long status text instead of cutting it off."""
        states = ("", "thinking...", "connected", "connection error, check Ollama")
        for width in (80, 120):
            app = CoderApp()
            async with app.run_test(size=(width, 40)) as pilot:
                status = app.query_one("#status")
                for state in states:
                    with self.subTest(width=width, state=state):
                        status.update(app.status_line(state))
                        await pilot.pause()
                        expected = " ".join(app.status_line(state).split())
                        self.assertIn(expected, screen_text(app))

    async def test_status_keeps_three_rows_when_text_fits(self) -> None:
        """Keep the original height on wide terminals."""
        app = CoderApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            self.assertEqual(app.query_one("#status").outer_size.height, 3)

    async def test_model_name_is_not_parsed_as_markup(self) -> None:
        """Show model names containing brackets literally."""
        app = CoderApp(Settings(model="weird[bold]model"))
        async with app.run_test():
            self.assertIn("Local AI: weird[bold]model", self.status_of(app))


if __name__ == "__main__":
    unittest.main()
