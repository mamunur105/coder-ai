"""Persist changeset manifests and snapshot blobs in the user data folder."""

from __future__ import annotations

import hashlib
import json
import os
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import platformdirs

from coder_ai.changesets.context import current_task_scope
from coder_ai.config.editor import atomic_write_text
from coder_ai.config.settings import APP_NAME


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _project_id(root: Path) -> str:
    return hashlib.sha256(str(root.resolve()).encode("utf-8")).hexdigest()[:16]

SCHEMA_VERSION = 1
STATUS_OPEN = "open"
STATUS_ROLLED_BACK = "rolled_back"
KIND_CREATE = "create"
KIND_MODIFY = "modify"

_LOCKS: dict[str, threading.Lock] = {}
_LOCK_GUARD = threading.Lock()


class ChangesetError(Exception):
    """A changeset could not be read, stored or rolled back."""


@dataclass(frozen=True)
class FileEntry:
    """One file change inside a changeset."""

    entry_id: str
    relative_path: str
    kind: str
    tool: str
    before_sha256: str | None
    after_sha256: str
    before_blob: str | None
    mode: int | None
    recorded_at: str


@dataclass(frozen=True)
class Changeset:
    """A grouped set of AI file changes."""

    changeset_id: str
    correlation_id: str | None
    status: str
    created_at: str
    updated_at: str
    entries: tuple[FileEntry, ...]
    plan_id: str | None = None
    task_id: str | None = None
    run_id: str | None = None


@dataclass(frozen=True)
class ChangesetSummary:
    """A short list entry without file paths."""

    changeset_id: str
    status: str
    created_at: str
    entry_count: int
    tools: tuple[str, ...]


def changesets_root(root: Path | None = None) -> Path:
    """Return the folder that holds all project changesets."""
    return (Path(platformdirs.user_data_dir(APP_NAME, appauthor=False)) / "changesets"
            if root is None else root)


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _lock_for(path: Path) -> threading.Lock:
    key = str(path)
    with _LOCK_GUARD:
        lock = _LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _LOCKS[key] = lock
        return lock


def _entry_from_dict(data: dict[str, Any]) -> FileEntry:
    return FileEntry(
        entry_id=str(data["entry_id"]),
        relative_path=str(data["relative_path"]),
        kind=str(data["kind"]),
        tool=str(data["tool"]),
        before_sha256=data.get("before_sha256"),
        after_sha256=str(data["after_sha256"]),
        before_blob=data.get("before_blob"),
        mode=data.get("mode"),
        recorded_at=str(data["recorded_at"]),
    )


def _changeset_from_dict(data: dict[str, Any]) -> Changeset:
    entries = tuple(_entry_from_dict(item) for item in data.get("entries", ()))
    return Changeset(
        changeset_id=str(data["changeset_id"]),
        correlation_id=data.get("correlation_id"),
        status=str(data["status"]),
        created_at=str(data["created_at"]),
        updated_at=str(data["updated_at"]),
        entries=entries,
        plan_id=data.get("plan_id"),
        task_id=data.get("task_id"),
        run_id=data.get("run_id"),
    )


def _changeset_to_dict(changeset: Changeset) -> dict[str, Any]:
    return {
        "schema": SCHEMA_VERSION,
        "changeset_id": changeset.changeset_id,
        "correlation_id": changeset.correlation_id,
        "status": changeset.status,
        "created_at": changeset.created_at,
        "updated_at": changeset.updated_at,
        "plan_id": changeset.plan_id,
        "task_id": changeset.task_id,
        "run_id": changeset.run_id,
        "entries": [
            {
                "entry_id": entry.entry_id,
                "relative_path": entry.relative_path,
                "kind": entry.kind,
                "tool": entry.tool,
                "before_sha256": entry.before_sha256,
                "after_sha256": entry.after_sha256,
                "before_blob": entry.before_blob,
                "mode": entry.mode,
                "recorded_at": entry.recorded_at,
            }
            for entry in changeset.entries
        ],
    }


class ChangesetStore:
    """Read and write changesets for one project."""

    def __init__(self, workspace_root: Path, root: Path | None = None) -> None:
        """Bind to a project folder."""
        self._pid = _project_id(workspace_root)
        self._root = changesets_root(root) / "projects" / self._pid
        self._blobs = self._root / "blobs"
        self._manifests = self._root / "manifests"

    @property
    def project_id(self) -> str:
        """Return the stable project id."""
        return self._pid

    def _manifest_path(self, changeset_id: str) -> Path:
        return self._manifests / f"{changeset_id}.json"

    def _ensure_dirs(self) -> None:
        self._blobs.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._manifests.mkdir(parents=True, exist_ok=True, mode=0o700)

    def _write_blob(self, data: bytes) -> str:
        """Store bytes and return the blob file name (the content hash)."""
        digest = _sha256(data)
        path = self._blobs / digest
        if not path.is_file():
            path.write_bytes(data)
            os.chmod(path, 0o600)
        elif path.read_bytes() != data:
            raise ChangesetError("A snapshot blob disagrees with its hash, so rollback is refused.")
        return digest

    def _read_blob(self, name: str) -> bytes:
        if not name or "/" in name or "\\" in name:
            raise ChangesetError("A snapshot reference is invalid.")
        path = self._blobs / name
        if not path.is_file():
            raise ChangesetError("A snapshot is missing, so rollback is refused.")
        data = path.read_bytes()
        if _sha256(data) != name:
            raise ChangesetError("A snapshot fails its integrity check.")
        return data

    def list_changesets(self) -> list[ChangesetSummary]:
        """Return changesets newest first."""
        if not self._manifests.is_dir():
            return []
        items: list[ChangesetSummary] = []
        for path in sorted(self._manifests.glob("*.json"), reverse=True):
            data = self._read_manifest_file(path)
            if data is None:
                continue
            changeset = _changeset_from_dict(data)
            tools = tuple(dict.fromkeys(entry.tool for entry in changeset.entries))
            items.append(ChangesetSummary(
                changeset.changeset_id, changeset.status, changeset.created_at,
                len(changeset.entries), tools))
        return items

    def load(self, changeset_id: str) -> Changeset:
        """Return one changeset."""
        path = self._manifest_path(changeset_id)
        data = self._read_manifest_file(path)
        if data is None:
            raise ChangesetError(f"No changeset {changeset_id!r} is saved for this project.")
        return _changeset_from_dict(data)

    def _read_manifest_file(self, path: Path) -> dict[str, Any] | None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as error:
            raise ChangesetError(f"The changeset file {path.name} cannot be read.") from error
        if not isinstance(data, dict) or data.get("schema") != SCHEMA_VERSION:
            raise ChangesetError(f"The changeset file {path.name} is not valid.")
        return data

    def append_entry(
        self,
        changeset_id: str,
        correlation_id: str | None,
        *,
        relative_path: str,
        kind: str,
        tool: str,
        before: bytes | None,
        after: bytes,
        mode: int | None,
    ) -> Changeset:
        """Append one entry after a successful write and return the updated changeset."""
        if kind not in (KIND_CREATE, KIND_MODIFY):
            raise ChangesetError("Internal changeset kind is invalid.")
        path = self._manifest_path(changeset_id)
        lock = _lock_for(path)
        with lock:
            self._ensure_dirs()
            existing = self._read_manifest_file(path)
            scope = current_task_scope()
            if existing is None:
                created = _now()
                changeset = Changeset(
                    changeset_id, correlation_id, STATUS_OPEN, created, created, (),
                    plan_id=scope.plan_id if scope else None,
                    task_id=scope.task_id if scope else None,
                    run_id=scope.run_id if scope else None)
            else:
                changeset = _changeset_from_dict(existing)
                if changeset.status != STATUS_OPEN:
                    raise ChangesetError("That changeset was already rolled back.")
            before_blob = None
            before_sha = None
            if before is not None:
                before_blob = self._write_blob(before)
                before_sha = _sha256(before)
            entry = FileEntry(
                str(uuid.uuid4()),
                relative_path,
                kind,
                tool,
                before_sha,
                _sha256(after),
                before_blob,
                mode,
                _now(),
            )
            updated = Changeset(
                changeset.changeset_id,
                changeset.correlation_id or correlation_id,
                changeset.status,
                changeset.created_at,
                _now(),
                changeset.entries + (entry,),
                plan_id=changeset.plan_id or (scope.plan_id if scope else None),
                task_id=changeset.task_id or (scope.task_id if scope else None),
                run_id=changeset.run_id or (scope.run_id if scope else None),
            )
            self._save(updated)
            return updated

    def _save(self, changeset: Changeset) -> None:
        atomic_write_text(self._manifest_path(changeset.changeset_id), json.dumps(
            _changeset_to_dict(changeset), indent=1, ensure_ascii=False) + "\n")

    def verify_integrity(self, changeset: Changeset) -> None:
        """Refuse if blobs or hashes are missing or inconsistent."""
        for entry in changeset.entries:
            if entry.kind == KIND_MODIFY:
                if not entry.before_blob or not entry.before_sha256 or entry.mode is None:
                    raise ChangesetError("A modify entry is incomplete.")
                data = self._read_blob(entry.before_blob)
                if _sha256(data) != entry.before_sha256:
                    raise ChangesetError("A snapshot fails its integrity check.")
            elif entry.kind == KIND_CREATE:
                if entry.before_blob or entry.before_sha256:
                    raise ChangesetError("A create entry is inconsistent.")

    def mark_rolled_back(self, changeset_id: str) -> None:
        """Mark a changeset rolled back after a successful restore."""
        path = self._manifest_path(changeset_id)
        lock = _lock_for(path)
        with lock:
            data = self._read_manifest_file(path)
            if data is None:
                raise ChangesetError(f"No changeset {changeset_id!r} is saved for this project.")
            changeset = _changeset_from_dict(data)
            if changeset.status == STATUS_ROLLED_BACK:
                raise ChangesetError("That changeset was already rolled back.")
            rolled = Changeset(
                changeset.changeset_id,
                changeset.correlation_id,
                STATUS_ROLLED_BACK,
                changeset.created_at,
                _now(),
                changeset.entries,
            )
            self._save(rolled)

    def before_bytes(self, entry: FileEntry) -> bytes | None:
        """Return the stored before bytes for a modify entry."""
        if entry.before_blob is None:
            return None
        return self._read_blob(entry.before_blob)