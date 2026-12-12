"""Restore project files from a stored changeset."""

from __future__ import annotations

import os
import stat

from coder_ai.changesets.store import (
    KIND_CREATE,
    KIND_MODIFY,
    STATUS_OPEN,
    STATUS_ROLLED_BACK,
    Changeset,
    ChangesetError,
    ChangesetStore,
    FileEntry,
)
from coder_ai.tools.builtin import writes as wf
from coder_ai.tools.commit import commit_or_abort
from coder_ai.tools.schema import ToolError
from coder_ai.tools.workspace import Workspace, WorkspaceError


class RollbackConflict(ToolError):
    """A file changed after the AI write, so rollback was refused."""

    def __init__(self, paths: list[str]) -> None:
        """List conflicting relative paths without file contents."""
        shown = ", ".join(paths[:8])
        if len(paths) > 8:
            shown += f", and {len(paths) - 8} more"
        super().__init__(
            "Rollback was refused because these files no longer match the AI change: "
            f"{shown}. Nothing was overwritten.")
        self.paths = paths


def _current_hash(workspace: Workspace, relative: str) -> str | None:
    """Return the file hash, or None if missing."""
    parent, name = wf._open_parent(workspace, relative)
    try:
        info = wf._lstat(parent, name)
        if info is None:
            return None
        if stat.S_ISLNK(info.st_mode):
            raise WorkspaceError(f"'{wf._display(relative)}' is a symlink.")
        current, _mode = wf._read_regular(parent, name, relative)
        return wf._sha256(current)
    finally:
        parent.close()


def find_conflicts(workspace: Workspace, changeset: Changeset) -> list[str]:
    """Return relative paths that no longer match the post-AI hash."""
    conflicts: list[str] = []
    for entry in changeset.entries:
        current = _current_hash(workspace, entry.relative_path)
        if entry.kind == KIND_CREATE:
            if current is None:
                continue
            if current != entry.after_sha256:
                conflicts.append(entry.relative_path)
        elif current != entry.after_sha256:
            conflicts.append(entry.relative_path)
    return conflicts


def rollback_changeset(
    workspace: Workspace,
    changeset_id: str,
    *,
    store: ChangesetStore | None = None,
) -> dict[str, object]:
    """Revert every entry in the changeset, or raise without partial restore."""
    changeset_store = store or ChangesetStore(workspace.root)
    changeset = changeset_store.load(changeset_id)
    if changeset.status == STATUS_ROLLED_BACK:
        raise ChangesetError("That changeset was already rolled back.")
    if changeset.status != STATUS_OPEN:
        raise ChangesetError("That changeset cannot be rolled back.")
    changeset_store.verify_integrity(changeset)
    conflicts = find_conflicts(workspace, changeset)
    if conflicts:
        raise RollbackConflict(conflicts)
    restored: list[str] = []
    for entry in reversed(changeset.entries):
        _restore_entry(workspace, changeset_store, entry)
        restored.append(entry.relative_path)
    changeset_store.mark_rolled_back(changeset_id)
    return {"changeset_id": changeset_id, "restored": restored, "files": len(restored)}


def _restore_entry(workspace: Workspace, store: ChangesetStore, entry: FileEntry) -> None:
    if entry.kind == KIND_CREATE:
        _rollback_create(workspace, entry)
        return
    before = store.before_bytes(entry)
    if before is None or entry.mode is None:
        raise ChangesetError("A modify entry is incomplete.")
    _rollback_modify(workspace, entry, before)


def _rollback_create(workspace: Workspace, entry: FileEntry) -> None:
    parent, name = wf._open_parent(workspace, entry.relative_path)

    def publish() -> None:
        info = wf._lstat(parent, name)
        if info is None:
            return
        current, _mode = wf._read_regular(parent, name, entry.relative_path)
        if wf._sha256(current) != entry.after_sha256:
            raise RollbackConflict([entry.relative_path])
        os.unlink(name, dir_fd=parent.fd)
        wf._fsync_dir(parent)

    try:
        commit_or_abort(publish)
    finally:
        parent.close()


def _rollback_modify(workspace: Workspace, entry: FileEntry, before: bytes) -> None:
    parent, name = wf._open_parent(workspace, entry.relative_path)
    temp: str | None = None
    try:
        current, _mode = wf._read_regular(parent, name, entry.relative_path)
        if wf._sha256(current) != entry.after_sha256:
            raise RollbackConflict([entry.relative_path])
        temp = wf._write_temp(parent, before)

        def publish() -> None:
            assert temp is not None
            again, _mode = wf._read_regular(parent, name, entry.relative_path)
            if wf._sha256(again) != entry.after_sha256:
                raise RollbackConflict([entry.relative_path])
            os.chmod(temp, entry.mode, dir_fd=parent.fd, follow_symlinks=False)
            os.replace(temp, name, src_dir_fd=parent.fd, dst_dir_fd=parent.fd)
            wf._fsync_dir(parent)

        commit_or_abort(publish)
    finally:
        if temp is not None:
            wf._unlink(parent, temp)
        parent.close()