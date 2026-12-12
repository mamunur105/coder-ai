"""Persist project indexes and sessions in the CODER AI data folder, never in the project."""

import hashlib
import json
import os
import shutil
from pathlib import Path
from typing import Any

import platformdirs

from coder_ai import audit
from coder_ai.audit import AuditEvent, Outcome, Resource, ResourceKind
from coder_ai.config.editor import atomic_write_text
from coder_ai.config.settings import APP_NAME
from coder_ai.context.index import ProjectIndex
from coder_ai.context.memory import SESSION_ID, Session

PROJECT_FILE = "project.json"
INDEX_FILE = "index.json"
ACTIVE_FILE = "active-session"
SESSIONS_DIR = "sessions"


def context_root() -> Path:
    """Return the per-user folder that holds all project context."""
    return Path(platformdirs.user_data_dir(APP_NAME, appauthor=False)) / "context"


def deletion(scope: str, pid: str | None, kind: ResourceKind = ResourceKind.CONTEXT
             ) -> AuditEvent:
    """Return the audit intent for deleting saved context (a critical event)."""
    return AuditEvent("context.deleted", Outcome.REQUESTED, audit.USER,
                      resource=Resource(kind, scope.replace("_", "-")),
                      project_id=audit.project_ref(pid), metadata={"scope": scope})


def project_id(root: Path) -> str:
    """Return a stable ID for a project folder, derived from its resolved path."""
    return hashlib.sha256(str(root).encode("utf-8")).hexdigest()[:16]


class ContextStore:
    """Read and write context files; unreadable or corrupted files are reported, not fatal."""

    def __init__(self, root: Path | None = None) -> None:
        """Use the given folder, or the default data folder."""
        self.root = context_root() if root is None else root
        self.problems: list[str] = []

    def project_dir(self, pid: str) -> Path:
        """Return the folder for one project."""
        return self.root / "projects" / pid

    def _mkdir(self, path: Path) -> None:
        """Create a private folder."""
        path.mkdir(parents=True, exist_ok=True, mode=0o700)

    def write_json(self, path: Path, data: dict[str, Any]) -> None:
        """Write JSON atomically in a private folder."""
        self._mkdir(path.parent)
        atomic_write_text(path, json.dumps(data, indent=1, ensure_ascii=False) + "\n")

    def read_json(self, path: Path) -> dict[str, Any] | None:
        """Return a JSON object, or None if missing; record corruption as a problem."""
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as error:
            self.problems.append(f"Could not read {path.name}: {error}")
            return None
        if not isinstance(data, dict):
            self.problems.append(f"{path.name} is not a JSON object")
            return None
        return data

    # Project and index ---------------------------------------------------------------

    def register_project(self, pid: str, root: Path) -> None:
        """Record which folder a project ID belongs to."""
        path = self.project_dir(pid) / PROJECT_FILE
        if self.read_json(path) != {"root": str(root), "name": root.name}:
            self.write_json(path, {"root": str(root), "name": root.name})

    def load_index(self, pid: str, root: Path) -> ProjectIndex | None:
        """Return the saved index for this exact folder, or None."""
        data = self.read_json(self.project_dir(pid) / INDEX_FILE)
        if data is None:
            return None
        try:
            index = ProjectIndex.from_dict(data)
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            self.problems.append(f"Ignored an unreadable project index: {error}")
            return None
        if index.root != str(root):
            self.problems.append("Ignored a project index that belongs to another folder.")
            return None
        return index

    def save_index(self, pid: str, index: ProjectIndex) -> None:
        """Save the index atomically."""
        self.write_json(self.project_dir(pid) / INDEX_FILE, index.to_dict())

    def index_path(self, pid: str) -> Path:
        """Return where the index is saved."""
        return self.project_dir(pid) / INDEX_FILE

    # Sessions ------------------------------------------------------------------------

    def session_path(self, pid: str, session_id: str) -> Path:
        """Return the file for one session, rejecting malformed IDs."""
        if not SESSION_ID.match(session_id):
            raise ValueError(f"invalid session ID {session_id!r}")
        return self.project_dir(pid) / SESSIONS_DIR / f"{session_id}.json"

    def save_session(self, session: Session) -> None:
        """Save a session and mark it as the project's active one."""
        self.write_json(self.session_path(session.project_id, session.id), session.to_dict())
        atomic_write_text(self.project_dir(session.project_id) / ACTIVE_FILE, session.id + "\n")

    def load_session(self, pid: str, session_id: str) -> Session | None:
        """Return a saved session, or None if missing or unreadable."""
        try:
            path = self.session_path(pid, session_id)
        except ValueError:
            return None
        data = self.read_json(path)
        if data is None:
            return None
        try:
            session = Session.from_dict(data)
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            self.problems.append(f"Ignored an unreadable session {session_id}: {error}")
            return None
        if session.project_id != pid or session.id != session_id:
            self.problems.append(f"Ignored session {session_id}: it belongs to another project.")
            return None
        return session

    def active_session(self, pid: str) -> Session | None:
        """Return the project's most recently active session, if it can be read."""
        try:
            session_id = (self.project_dir(pid) / ACTIVE_FILE).read_text(encoding="utf-8").strip()
        except OSError:
            return None
        return self.load_session(pid, session_id)

    def session_ids(self, pid: str) -> list[str]:
        """Return saved session IDs, newest first."""
        folder = self.project_dir(pid) / SESSIONS_DIR
        try:
            names = [path.stem for path in folder.iterdir() if path.suffix == ".json"]
        except OSError:
            return []
        return sorted((name for name in names if SESSION_ID.match(name)), reverse=True)

    # Clearing ------------------------------------------------------------------------

    # Each deletion is recorded in the audit journal first and not done if it cannot be
    # (AuditUnavailable is raised); its outcome is recorded afterwards.

    def clear_index(self, pid: str) -> bool:
        """Delete the saved index for one project; it is rebuilt on the next scan."""
        with audit.get_journal().critical(deletion("index", pid)) as action:
            try:
                self.index_path(pid).unlink()
            except FileNotFoundError:
                action.note(count=0)
                return False
            action.note(count=1)
        return True

    def clear_sessions(self, pid: str) -> int:
        """Delete every saved session for one project; return how many were deleted."""
        with audit.get_journal().critical(deletion("sessions", pid)) as action:
            count = 0
            for session_id in self.session_ids(pid):
                self.session_path(pid, session_id).unlink(missing_ok=True)
                count += 1
            (self.project_dir(pid) / ACTIVE_FILE).unlink(missing_ok=True)
            action.note(count=count)
        return count

    def clear_all(self) -> bool:
        """Delete all saved context for every project."""
        projects = self.root / "projects"
        if not projects.is_dir() or projects.is_symlink():
            return False
        with audit.get_journal().critical(deletion("all_projects", None)):
            shutil.rmtree(projects)
        return True

    def size_bytes(self) -> int:
        """Return the total size of stored context files."""
        total = 0
        for folder, _, files in os.walk(self.root):
            for name in files:
                try:
                    total += (Path(folder) / name).stat().st_size
                except OSError:
                    pass
        return total
