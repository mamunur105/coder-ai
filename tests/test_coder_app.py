"""Safety-net tests for the CODER AI Textual application."""

import ast
import subprocess
import unittest
from pathlib import Path
from unittest import mock

import coder
from coder import CoderApp, clipboard_command

CODER_SOURCE = Path(coder.__file__).read_text(encoding="utf-8")


class SourceStructureTests(unittest.TestCase):
    """Guard against structural regressions in coder.py."""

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
        with mock.patch("coder.shutil.which", return_value="/usr/bin/pbcopy"):
            self.assertEqual(clipboard_command("darwin"), (["pbcopy"], "utf-8"))

    def test_windows_uses_clip_with_utf16(self) -> None:
        """Select clip with UTF-16 input on Windows."""
        with mock.patch("coder.shutil.which", return_value="C:/clip.exe"):
            self.assertEqual(clipboard_command("win32"), (["clip"], "utf-16"))

    def test_linux_prefers_first_available_tool(self) -> None:
        """Skip missing Linux tools and pick the first one installed."""

        def which(name: str) -> str | None:
            """Pretend only xclip is installed."""
            return "/usr/bin/xclip" if name == "xclip" else None

        with mock.patch("coder.shutil.which", side_effect=which):
            self.assertEqual(
                clipboard_command("linux"),
                (["xclip", "-selection", "clipboard"], "utf-8"),
            )

    def test_returns_none_when_no_tool_installed(self) -> None:
        """Return None so the app can fall back to OSC 52."""
        with mock.patch("coder.shutil.which", return_value=None):
            self.assertIsNone(clipboard_command("linux"))


class CoderAppTests(unittest.IsolatedAsyncioTestCase):
    """Exercise the app headlessly without a running Ollama server."""

    async def test_app_mounts_expected_widgets(self) -> None:
        """Mount the app and find its core widgets."""
        app = CoderApp()
        async with app.run_test():
            for widget_id in ("#conversation", "#prompt", "#status"):
                self.assertIsNotNone(app.query_one(widget_id))

    async def test_prompt_round_trip_records_answer(self) -> None:
        """Submit a prompt and record the mocked model answer."""
        app = CoderApp()
        app.ollama.chat = mock.Mock(return_value="def hello(): pass")
        async with app.run_test() as pilot:
            await pilot.click("#prompt")
            await pilot.press(*"hi", "enter")
            await app.workers.wait_for_complete()
            await pilot.pause()

        app.ollama.chat.assert_called_once_with("hi")
        self.assertEqual(app.last_answer, "def hello(): pass")
        self.assertEqual(
            app.conversation_history, ["You:\nhi", "Qwen:\ndef hello(): pass"]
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
            mock.patch("coder.clipboard_command", return_value=(["pbcopy"], "utf-8")),
            mock.patch("coder.subprocess.run") as run,
        ):
            async with app.run_test():
                app.copy_text("héllo", "Copied!")

        run.assert_called_once_with(
            ["pbcopy"], input="héllo".encode("utf-8"), check=True, timeout=5
        )

    async def test_copy_text_reports_clipboard_failure(self) -> None:
        """Show an error notification when the clipboard command fails."""
        app = CoderApp()
        error = subprocess.CalledProcessError(1, ["pbcopy"])
        with (
            mock.patch("coder.clipboard_command", return_value=(["pbcopy"], "utf-8")),
            mock.patch("coder.subprocess.run", side_effect=error),
            mock.patch.object(CoderApp, "notify") as notify,
        ):
            async with app.run_test():
                app.copy_text("text", "Copied!")

        notify.assert_called_once()
        self.assertEqual(notify.call_args.kwargs.get("severity"), "error")


if __name__ == "__main__":
    unittest.main()
