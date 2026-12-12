"""Phase 4.3: safe file writes through the policy engine (ADR-025)."""

import os
import stat
import tempfile
import time
import unittest
from pathlib import Path

import audit_isolation  # noqa: F401  Keeps tests off the real audit journal.

from coder_ai.audit import AuditJournal, set_journal
from coder_ai.tools.builtin.writes import FileWrites, write_tool_specs
from coder_ai.tools.commit import commit_or_abort
from coder_ai.tools.executor import ToolExecutor, TurnState
from coder_ai.tools.permissions import PermissionLevel
from coder_ai.tools.registry import ToolRegistry
from coder_ai.tools.results import (
    STATUS_ERROR,
    STATUS_REJECTED,
    STATUS_SUCCESS,
    STATUS_TIMEOUT,
)
from coder_ai.tools.schema import ToolCall, ToolSpec
from coder_ai.tools.workspace import Workspace
from test_audit_integration import FailingStore, Journaled

CANARY = "CANARY-FILE-CONTENTS-do-not-audit"
OUTSIDE = "OUTSIDE-CANARY-not-this-file"


class WriteSetup(Journaled):
    """A disposable project, an outside folder, and an executor with a recording approver."""

    def setUp(self) -> None:
        """Create the project and an approver that records each request."""
        super().setUp()
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name) / "project"
        self.outside = Path(self.folder.name) / "outside"
        self.root.mkdir()
        self.outside.mkdir()
        (self.outside / "secret.txt").write_text(OUTSIDE, encoding="utf-8")
        self.workspace = Workspace(self.root)
        self.asked: list = []
        self.answer: bool | Exception = True
        self.registry = ToolRegistry()
        for spec in write_tool_specs(self.workspace):
            self.registry.register(spec)
        self.executor = ToolExecutor(self.registry, self._approve)
        self.addCleanup(self.executor.close)

    def _approve(self, request):
        """Record the approval request and return the scripted answer."""
        self.asked.append(request)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    def call(self, name: str, **arguments):
        """Execute one write call."""
        return self.executor.execute(ToolCall(name, arguments), TurnState())

    def text(self, relative: str) -> str:
        """Return a project file's text."""
        return (self.root / relative).read_text(encoding="utf-8")

    def temps(self) -> list[str]:
        """Return leftover temporary write files anywhere under the project."""
        return [path.name for path in self.root.rglob(".coder-ai-*.tmp")]


class CreateTests(WriteSetup):
    """create_file makes a new file only after one approval, and never overwrites."""

    def test_create_writes_after_approval(self) -> None:
        """An approved create writes the exact text and records a protected run."""
        result = self.call("create_file", path="notes/todo.txt", content="hello " + CANARY)
        self.assertEqual(result.status, STATUS_REJECTED)
        self.assertIn("does not exist", result.error)
        (self.root / "notes").mkdir()
        result = self.call("create_file", path="notes/todo.txt", content="hello " + CANARY)
        self.assertEqual(result.status, STATUS_SUCCESS)
        self.assertEqual(self.text("notes/todo.txt"), "hello " + CANARY)
        self.assertEqual(result.content["created"], True)
        self.assertEqual(len(self.asked), 1)
        self.assertFalse(self.asked[0].destructive)
        self.assertIn("Creates a new file", self.asked[0].impact)
        self.assertIn(CANARY, self.asked[0].impact)
        self.assertNotIn(CANARY, self.journal_text())
        self.assertEqual(self.outcomes("tool.protected_run"), ["requested", "succeeded"])
        self.assertEqual(self.records("policy.decided")[-1]["metadata"]["reason"],
                         "write_requires_approval")
        self.assertEqual(self.temps(), [])

    def test_create_does_not_overwrite(self) -> None:
        """An existing file is left untouched, and nobody is asked to overwrite it."""
        target = self.root / "keep.txt"
        target.write_text("original", encoding="utf-8")
        result = self.call("create_file", path="keep.txt", content="replaced")
        self.assertEqual(result.status, STATUS_REJECTED)
        self.assertEqual(target.read_text(encoding="utf-8"), "original")
        self.assertEqual(self.asked, [])

    def test_denied_and_unapproved_creates_do_not_write(self) -> None:
        """No approver, a refusal, and a broken dialog leave the project unchanged."""
        (self.root / "dir").mkdir()
        for answer, label in ((False, "refused"), (None, "nobody")):
            with self.subTest(label=label):
                self.asked.clear()
                executor = (ToolExecutor(self.registry) if answer is None
                            else ToolExecutor(self.registry, lambda request: False))
                self.addCleanup(executor.close)
                result = executor.execute(
                    ToolCall("create_file", {"path": "dir/a.txt", "content": CANARY}), TurnState())
                self.assertEqual(result.status, STATUS_REJECTED)
                self.assertFalse((self.root / "dir" / "a.txt").exists())
        self.answer = RuntimeError("dialog broke")
        result = self.call("create_file", path="dir/b.txt", content=CANARY)
        self.assertEqual(result.status, STATUS_REJECTED)
        self.assertIn("could not be obtained", result.error)
        self.assertFalse((self.root / "dir" / "b.txt").exists())
        self.assertNotIn(CANARY, self.journal_text())


class ReplaceAndEditTests(WriteSetup):
    """write_file and edit_file are destructive and bound to the bytes the user saw."""

    def test_replace_shows_a_diff_and_keeps_permissions(self) -> None:
        """Replacing a file needs typed confirmation and preserves its permission bits."""
        target = self.root / "app.py"
        target.write_text("print(1)\n", encoding="utf-8")
        target.chmod(0o755)
        result = self.call("write_file", path="app.py", content="print(2)\n")
        self.assertEqual(result.status, STATUS_SUCCESS)
        self.assertEqual(self.text("app.py"), "print(2)\n")
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o755)
        request = self.asked[0]
        self.assertTrue(request.destructive)
        self.assertIn("print(1)", request.impact)
        self.assertIn("print(2)", request.impact)
        self.assertEqual(self.records("policy.decided")[-1]["metadata"]["reason"],
                         "destructive_requires_confirmation")
        self.assertEqual(self.temps(), [])

    def test_replace_strips_setuid(self) -> None:
        """A replaced file does not keep setuid or setgid."""
        target = self.root / "tool.sh"
        target.write_text("echo hi\n", encoding="utf-8")
        target.chmod(0o4755)
        result = self.call("write_file", path="tool.sh", content="echo bye\n")
        self.assertEqual(result.status, STATUS_SUCCESS)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode) & 0o7000, 0)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode) & 0o777, 0o755)

    def test_file_changed_during_approval_is_not_overwritten(self) -> None:
        """If the file changes while the user is being asked, the write is refused."""
        target = self.root / "live.txt"
        target.write_text("before\n", encoding="utf-8")

        def change_then_approve(request):
            """Change the file after the preview and then approve."""
            self.asked.append(request)
            target.write_text("someone else\n", encoding="utf-8")
            return True

        executor = ToolExecutor(self.registry, change_then_approve)
        self.addCleanup(executor.close)
        result = executor.execute(
            ToolCall("write_file", {"path": "live.txt", "content": "model\n"}), TurnState())
        self.assertEqual(result.status, STATUS_ERROR)
        self.assertIn("changed", result.error)
        self.assertEqual(target.read_text(encoding="utf-8"), "someone else\n")
        self.assertEqual(self.outcomes("tool.protected_run"), ["requested", "failed"])

    def test_edit_replaces_one_occurrence_only(self) -> None:
        """edit_file changes a unique span and refuses a missing or repeated one."""
        (self.root / "src.txt").write_text("alpha beta alpha\n", encoding="utf-8")
        missing = self.call("edit_file", path="src.txt", old_text="gamma", new_text="x")
        self.assertEqual(missing.status, STATUS_REJECTED)
        repeated = self.call("edit_file", path="src.txt", old_text="alpha", new_text="A")
        self.assertEqual(repeated.status, STATUS_REJECTED)
        self.assertIn("2 times", repeated.error)
        once = self.call("edit_file", path="src.txt", old_text="beta", new_text="BETA")
        self.assertEqual(once.status, STATUS_SUCCESS)
        self.assertEqual(self.text("src.txt"), "alpha BETA alpha\n")
        self.assertTrue(self.asked[-1].destructive)
        self.assertEqual(self.text("src.txt").count("BETA"), 1)

    def test_hard_link_keeps_the_other_name(self) -> None:
        """Replacing one name does not change another hard link to the old bytes."""
        first = self.root / "one.txt"
        second = self.root / "two.txt"
        first.write_text("old\n", encoding="utf-8")
        os.link(first, second)
        result = self.call("write_file", path="one.txt", content="new\n")
        self.assertEqual(result.status, STATUS_SUCCESS)
        self.assertEqual(first.read_text(encoding="utf-8"), "new\n")
        self.assertEqual(second.read_text(encoding="utf-8"), "old\n")


class BoundaryTests(WriteSetup):
    """Paths outside the project, symlinks, secrets and ignored folders are not written."""

    def test_traversal_and_absolute_paths_are_refused(self) -> None:
        """Parent segments, absolute paths and home paths do not escape the project."""
        outside = self.outside / "secret.txt"
        before = outside.read_text(encoding="utf-8")
        for path in ("../outside/secret.txt", "/etc/passwd", "~/secret.txt",
                     "notes/../../outside/secret.txt", "foo/../../../etc/passwd"):
            with self.subTest(path=path):
                result = self.call("create_file", path=path, content="pwned")
                self.assertEqual(result.status, STATUS_REJECTED)
                self.assertEqual(outside.read_text(encoding="utf-8"), before)
        self.assertEqual(self.asked, [])

    def test_symlink_escape_and_internal_symlink_are_refused(self) -> None:
        """A symlink is never followed, including one that stays inside the project."""
        os.symlink(self.outside / "secret.txt", self.root / "leak.txt")
        os.symlink(self.outside, self.root / "linked_dir")
        inside = self.root / "real.txt"
        inside.write_text("real\n", encoding="utf-8")
        os.symlink(inside, self.root / "inner.txt")
        for name, arguments in (
                ("create", {"path": "linked_dir/owned.txt", "content": "pwned"}),
                ("replace", {"path": "leak.txt", "content": "pwned"}),
                ("replace-inner", {"path": "inner.txt", "content": "pwned"})):
            with self.subTest(name=name):
                tool = "create_file" if name == "create" else "write_file"
                result = self.call(tool, **arguments)
                self.assertIn(result.status, (STATUS_REJECTED, STATUS_ERROR))
        self.assertEqual((self.outside / "secret.txt").read_text(encoding="utf-8"), OUTSIDE)
        self.assertFalse((self.outside / "owned.txt").exists())
        self.assertEqual(inside.read_text(encoding="utf-8"), "real\n")
        self.assertTrue((self.root / "inner.txt").is_symlink())
        self.assertTrue((self.root / "leak.txt").is_symlink())

    def test_sensitive_and_ignored_paths_are_refused(self) -> None:
        """Secrets and dependency folders are not created or replaced."""
        (self.root / "node_modules").mkdir()
        (self.root / ".git").mkdir()
        (self.root / ".env").write_text("TOKEN=1\n", encoding="utf-8")
        for path in (".env", ".git/config", "node_modules/pkg.js", "keys/id_rsa",
                     "secret.pem"):
            with self.subTest(path=path):
                result = self.call("create_file", path=path, content=CANARY)
                self.assertEqual(result.status, STATUS_REJECTED)
        self.assertEqual((self.root / ".env").read_text(encoding="utf-8"), "TOKEN=1\n")
        self.assertFalse((self.root / ".git" / "config").exists())
        self.assertNotIn(CANARY, self.journal_text())

    def test_binary_and_directory_targets_are_refused(self) -> None:
        """A binary file and a directory are not treated as text to replace."""
        binary = self.root / "app.bin"
        binary.write_bytes(b"a\x00b")
        (self.root / "folder").mkdir()
        binary_result = self.call("write_file", path="app.bin", content="text")
        directory_result = self.call("write_file", path="folder", content="text")
        self.assertEqual(binary_result.status, STATUS_REJECTED)
        self.assertEqual(directory_result.status, STATUS_REJECTED)
        self.assertEqual(binary.read_bytes(), b"a\x00b")


class AuditAndTimeoutTests(WriteSetup):
    """A write that cannot be recorded does not run, and a timeout does not publish."""

    def test_unrecorded_intent_does_not_write(self) -> None:
        """If the protected-run intent cannot be stored, the file is not created."""
        (self.root / "dir").mkdir()

        def fail_intent(store, payload, guard=None):
            """Fail only the protected-run intent."""
            if payload["type"] == "tool.protected_run":
                from coder_ai.audit.sqlite_store import JournalUnavailable
                raise JournalUnavailable("The disk is full.", "disk_full")
            return FailingStore.append(store, payload, guard)

        with unittest.mock.patch.object(FailingStore, "append", fail_intent):
            result = self.call("create_file", path="dir/a.txt", content=CANARY)
        self.assertEqual(result.status, STATUS_REJECTED)
        self.assertIn("not performed", result.error)
        self.assertFalse((self.root / "dir" / "a.txt").exists())

    def test_lost_outcome_leaves_an_unresolved_write(self) -> None:
        """A write that finishes but cannot record its outcome blocks the next protected call."""
        (self.root / "dir").mkdir()
        spec = self.registry.get("create_file")
        assert spec is not None
        original = spec.handler

        def write_then_lose(arguments):
            """Write, then make the outcome record fail."""
            result = original(arguments)
            self.audit_store.failing = True
            return result

        patched = ToolSpec(
            spec.name, spec.description, spec.permission, write_then_lose, spec.params,
            destructive=spec.destructive, describe=spec.describe, prepare=spec.prepare)
        registry = ToolRegistry()
        registry.register(patched)
        executor = ToolExecutor(registry, self._approve)
        self.addCleanup(executor.close)
        result = executor.execute(
            ToolCall("create_file", {"path": "dir/kept.txt", "content": "kept"}), TurnState())
        self.audit_store.failing = False
        self.assertEqual((self.root / "dir" / "kept.txt").read_text(encoding="utf-8"), "kept")
        self.assertIn(result.status, (STATUS_SUCCESS, STATUS_ERROR))
        restarted = AuditJournal(FailingStore(self.audit_store.directory))
        set_journal(restarted)
        blocked = executor.execute(
            ToolCall("create_file", {"path": "dir/next.txt", "content": "no"}), TurnState())
        self.assertEqual(blocked.status, STATUS_REJECTED)
        self.assertIn("no recorded outcome", blocked.error)
        self.assertFalse((self.root / "dir" / "next.txt").exists())

    def test_timeout_does_not_publish(self) -> None:
        """A handler that reaches publish only after the time limit does not replace the file."""
        target = self.root / "slow.txt"
        target.write_text("before\n", encoding="utf-8")
        registry = ToolRegistry()

        def slow_then_publish(arguments):
            """Wait past the timeout, then try to publish."""
            del arguments
            time.sleep(0.4)
            def publish() -> None:
                target.write_text("after\n", encoding="utf-8")
            commit_or_abort(publish)
            return {"wrote": True}

        registry.register(ToolSpec(
            "slow_write", "Slow write.", PermissionLevel.WRITE_REQUIRES_APPROVAL,
            slow_then_publish, timeout_seconds=0.1))
        executor = ToolExecutor(registry, lambda request: True)
        self.addCleanup(executor.close)
        result = executor.execute(ToolCall("slow_write", {}), TurnState())
        self.assertEqual(result.status, STATUS_TIMEOUT)
        time.sleep(0.5)
        self.assertEqual(target.read_text(encoding="utf-8"), "before\n")


class DirectPlanTests(unittest.TestCase):
    """Path checks used before approval do not themselves write."""

    def test_prepare_does_not_create_a_file(self) -> None:
        """prepare_create rejects a missing folder and leaves nothing behind."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            tools = FileWrites(Workspace(root))
            with self.assertRaises(Exception):
                tools.prepare_create({"path": "missing/a.txt", "content": "x"})
            self.assertEqual(list(root.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
