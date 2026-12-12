"""Tie the project index, conversation session and prompt builder together."""

import threading
import time
from pathlib import Path
from typing import Any

from coder_ai.context.builder import (
    CHAT_SYSTEM_PROMPT,
    build_context,
    format_memory,
    format_overview,
    format_tool_results,
)
from coder_ai.context.files import excerpt
from coder_ai.context.index import ProjectIndex, ScanChanges
from coder_ai.context.limits import (
    CHARS_PER_TOKEN,
    ContextSettings,
    ContextWindow,
    model_max_context,
    resolve_window,
    runtime_context,
)
from coder_ai.context.memory import ASSISTANT, USER, Session
from coder_ai.context.project import detect_profile
from coder_ai.context.retrieval import KeywordRetriever, Retriever, named_paths, query_terms, stem
from coder_ai.context.scanner import ScanLimits, scan_project
from coder_ai.context.schema import BuiltContext
from coder_ai.context.store import ContextStore, project_id
from coder_ai.providers.registry import as_provider
from coder_ai.tools.workspace import Workspace, WorkspaceError

FRESH_SECONDS = 300
MAX_EXCERPT_FILES = 6
MAX_EXCERPT_TOKENS = 900


class ContextManager:
    """Project context and conversation memory for one folder."""

    def __init__(self, workspace: Workspace | None, store: ContextStore | None = None,
                 settings: ContextSettings | None = None, *, unavailable_reason: str | None = None,
                 limits: ScanLimits | None = None, retriever: Retriever | None = None,
                 use_git: bool = True) -> None:
        """Bind to a workspace; with None, only unsaved conversation memory is available."""
        self.workspace = workspace
        self.store = store or ContextStore()
        self.settings = settings or ContextSettings()
        self.unavailable_reason = unavailable_reason
        self.limits = limits or ScanLimits()
        self.retriever = retriever or KeywordRetriever()
        self.use_git = use_git
        self.project_id = project_id(workspace.root) if workspace is not None else None
        self.index: ProjectIndex | None = None
        self.last_changes: ScanChanges | None = None
        self.last_built: BuiltContext | None = None
        self.last_window: ContextWindow | None = None
        self.save_error: str | None = None
        self.resumed = False
        self.session = Session.start(self.project_id or "no-project")
        self._dirty = False
        self._lock = threading.RLock()
        self._model_max: dict[tuple[str, str], int | None] = {}

    @classmethod
    def for_folder(cls, folder: Path, store: ContextStore | None = None,
                   settings: ContextSettings | None = None) -> "ContextManager":
        """Return a manager for a project folder, or a project-less one if it is refused."""
        try:
            return cls(Workspace(folder), store, settings)
        except WorkspaceError as error:
            return cls(None, store, settings, unavailable_reason=str(error))

    @property
    def available(self) -> bool:
        """Return True if a project folder is in use."""
        return self.workspace is not None

    @property
    def persisted(self) -> bool:
        """Return True if the session is being saved to disk."""
        return self.available and self.save_error is None

    def _save(self, action) -> None:
        """Run a store write, remembering any failure instead of raising."""
        if not self.available:
            return
        try:
            action()
            self.save_error = None
        except OSError as error:
            self.save_error = str(error)

    # Project index -----------------------------------------------------------------

    def load(self) -> None:
        """Load the saved index and resume the project's active session, if any."""
        if not self.available:
            return
        with self._lock:
            self._save(lambda: self.store.register_project(self.project_id, self.workspace.root))
            self.index = self.store.load_index(self.project_id, self.workspace.root)
            saved = self.store.active_session(self.project_id)
            if saved is not None:
                self.session = saved
                self.resumed = not saved.empty

    def refresh(self, full: bool = False) -> ScanChanges | None:
        """Rescan the project, reusing unchanged files unless full is True."""
        if not self.available:
            return None
        with self._lock:
            previous = None if full else self.index
            index, changes = scan_project(self.workspace, previous, self.limits)
            index.profile = detect_profile(self.workspace, index, self.use_git)
            self.index = index
            self.last_changes = changes
            self._dirty = False
            self._save(lambda: self.store.save_index(self.project_id, index))
            return changes

    def ensure_fresh(self, max_age: float = FRESH_SECONDS) -> ScanChanges | None:
        """Refresh if never scanned, older than max_age, or a file was seen to change."""
        if not self.available:
            return None
        with self._lock:
            if self.index is None or self._dirty or time.time() - self.index.scanned_at > max_age:
                return self.refresh()
        return None

    def freshness(self) -> str:
        """Return how current the index is, in words."""
        if not self.available:
            return "unavailable"
        if self.index is None:
            return "not scanned yet"
        age = time.time() - self.index.scanned_at
        if self._dirty:
            return "files changed since the last scan"
        if age <= FRESH_SECONDS:
            return "fresh"
        minutes = int(age // 60)
        return f"scanned {minutes} min ago" if minutes < 120 else f"scanned {int(minutes // 60)} h ago"

    # Session -------------------------------------------------------------------------

    def _save_session(self) -> None:
        """Save the current session."""
        self._save(lambda: self.store.save_session(self.session))

    def new_session(self) -> None:
        """Start a new conversation; the previous one stays saved."""
        self.session = Session.start(self.project_id or "no-project")
        self.resumed = False
        self._save_session()

    def clear_session(self) -> None:
        """Forget the current conversation's messages and notes (an audited deletion).

        Raises AuditUnavailable, changing nothing, if the deletion cannot be recorded first.
        """
        from coder_ai import audit
        from coder_ai.audit import ResourceKind
        from coder_ai.context.store import deletion

        with audit.get_journal().critical(deletion("session", self.project_id,
                                                   ResourceKind.SESSION)):
            self.session.clear()
            self.resumed = False
            self._save_session()

    def set_task(self, text: str) -> None:
        """Set the active task."""
        self.session.set_task(text)
        self._save_session()

    def add_note(self, kind: str, text: str) -> None:
        """Record a requirement, decision or open item."""
        self.session.add_note(kind, text)
        self._save_session()

    def remove_note(self, kind: str, number: int) -> str | None:
        """Remove a note by number."""
        removed = self.session.remove_note(kind, number)
        if removed is not None:
            self._save_session()
        return removed

    def mentioned_files(self, text: str) -> list[str]:
        """Return indexed project files named in text."""
        return named_paths(text, self.index) if self.index is not None else []

    def record_exchange(self, request: str, answer: str) -> None:
        """Save one user message and the assistant's answer."""
        built_files = self.last_built.files if self.last_built is not None else []
        user_files = list(dict.fromkeys(self.mentioned_files(request) + built_files))
        self.session.add_turn(USER, request, user_files)
        self.session.add_turn(ASSISTANT, answer, self.mentioned_files(answer))
        self._save_session()

    def record_tool_result(self, tool: str, status: str, summary: str, path: str | None = None) -> None:
        """Save a short tool result summary."""
        self.session.add_tool_result(tool, status, summary)
        if path and self.index is not None and path in self.index.entries:
            self.session.note_files([path])
        self._save_session()

    # Prompt building -------------------------------------------------------------------

    def window(self, provider: Any, model: str) -> ContextWindow:
        """Return the usable context window for a model, asking the provider read-only.

        The model's maximum is cached per (provider id, model id), so a model of the same name
        from another provider is asked separately.
        """
        provider = as_provider(provider)
        key = (provider.info.id, model)
        if key not in self._model_max:
            self._model_max[key] = model_max_context(provider, model)
        window = resolve_window(runtime_context(provider, model), self._model_max[key],
                                self.settings, provider.info.name)
        self.last_window = window
        return window

    def prepare_for_task(self, task: Any, provider: Any, model: str,
                         request: str, *, reserved_tokens: int = 0) -> BuiltContext:
        """Build context for one plan task, prioritizing the task's file paths (Phase 5.2)."""
        import json

        from coder_ai.context.limits import tool_turn_reserved_tokens
        from coder_ai.providers.registry import as_provider
        from coder_ai.tools.session import SYSTEM_PROMPT as TOOL_SYSTEM_PROMPT

        self.ensure_fresh()
        window = self.window(provider, model)
        paths = {ref.path for ref in getattr(task, "files", ())}
        with self._lock:
            index = self.index
            excerpts = []
            if index is not None:
                wanted = min(MAX_EXCERPT_FILES, max(2, window.tokens // 1300))
                matches = self.retriever.rank(request, index, self.session.files,
                                              self.session.last_user_message(), limit=wanted * 2)
                terms = [stem(term) for term in query_terms(request)]
                for match in matches:
                    if paths and match.path not in paths:
                        continue
                    found = excerpt(self.workspace, index.entries[match.path], terms,
                                    MAX_EXCERPT_TOKENS * CHARS_PER_TOKEN)
                    if found is None:
                        self._dirty = True
                        continue
                    excerpts.append(found)
                    if len(excerpts) >= wanted:
                        break
                for path in paths:
                    if len(excerpts) >= wanted:
                        break
                    if path not in index.entries:
                        continue
                    if any(item.path == path for item in excerpts):
                        continue
                    found = excerpt(self.workspace, index.entries[path], terms,
                                    MAX_EXCERPT_TOKENS * CHARS_PER_TOKEN)
                    if found is not None:
                        excerpts.append(found)
            reserved = reserved_tokens
            if reserved_tokens == 0:
                from coder_ai.tools.builtin import builtin_registry
                registry = builtin_registry(self.workspace)
                definitions = json.dumps(as_provider(provider).tool_definitions(registry.specs()))
                reserved = tool_turn_reserved_tokens(
                    window.tokens, TOOL_SYSTEM_PROMPT + definitions,
                    self.settings.response_tokens, 0.25)
            built = build_context(
                request, window, base_system="",
                memory_text=format_memory(self.session), turns=self.session.turns,
                overview=format_overview(index.profile if index else None, index),
                excerpts=excerpts, tool_results=format_tool_results(self.session),
                response_tokens=self.settings.response_tokens, reserved_tokens=reserved)
        self.last_built = built
        return built

    def prepare(self, request: str, provider: Any, model: str, *,
                base_system: str = CHAT_SYSTEM_PROMPT, reserved_tokens: int = 0,
                reserved_fraction: float = 0.0) -> BuiltContext:
        """Return the messages for a request; raises ContextOverflow if the request cannot fit.

        reserved_tokens and reserved_fraction (of the window) keep room for things the
        caller adds, such as tool definitions and tool results.
        """
        self.ensure_fresh()
        window = self.window(provider, model)
        reserved_tokens += int(window.tokens * reserved_fraction)
        with self._lock:
            index = self.index
            excerpts = []
            if index is not None:
                # About one quoted file per 1,300 tokens of window: 3 files at 4K, 6 at 8K+.
                wanted = min(MAX_EXCERPT_FILES, max(2, window.tokens // 1300))
                matches = self.retriever.rank(request, index, self.session.files,
                                              self.session.last_user_message(), limit=wanted)
                terms = [stem(term) for term in query_terms(request)]
                for match in matches:
                    found = excerpt(self.workspace, index.entries[match.path], terms,
                                    MAX_EXCERPT_TOKENS * CHARS_PER_TOKEN)
                    if found is None:
                        self._dirty = True
                        continue
                    if found.changed_since_scan:
                        self._dirty = True
                    excerpts.append(found)
            built = build_context(
                request, window, base_system=base_system,
                memory_text=format_memory(self.session), turns=self.session.turns,
                overview=format_overview(index.profile if index else None, index),
                excerpts=excerpts, tool_results=format_tool_results(self.session),
                response_tokens=self.settings.response_tokens, reserved_tokens=reserved_tokens)
        self.last_built = built
        return built

    # Reporting -----------------------------------------------------------------------

    def project_label(self) -> str:
        """Return the project name and its first detected type."""
        if not self.available:
            return "none"
        profile = self.index.profile if self.index is not None else None
        if profile is None or not profile.types:
            return self.workspace.root.name
        return f"{self.workspace.root.name} ({profile.types[0].value})"

    def status_text(self) -> str:
        """Return a one-line status for the terminal UI."""
        if not self.available:
            context = "Project: none (context off)"
        elif self.index is None:
            context = f"Project: {self.workspace.root.name} · context: {self.freshness()}"
        else:
            scope = "complete" if self.index.complete else "partial"
            context = f"Project: {self.project_label()} · context: {scope}, {self.freshness()}"
        count = len(self.session.turns)
        saved = "saved" if self.persisted else "not saved"
        session = f"session: {count} message{'s' if count != 1 else ''} ({saved})"
        parts = [context, session]
        if self.last_built is not None:
            built = self.last_built
            parts.append(f"last request ~{built.estimated_tokens:,}/{built.window_tokens:,} tokens"
                         f"{' (assumed window)' if built.window_source == 'assumed' else ''}")
        return " · ".join(parts)

    def project_info(self) -> dict[str, Any]:
        """Return project context details as a JSON-compatible dictionary."""
        info: dict[str, Any] = {"available": self.available,
                                "unavailable_reason": self.unavailable_reason}
        if not self.available:
            return info
        info.update({
            "root": str(self.workspace.root),
            "project_id": self.project_id,
            "freshness": self.freshness(),
            "stored_at": str(self.store.project_dir(self.project_id)),
            "store_problems": list(self.store.problems),
        })
        if self.index is not None:
            info.update({
                "scanned_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.index.scanned_at)),
                "complete": self.index.complete,
                "limits_hit": self.index.limits_hit,
                "files_indexed": len(self.index.entries),
                "skipped": self.index.skipped,
                "profile": self.index.profile.to_dict() if self.index.profile else None,
            })
        if self.last_changes is not None:
            info["last_changes"] = self.last_changes.to_dict()
        return info

    def session_info(self) -> dict[str, Any]:
        """Return the current session as a JSON-compatible summary."""
        session = self.session
        info = {
            "id": session.id,
            "created_at": session.created_at,
            "updated_at": session.updated_at,
            "messages": len(session.turns),
            "older_messages_trimmed": session.trimmed_turns,
            "resumed": self.resumed,
            "task": session.task,
            "task_source": session.task_source,
            "requirements": session.requirements,
            "decisions": session.decisions,
            "open_items": session.open_items,
            "files": session.files,
            "tool_results": len(session.tool_results),
            "saved": self.persisted,
            "save_error": self.save_error,
        }
        if self.available:
            info["path"] = str(self.store.session_path(self.project_id, session.id))
            info["saved_sessions"] = len(self.store.session_ids(self.project_id))
        return info
