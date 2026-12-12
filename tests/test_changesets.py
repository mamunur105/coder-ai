"""Phase 4.4: changesets and rollback (ADR-027)."""

import tempfile
import unittest
import unittest.mock
from pathlib import Path

import audit_isolation  # noqa: F401

from coder_ai import audit
from coder_ai.audit import set_journal
from coder_ai.changesets.store import ChangesetStore, changesets_root
from coder_ai.tools.builtin.changesets import changeset_tool_specs
from coder_ai.tools.builtin.writes import write_tool_specs
from coder_ai.tools.executor import ToolExecutor, TurnState
from coder_ai.tools.results import STATUS_ERROR, STATUS_REJECTED, STATUS_SUCCESS
from coder_ai.tools.schema import ToolCall
from coder_ai.tools.workspace import Workspace
from test_audit_integration import Journaled
from test_file_writes import WriteSetup


class ChangesetWriteSetup(WriteSetup):
    """Writes with an isolated changeset store."""

    def setUp(self) -> None:
        """Create project, executor, and a private changeset folder."""
        super().setUp()
        self.changeset_home = Path(self.folder.name) / "changesets"
        self.changeset_home.mkdir(parents=True, exist_ok=True)
        self.store = ChangesetStore(self.root, root=self.changeset_home)
        self._patch_root = unittest.mock.patch(
            "coder_ai.changesets.store.changesets_root",
            return_value=self.changeset_home)
        self._patch_root.start()
        self.addCleanup(self._patch_root.stop)
        for spec in changeset_tool_specs(self.workspace):
            self.registry.register(spec)
        self.executor.close()
        self.executor = ToolExecutor(self.registry, self._approve)
        self.addCleanup(self.executor.close)

    def rollback(self, changeset_id: str, approve: bool = True):
        """Run rollback_changeset with optional scripted approval."""
        self.answer = approve
        return self.call("rollback_changeset", changeset_id=changeset_id)

    def changeset_registry(self):
        from coder_ai.tools.registry import ToolRegistry

        registry = ToolRegistry()
        for spec in [*write_tool_specs(self.workspace), *changeset_tool_specs(self.workspace)]:
            registry.register(spec)
        return registry


class RollbackFlowTests(ChangesetWriteSetup):
    """Create, modify, list, and roll back."""

    def test_create_and_rollback_removes_file(self) -> None:
        """Rollback of a create removes the file exactly."""
        (self.root / "notes").mkdir()
        result = self.call("create_file", path="notes/new.txt", content="ai text")
        self.assertEqual(result.status, STATUS_SUCCESS)
        self.assertTrue((self.root / "notes/new.txt").is_file())
        listed = self.call("list_changesets")
        cid = listed.content["changesets"][0]["id"]
        self.answer = True
        reg = self.changeset_registry()
        executor = ToolExecutor(reg, self._approve)
        self.addCleanup(executor.close)
        rolled = executor.execute(ToolCall("rollback_changeset", {"changeset_id": cid}),
                                  TurnState())
        self.assertEqual(rolled.status, STATUS_SUCCESS)
        self.assertFalse((self.root / "notes/new.txt").exists())
        again = executor.execute(ToolCall("rollback_changeset", {"changeset_id": cid}),
                                 TurnState())
        self.assertIn(again.status, (STATUS_ERROR, STATUS_REJECTED))
        self.assertIn("already rolled back", again.error.lower())

    def test_modify_restores_original_bytes(self) -> None:
        """Rollback restores the exact pre-AI content and mode."""
        path = self.root / "src.txt"
        path.write_text("original\n", encoding="utf-8")
        path.chmod(0o600)
        result = self.call("write_file", path="src.txt", content="ai version\n")
        self.assertEqual(result.status, STATUS_SUCCESS)
        self.assertEqual(path.read_text(encoding="utf-8"), "ai version\n")
        cid = self.call("list_changesets").content["changesets"][0]["id"]
        reg = self.changeset_registry()
        executor = ToolExecutor(reg, self._approve)
        self.addCleanup(executor.close)
        rolled = executor.execute(ToolCall("rollback_changeset", {"changeset_id": cid}),
                                  TurnState())
        self.assertEqual(rolled.status, STATUS_SUCCESS)
        self.assertEqual(path.read_text(encoding="utf-8"), "original\n")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_grouped_by_correlation(self) -> None:
        """Two writes in one correlation share one changeset."""
        (self.root / "a").mkdir()
        (self.root / "b").mkdir()
        (self.root / "a" / "one.txt").write_text("x", encoding="utf-8")
        (self.root / "b" / "two.txt").write_text("y", encoding="utf-8")
        group = "groupabc12"
        with audit.correlation(group):
            self.call("create_file", path="a/three.txt", content="new")
            self.call("write_file", path="b/two.txt", content="changed")
        listed = self.call("list_changesets").content["changesets"]
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["id"], group)
        self.assertEqual(listed[0]["files"], 2)

    def test_user_edit_blocks_rollback(self) -> None:
        """If the user changes a file after the AI, rollback is refused."""
        file = self.root / "edit.txt"
        file.write_text("start", encoding="utf-8")
        self.call("write_file", path="edit.txt", content="ai")
        cid = self.call("list_changesets").content["changesets"][0]["id"]
        file.write_text("user edit", encoding="utf-8")
        result = self.rollback(cid)
        self.assertEqual(result.status, STATUS_REJECTED)
        self.assertIn("no longer match", result.error)
        self.assertEqual(file.read_text(encoding="utf-8"), "user edit")

    def test_prepare_refuses_conflict_before_approval(self) -> None:
        """Conflicts are detected before the approval dialog."""
        file = self.root / "prep.txt"
        file.write_text("old", encoding="utf-8")
        self.call("write_file", path="prep.txt", content="ai")
        cid = self.call("list_changesets").content["changesets"][0]["id"]
        file.write_text("user", encoding="utf-8")
        asked_before = len(self.asked)
        result = self.rollback(cid)
        self.assertEqual(result.status, STATUS_REJECTED)
        self.assertEqual(len(self.asked), asked_before)

    def test_missing_blob_refuses_rollback(self) -> None:
        """Corrupt storage refuses rollback."""
        path = self.root / "x.txt"
        path.write_text("old", encoding="utf-8")
        self.call("write_file", path="x.txt", content="new")
        cid = self.call("list_changesets").content["changesets"][0]["id"]
        manifest = self.store.load(cid)
        blob = manifest.entries[0].before_blob
        assert blob is not None
        (self.changeset_home / "projects" / self.store.project_id / "blobs" / blob).unlink()
        result = self.rollback(cid)
        self.assertEqual(result.status, STATUS_REJECTED)
        self.assertIn("snapshot", result.error.lower())

    def test_rollback_denied_without_approval(self) -> None:
        """Rejected approval leaves files unchanged."""
        file = self.root / "deny.txt"
        file.write_text("v1", encoding="utf-8")
        self.call("write_file", path="deny.txt", content="v2")
        cid = self.call("list_changesets").content["changesets"][0]["id"]
        result = self.rollback(cid, approve=False)
        self.assertEqual(result.status, STATUS_REJECTED)
        self.assertEqual(file.read_text(encoding="utf-8"), "v2")

    def test_persists_across_new_store(self) -> None:
        """Changesets survive a new process opening the same folder."""
        (self.root / "d").mkdir()
        self.call("create_file", path="d/p.txt", content="stay")
        cid = self.call("list_changesets").content["changesets"][0]["id"]
        again = ChangesetStore(self.root, root=self.changeset_home)
        loaded = again.load(cid)
        self.assertEqual(len(loaded.entries), 1)


class ChangesetSecurityTests(ChangesetWriteSetup):
    """Path and symlink rules on rollback."""

    def test_symlink_target_not_restored(self) -> None:
        """Rollback does not follow a symlink path."""
        if not hasattr(__import__("os"), "O_NOFOLLOW"):
            self.skipTest("O_NOFOLLOW unavailable")
        real = self.root / "real.txt"
        real.write_text("safe", encoding="utf-8")
        link = self.root / "link.txt"
        link.symlink_to("real.txt")
        self.call("write_file", path="real.txt", content="ai")
        cid = self.call("list_changesets").content["changesets"][0]["id"]
        result = self.rollback(cid)
        self.assertEqual(result.status, STATUS_SUCCESS)
        self.assertEqual(real.read_text(encoding="utf-8"), "safe")
        self.assertTrue(link.is_symlink())

    def test_outside_path_not_in_changeset(self) -> None:
        """Writes outside the project never record a changeset."""
        result = self.call("create_file", path="../escape.txt", content="nope")
        self.assertIn(result.status, (STATUS_ERROR, STATUS_REJECTED))
        listed = self.call("list_changesets").content["changesets"]
        self.assertEqual(listed, [])


class ChangesetFailureTests(ChangesetWriteSetup):
    """Failed writes do not leave changesets."""

    def test_rejected_write_has_no_changeset(self) -> None:
        """A denied create does not record a changeset."""
        self.answer = False
        (self.root / "z").mkdir()
        self.call("create_file", path="z/nope.txt", content="x")
        self.assertEqual(self.call("list_changesets").content["changesets"], [])


class ChangesetAuditTests(ChangesetWriteSetup):
    """Audit metadata for changesets."""

    def test_recorded_event_has_no_paths(self) -> None:
        """changeset.recorded lists counts only."""
        (self.root / "m").mkdir()
        self.call("create_file", path="m/a.txt", content="secret-CANARY")
        text = self.journal_text()
        self.assertIn("changeset.recorded", text)
        self.assertNotIn("secret-CANARY", text)
        self.assertNotIn("m/a.txt", text)


if __name__ == "__main__":
    unittest.main()