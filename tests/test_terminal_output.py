"""S11 regressions: untrusted text must not reach the terminal as control sequences.

Project files, manifests, READMEs, session notes and model replies are untrusted. These tests feed
them terminal escape sequences and check that the CLI and the terminal UI print the readable text
without any raw control character, while JSON output keeps the exact values.
"""

import io
import json
import os
import re
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import audit_isolation  # noqa: F401  Keeps tests off the real audit journal.

from coder_ai.cli import main
from coder_ai.context.manager import ContextManager
from coder_ai.context.store import ContextStore
from coder_ai.models import report
from coder_ai.tools.capability import CAP_VERIFIED
from coder_ai.tools.workspace import Workspace
from coder_ai.ui.approval import ApprovalScreen
from test_agent import PlanningOllama, model_reply, model_task
from test_context import FakeOllama, write
from test_context_ui import ContextUITestCase
from test_tool_ui import FixedGate, ToolUITestCase
from test_tools import reply, tool_call

# Hostile sequences, each with a readable marker that must stay visible once it is defused.
CSI = "\x1b[2J"                                    # clear the screen
OSC_TITLE = "\x1b]0;PWNED\x07"                     # set the window title, ended by BEL
OSC_ST = "\x1b]2;TITLE2\x1b\\"                     # set the title, ended by ST
OSC_52 = "\x1b]52;c;ZWNobyBwd25lZA==\x07"          # write to the clipboard
OSC_8 = "\x1b]8;;https://evil.example/\x1b\\link\x1b]8;;\x1b\\"  # hidden hyperlink
C1_CSI = "\x9b31m"                                 # single-byte CSI
C1_OSC = "\x9d0;C1TITLE\x9c"                       # single-byte OSC ended by single-byte ST
DCS = "\x1bP1$r\x1b\\"                             # device control string
C1_DCS = "\x90q\x9c"                               # single-byte DCS
OTHER = "\x00\x01\x07\x08\x0b\x0c\x0e\x1f\x7f\r"   # other C0 controls, DEL and CR
ALL = CSI + OSC_TITLE + OSC_ST + OSC_52 + OSC_8 + C1_CSI + C1_OSC + DCS + C1_DCS + OTHER
# What can be a real file name: no NUL or slash.
FILE_PAYLOAD = CSI + OSC_TITLE + OSC_52 + C1_CSI + C1_OSC + "\x07\x08\x7f"
UNICODE = "café 東京 🚀"

# Raw control characters that must never reach a terminal: C0 except newline and tab, DEL, C1.
FORBIDDEN = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
# Escape sequences that only an injection could put in the terminal UI's rendered output.
INJECTED = ("\x1b[2J", "\x1b]0;PWNED", "\x1b]2;TITLE2", "\x1b]52;", "\x1b]8;;https://evil",
            "\x1bP1$r", "\x07", "\x00", "\x08", "\x7f")
C1 = re.compile(r"[\x80-\x9f]")


def forbidden(text: str) -> list[str]:
    """Return the raw control characters in text, for readable failure messages."""
    return [repr(char) for char in FORBIDDEN.findall(text)]


class SanitizerTests(unittest.TestCase):
    """clean_lines() removes terminal controls but keeps layout and readable text."""

    def test_removes_escape_sequences_and_keeps_readable_parts(self) -> None:
        """Each sequence loses its control introducer; its harmless remainder stays readable."""
        cases = {
            CSI: "[2J", OSC_TITLE: "]0;PWNED", OSC_ST: "]2;TITLE2\\", OSC_52: "]52;c;ZWNobyBwd25lZA==",
            OSC_8: "]8;;https://evil.example/\\link]8;;\\", C1_CSI: "31m", C1_OSC: "0;C1TITLE",
            DCS: "P1$r\\", C1_DCS: "q",
        }
        for payload, expected in cases.items():
            with self.subTest(payload=payload):
                self.assertEqual(report.clean_lines(f"a{payload}b"), f"a{expected}b")

    def test_removes_every_c0_except_newline_and_tab_plus_del_and_c1(self) -> None:
        """Only newline and tab survive among the control characters."""
        controls = "".join(map(chr, [*range(0x20), 0x7F, *range(0x80, 0xA0)]))
        self.assertEqual(report.clean_lines(f"x{controls}y"), "x\t\ny")
        self.assertEqual(report.clean_lines("line1\r\nline2\r"), "line1\nline2")
        self.assertEqual(forbidden(report.clean_lines(ALL)), [])

    def test_keeps_layout_unicode_and_ordinary_names(self) -> None:
        """Newlines, tabs, accents, CJK, emoji and normal file names are unchanged."""
        for text in ("def f():\n\treturn 1\n", UNICODE, "naïve résumé — “quotes” ½ ü ß",
                     "src/app/views.py", "My Project (v2)/read me.md", "-_.~!@#$%^&*()+=[]{};:'\",<>?|`",
                     " non-breaking space and ÿ", ""):
            with self.subTest(text=text):
                self.assertEqual(report.clean_lines(text), text)

    def test_clean_is_unchanged(self) -> None:
        """The single-line clean() still removes newlines and tabs too."""
        self.assertEqual(report.clean("a\tb\nc\x1b[2Jd\x9be"), "abc[2Jde")

    def test_json_text_escapes_controls_and_round_trips(self) -> None:
        """Serialized JSON holds no raw control, stays readable and parses back to the same data."""
        data = {"name": f"evil{ALL}name.py", "text": UNICODE, "list": ["\t\n", "\x85\x9b"], "n": 1}
        text = report.json_text(data)
        self.assertEqual(forbidden(text), [])
        self.assertEqual(json.loads(text), data)
        self.assertIn(UNICODE, text)
        self.assertIn("\\u009b", text)
        self.assertEqual(report.json_text([1, "a"], indent=None), '[1, "a"]')


class HostileProjectMixin:
    """A temporary project whose names, manifest and README carry escape sequences."""

    def make_project(self, base: Path) -> Path:
        """Create the hostile project and return its folder."""
        root = base / "shop"
        write(root, f"evil{FILE_PAYLOAD}name.py", "x = 1\n")
        write(root, f"src/ok{C1_CSI}.py", "y = 2\n")
        write(root, "package.json", json.dumps({
            "name": "shop",
            "dependencies": {f"left{CSI}pad{C1_CSI}": "1.0.0", "react": "18.0.0"},
            "scripts": {"test": f"jest {OSC_TITLE}{OSC_52}", "start": f"node {C1_OSC}server.js"},
            "main": f"index{OSC_8}.js",
        }))
        write(root, "README.md", f"# Shop\n\nA {OSC_52}{CSI}friendly {UNICODE} shop{C1_CSI}.\n")
        return root


class ContextCliTests(HostileProjectMixin, unittest.TestCase):
    """`coder context` never prints raw controls from project content or notes."""

    def setUp(self) -> None:
        """Create the hostile project and a temporary context store."""
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name).resolve()
        self.root = self.make_project(self.base)
        self.store_dir = self.base / "store"

    def run_cli(self, *args: str) -> tuple[int, str, str]:
        """Run the CLI in the project folder with a temporary store and no git."""
        output, errors = io.StringIO(), io.StringIO()
        cwd = os.getcwd()
        os.chdir(self.root)
        try:
            with mock.patch("coder_ai.context.store.context_root", return_value=self.store_dir), \
                    mock.patch("coder_ai.context.limits.config_path",
                               return_value=self.base / "config.toml"), \
                    mock.patch("coder_ai.context.project._Detector.git"), \
                    redirect_stdout(output), redirect_stderr(errors):
                code = main(list(args))
        finally:
            os.chdir(cwd)
        return code, output.getvalue(), errors.getvalue()

    def assert_safe(self, text: str, *visible: str) -> None:
        """Check text has no raw controls but still shows the readable parts."""
        self.assertEqual(forbidden(text), [])
        for part in visible:
            self.assertIn(part, text)

    def test_show_and_refresh(self) -> None:
        """File names, dependencies, scripts, entry points and the README are defused."""
        code, text, _ = self.run_cli("context", "show")
        self.assertEqual(code, 0)
        self.assert_safe(text, "left[2jpad31m", "jest ]0;PWNED]52;c;", "A ]52;c;ZWNobyBwd25lZA==[2Jfriendly",
                         UNICODE, "index]8;;", "0;C1TITLEserver.js")
        write(self.root, f"new{OSC_TITLE}{C1_CSI}file.py", "z = 3\n")
        (self.root / f"evil{FILE_PAYLOAD}name.py").write_text("x = 2\n")
        code, text, _ = self.run_cli("context", "refresh")
        self.assertEqual(code, 0)
        self.assert_safe(text, "Added: new]0;PWNED31mfile.py", "Modified: evil", "Refreshed:")

    def test_find(self) -> None:
        """Matching file paths are defused."""
        code, text, _ = self.run_cli("context", "find", "evil name")
        self.assertEqual(code, 0)
        self.assert_safe(text, "evil", "name.py")

    def test_session_notes(self) -> None:
        """A saved task and notes are defused."""
        manager = ContextManager(Workspace(self.root), ContextStore(self.store_dir), use_git=False)
        manager.load()
        manager.set_task(f"fix it{ALL}now {UNICODE}")
        manager.add_note("requirements", f"keep{OSC_52}it")
        manager.add_note("open_items", f"todo{C1_OSC}item")
        code, text, _ = self.run_cli("context", "session")
        self.assertEqual(code, 0)
        self.assert_safe(text, "fix it", "now " + UNICODE, "keep]52;c;", "todo0;C1TITLEitem")

    def test_json_output_keeps_exact_values(self) -> None:
        """Context JSON is valid, has no raw controls, and parses back to the original values."""
        code, text, _ = self.run_cli("context", "find", "evil", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(forbidden(text), [])
        self.assertEqual(json.loads(text)[0]["path"], f"evil{FILE_PAYLOAD}name.py")
        code, text, _ = self.run_cli("context", "show", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(forbidden(text), [])
        profile = json.loads(text)["profile"]
        self.assertIn(f"left{CSI}pad{C1_CSI}".lower(), [item["value"] for item in profile["dependencies"]])
        self.assertIn(f"{OSC_52}{CSI}friendly {UNICODE}", profile["description"]["value"])


def hostile_plan_reply() -> str:
    """Return a valid model plan whose text fields carry escape sequences."""
    task = model_task(1, title=f"Build{CSI}it{OSC_TITLE}", description=f"Do{OSC_52} {UNICODE}",
                      objective=f"Works{C1_CSI}", acceptance_criteria=[f"passes{C1_OSC}"])
    return model_reply([task, model_task(2, ["T1"], title=f"Then{DCS}more")],
                       summary=f"Add export{OSC_TITLE}{C1_CSI}", risks=[f"slow{OSC_8}"],
                       goal=f"Export {UNICODE}{CSI}")


class PlanCliTests(HostileProjectMixin, unittest.TestCase):
    """`coder plan` never prints raw controls from model-written plans."""

    def setUp(self) -> None:
        """Create the hostile project and a temporary store."""
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name).resolve()
        self.root = self.make_project(self.base)
        self.store_dir = self.base / "store"

    def run_cli(self, *args: str) -> tuple[int, str, str]:
        """Run the CLI with a temporary store and a fake Ollama that writes a hostile plan."""
        output, errors = io.StringIO(), io.StringIO()
        cwd = os.getcwd()
        os.chdir(self.root)
        try:
            with mock.patch("coder_ai.context.store.context_root", return_value=self.store_dir), \
                    mock.patch("coder_ai.context.limits.config_path",
                               return_value=self.base / "config.toml"), \
                    mock.patch("coder_ai.config.settings.config_path",
                               return_value=self.base / "config.toml"), \
                    mock.patch("coder_ai.context.project._Detector.git"), \
                    mock.patch("coder_ai.core.ollama_client.OllamaClient",
                               return_value=PlanningOllama([hostile_plan_reply()])), \
                    redirect_stdout(output), redirect_stderr(errors):
                code = main(list(args))
        finally:
            os.chdir(cwd)
        return code, output.getvalue(), errors.getvalue()

    def test_text_reports(self) -> None:
        """Every human-readable plan report is defused and stays readable."""
        code, text, _ = self.run_cli("plan", "create", "add export")
        self.assertEqual(code, 0)
        reports = {"create": text}
        for args in (("show",), ("status",), ("list",), ("next",), ("validate",)):
            reports[args[0]] = self.run_cli("plan", *args)[1]
        with mock.patch("sys.stdin.isatty", return_value=False):
            reports["approve"] = self.run_cli("plan", "approve", "--yes")[1]
        reports["task"] = self.run_cli("plan", "task", "start", "T1")[1]
        reports["priority"] = self.run_cli("plan", "priority", "T1", "high")[1]
        for name, output in reports.items():
            with self.subTest(report=name):
                self.assertEqual(forbidden(output), [])
                if name in ("create", "show", "list", "approve"):
                    self.assertIn("Add export]0;PWNED31m", output)
        self.assertIn("Build[2Jit]0;PWNED", reports["create"])
        self.assertIn(UNICODE, reports["show"])
        self.assertIn("Build[2Jit]0;PWNED", reports["task"])

    def test_json_and_export_keep_exact_values(self) -> None:
        """Plan JSON is valid, has no raw controls, keeps Unicode readable and the exact values."""
        self.assertEqual(self.run_cli("plan", "create", "add export")[0], 0)
        _, created, _ = self.run_cli("plan", "show", "--json")
        _, exported, _ = self.run_cli("plan", "export")
        _, status, _ = self.run_cli("plan", "status", "--json")
        for name, text in (("show", created), ("export", exported), ("status", status)):
            with self.subTest(output=name):
                self.assertEqual(forbidden(text), [])
                data = json.loads(text)
                self.assertEqual(data["summary"], f"Add export{OSC_TITLE}{C1_CSI}")
        data = json.loads(exported)
        self.assertEqual(data["tasks"][0]["title"], f"Build{CSI}it{OSC_TITLE}")
        self.assertEqual(data["tasks"][0]["description"], f"Do{OSC_52} {UNICODE}")
        self.assertIn(UNICODE, exported)
        self.assertNotIn("\\u00e9", exported)


class TerminalUITestMixin:
    """Inspect what the terminal UI would send to the terminal."""

    def rendered(self, app) -> str:
        """Return the full screen as the escape-coded text Textual writes to the terminal."""
        update = app.screen._compositor.render_update(full=True)
        return update.render_segments(app.console)

    def log_text(self, app) -> str:
        """Return the conversation log as plain text."""
        return "\n".join(line.text for line in app.query_one("#conversation").lines)

    def assert_screen_safe(self, app) -> None:
        """Check the rendered screen and the log carry no injected control sequence."""
        screen = self.rendered(app)
        for sequence in INJECTED:
            self.assertNotIn(sequence, screen, f"{sequence!r} reached the terminal")
        self.assertEqual(C1.findall(screen), [])
        self.assertEqual(forbidden(self.log_text(app)), [])


class ContextUITests(HostileProjectMixin, TerminalUITestMixin, ContextUITestCase):
    """Project blocks, refresh output, notes, status lines and chat replies in the terminal UI."""

    def setUp(self) -> None:
        """Replace the default project with the hostile one."""
        super().setUp()
        self.root = self.make_project(self.root.parent / "hostile")
        self.store = ContextStore(self.root.parent / "store")

    async def test_project_refresh_notes_and_status(self) -> None:
        """/project, /refresh, notes, /session and the status lines are defused."""
        app = self.app()
        async with app.run_test(size=(160, 60)) as pilot:
            await self.ready(pilot)
            await self.send(pilot, "/project")
            await pilot.pause()
            write(self.root, f"new{OSC_TITLE}{C1_CSI}file.py", "z = 3\n")
            await self.send(pilot, "/refresh")
            await self.wait_for(pilot, lambda: "Added: new" in self.log_text(app))
            await self.send(pilot, f"/todo check{OSC_52}{C1_OSC}this")
            await self.send(pilot, f"/task fix{CSI}it")
            await self.send(pilot, "/session")
            await pilot.pause()
            text = self.log_text(app)
            for part in ("left[2jpad31m", "jest ]0;PWNED]52;c;", "friendly", UNICODE,
                         "new]0;PWNED31mfile.py", "Recorded: check]52;c;", "0;C1TITLEthis"):
                self.assertIn(part, text)
            for widget in ("#context-status", "#status"):
                self.assertEqual(forbidden(str(app.query_one(widget).render())), [])
            self.assert_screen_safe(app)

    async def test_model_reply_keeps_layout(self) -> None:
        """A hostile chat reply is defused; its lines and tab indentation survive."""
        answer = f"Here{OSC_TITLE} you go{C1_CSI}:\ndef f():\n\treturn 1{CSI}\n{UNICODE}{OSC_52}"
        app = self.app(FakeOllama(replies=[answer]))
        async with app.run_test(size=(160, 60)) as pilot:
            await self.ready(pilot)
            await self.send(pilot, "explain")
            await self.wait_for(pilot, lambda: "return 1" in self.log_text(app))
            lines = self.log_text(app).splitlines()
            self.assertIn("Here]0;PWNED you go31m:", lines)
            self.assertIn("def f():", lines)
            self.assertTrue(any(re.fullmatch(r"\s+return 1\[2J", line) for line in lines), lines)
            self.assertTrue(any(line.startswith(UNICODE) for line in lines))
            self.assert_screen_safe(app)


class PlanUITests(HostileProjectMixin, TerminalUITestMixin, ContextUITestCase):
    """A hostile model-written plan in the terminal UI."""

    async def test_plan_block_and_status_line(self) -> None:
        """The plan block, the task view and the plan status line are defused."""
        app = self.app(PlanningOllama([hostile_plan_reply()]))
        async with app.run_test(size=(160, 60)) as pilot:
            await self.ready(pilot)
            await self.send(pilot, "/plan create add export")
            await self.wait_for(pilot, lambda: "Tasks (2):" in self.log_text(app))
            await self.wait_for(pilot, lambda: app._plan_cancel is None)
            for command in ("/plan status", "/plan next", "/plan list"):
                await self.send(pilot, command)
                await pilot.pause()
            self.assertIn("Build[2Jit]0;PWNED", self.log_text(app))
            status = str(app.query_one("#plan-status").render())
            self.assertEqual(forbidden(status), [])
            self.assertIn("Add export]0;PWNED31m", status)
            self.assert_screen_safe(app)


class ToolEventUITests(TerminalUITestMixin, ToolUITestCase):
    """Tool requests, results, errors and answers in the terminal UI."""

    async def test_tool_events_and_answer(self) -> None:
        """Hostile tool arguments, errors, results and model text are defused."""
        (self.project / f"evil{FILE_PAYLOAD}name.py").write_text(f"print('{OSC_52}')\n")
        app = self.app(FixedGate(CAP_VERIFIED), [
            reply(f"Looking{OSC_TITLE}", calls=[tool_call("read_file", path=f"missing{C1_CSI}{CSI}.py")]),
            reply(calls=[tool_call("list_files")]),
            reply(f"Done{OSC_52}{C1_OSC}\n\tindented {UNICODE}"),
        ])
        async with app.run_test(size=(160, 60)) as pilot:
            await pilot.pause()
            await self.send(pilot)
            await self.wait_for(pilot, lambda: "indented" in self.log_text(app))
            text = self.log_text(app)
            for part in ("Looking]0;PWNED", "Tool requested: read_file", "missing", "Tool error",
                         "Tool result (list_files", "evil", "Done]52;c;"):
                self.assertIn(part, text)
            self.assertTrue(any(re.fullmatch(rf"\s+indented {UNICODE}", line) for line in text.splitlines()))
            self.assert_screen_safe(app)

    async def test_approval_dialog(self) -> None:
        """The approval dialog shows hostile arguments without raw controls."""
        text = f"hi{ALL.replace(chr(0), '')}{UNICODE}"  # tool arguments may not contain NUL
        app = self.app(FixedGate(CAP_VERIFIED),
                       [reply(calls=[tool_call("write_note", text=text)]), reply("ok")],
                       protected=True)
        async with app.run_test(size=(160, 60)) as pilot:
            await pilot.pause()
            await self.send(pilot)
            await self.wait_for(pilot, lambda: isinstance(app.screen, ApprovalScreen))
            await pilot.pause()
            details = str(app.screen.query_one("#approval-details").render())
            self.assertEqual(forbidden(details), [])
            self.assertIn("write_note", details)
            self.assertIn("characters", details)  # Large/sensitive argument bodies are abbreviated.
            self.assertNotIn(CSI, details)
            self.assertNotIn(OSC_TITLE, details)
            self.assert_screen_safe(app)
            await pilot.press("escape")


if __name__ == "__main__":
    unittest.main()
