"""Structured conversation memory for one session in one project."""

import re
import secrets
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any

from coder_ai.context.privacy import redact_secrets

SESSION_VERSION = 1
MAX_TURNS = 200
MAX_TURN_CHARS = 20_000
MAX_NOTES = 30
MAX_NOTE_CHARS = 500
MAX_FILES = 30
MAX_TOOL_RESULTS = 30
SESSION_ID = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{6}$")

USER, ASSISTANT = "user", "assistant"
NOTE_KINDS = ("requirements", "decisions", "open_items")
TASK_FROM_USER = "set by you"
TASK_FROM_FIRST_MESSAGE = "from your first message"


def _now() -> str:
    """Return the current UTC time as an ISO 8601 string."""
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def new_session_id() -> str:
    """Return a new sortable, unguessable session ID."""
    return datetime.now(UTC).strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)


def _clean(text: str, limit: int) -> str:
    """Redact secrets and bound the length of stored text."""
    text = redact_secrets(text.strip())
    return text if len(text) <= limit else text[:limit] + " [truncated]"


@dataclass
class Turn:
    """One message in the conversation."""

    role: str
    content: str
    at: str
    files: list[str] = field(default_factory=list)


@dataclass
class Session:
    """A conversation: recent turns plus the task, notes, files and tool results."""

    id: str
    project_id: str
    created_at: str
    updated_at: str
    turns: list[Turn] = field(default_factory=list)
    task: str | None = None
    task_source: str | None = None
    requirements: list[str] = field(default_factory=list)
    decisions: list[str] = field(default_factory=list)
    open_items: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    tool_results: list[dict[str, str]] = field(default_factory=list)
    trimmed_turns: int = 0

    @classmethod
    def start(cls, project_id: str) -> "Session":
        """Return a new, empty session."""
        now = _now()
        return cls(new_session_id(), project_id, now, now)

    @property
    def empty(self) -> bool:
        """Return True if nothing has been recorded."""
        return not (self.turns or self.task or self.requirements or self.decisions
                    or self.open_items or self.tool_results)

    def _touch(self) -> None:
        """Update the modification time."""
        self.updated_at = _now()

    def add_turn(self, role: str, content: str, files: list[str] | None = None) -> None:
        """Record a message; the first user message becomes the task if none is set."""
        if role not in (USER, ASSISTANT):
            raise ValueError(f"unknown role {role!r}")
        cleaned = _clean(content, MAX_TURN_CHARS)
        self.turns.append(Turn(role, cleaned, _now(), list(files or [])))
        if len(self.turns) > MAX_TURNS:
            dropped = len(self.turns) - MAX_TURNS
            self.turns = self.turns[dropped:]
            self.trimmed_turns += dropped
        if role == USER and self.task is None:
            self.task = _clean(content, MAX_NOTE_CHARS)
            self.task_source = TASK_FROM_FIRST_MESSAGE
        self.note_files(files or [])
        self._touch()

    def set_task(self, text: str) -> None:
        """Set the active task explicitly."""
        self.task = _clean(text, MAX_NOTE_CHARS) or None
        self.task_source = TASK_FROM_USER if self.task else None
        self._touch()

    def add_note(self, kind: str, text: str) -> None:
        """Record a requirement, decision or open item."""
        if kind not in NOTE_KINDS:
            raise ValueError(f"unknown note kind {kind!r}")
        notes: list[str] = getattr(self, kind)
        cleaned = _clean(text, MAX_NOTE_CHARS)
        if cleaned and cleaned not in notes:
            notes.append(cleaned)
            del notes[:-MAX_NOTES]
            self._touch()

    def remove_note(self, kind: str, number: int) -> str | None:
        """Remove a note by its 1-based number, returning it."""
        notes: list[str] = getattr(self, kind)
        if 1 <= number <= len(notes):
            self._touch()
            return notes.pop(number - 1)
        return None

    def note_files(self, files: list[str]) -> None:
        """Move files to the front of the recently involved list."""
        for path in reversed(files):
            if path in self.files:
                self.files.remove(path)
            self.files.insert(0, path)
        del self.files[MAX_FILES:]

    def add_tool_result(self, tool: str, status: str, summary: str) -> None:
        """Record a short summary of a tool result."""
        self.tool_results.append({"tool": tool, "status": status,
                                  "summary": _clean(summary, MAX_NOTE_CHARS), "at": _now()})
        del self.tool_results[:-MAX_TOOL_RESULTS]
        self._touch()

    def clear(self) -> None:
        """Forget every turn, note, file and result in this session."""
        self.turns.clear()
        self.task = self.task_source = None
        for kind in NOTE_KINDS:
            getattr(self, kind).clear()
        self.files.clear()
        self.tool_results.clear()
        self.trimmed_turns = 0
        self._touch()

    def last_user_message(self) -> str:
        """Return the most recent user message, or an empty string."""
        return next((turn.content for turn in reversed(self.turns) if turn.role == USER), "")

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible dictionary."""
        return {"schema_version": SESSION_VERSION, **asdict(self)}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Session":
        """Rebuild a session, raising TypeError/ValueError/KeyError on malformed data."""
        if data.get("schema_version") != SESSION_VERSION or not SESSION_ID.match(str(data["id"])):
            raise ValueError("unsupported session data")
        turns = []
        for item in data.get("turns", []):
            if item.get("role") not in (USER, ASSISTANT) or not isinstance(item.get("content"), str):
                raise ValueError("malformed turn")
            turns.append(Turn(item["role"], item["content"], str(item.get("at", "")),
                              [str(path) for path in item.get("files", [])]))

        def strings(key: str) -> list[str]:
            """Return a list of strings from the data."""
            values = data.get(key, [])
            if not isinstance(values, list):
                raise ValueError(f"malformed {key}")
            return [str(value) for value in values]

        task = data.get("task")
        return cls(
            id=str(data["id"]), project_id=str(data["project_id"]),
            created_at=str(data["created_at"]), updated_at=str(data["updated_at"]),
            turns=turns, task=str(task) if task else None,
            task_source=str(data["task_source"]) if data.get("task_source") else None,
            requirements=strings("requirements"), decisions=strings("decisions"),
            open_items=strings("open_items"), files=strings("files"),
            tool_results=[{str(key): str(value) for key, value in item.items()}
                          for item in data.get("tool_results", []) if isinstance(item, dict)],
            trimmed_turns=int(data.get("trimmed_turns", 0)),
        )
