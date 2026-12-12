"""The audit journal service: record events and apply the failure policy (ADR-021).

Callers build an AuditEvent and either record() it or require() it:

- require() is for critical events written *before* a protected action (an approval
  decision, a credential or configuration change, a deletion, a download). If the event
  cannot be stored, AuditUnavailable is raised and the action must not run.
- record() is for everything else, including the outcome of a critical action. A failure is
  never silent: it is counted, shown in status(), sent to listeners (the CLI prints it, the
  TUI shows it) and written to the journal as a journal.recording_failed event as soon as the
  journal works again.

The block on protected actions is kept in the journal itself, so it holds for every process
and across restarts: a critical intent with no recorded outcome (because the outcome could
not be written, or the process was killed) blocks every later critical require(), checked in
the same transaction as the write. Only an appended outcome or a journal.reconciled event
(`coder audit resolve`) lifts it; a normal event never does, and nothing is ever removed. If
the journal cannot be read, critical actions fail closed.

The journal is local only: no event is ever sent anywhere.
"""

from __future__ import annotations

import asyncio
import contextvars
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from coder_ai.audit.events import (
    Actor,
    ActorKind,
    AuditEvent,
    ErrorSummary,
    Importance,
    Outcome,
    Resource,
    ResourceKind,
    _PROJECT_ID,
    safe_text,
)
from coder_ai.audit.sqlite_store import (
    ArchiveResult,
    ExportResult,
    JournalBlocked,
    JournalError,
    JournalInfo,
    PendingAction,
    SQLiteJournalStore,
    VerifyReport,
)

AUDIT_FOLDER = "audit"
_correlation: contextvars.ContextVar[str | None] = contextvars.ContextVar("audit_correlation",
                                                                          default=None)


class AuditUnavailable(Exception):
    """A critical event could not be recorded, so the protected action was not performed."""

    kind = "audit_unavailable"


@dataclass(frozen=True)
class AuditResult:
    """Whether an event was stored, and if not, why (a safe message)."""

    recorded: bool
    event_id: str
    seq: int | None = None
    hash: str | None = None
    problem: str | None = None
    kind: str | None = None

    @property
    def ok(self) -> bool:
        """Return True if the event was stored."""
        return self.recorded


@dataclass(frozen=True)
class AuditNotice:
    """A message for the user about audit recording; level is 'warning' or 'error'."""

    level: str
    message: str


@dataclass(frozen=True)
class RecordingStatus:
    """This process's recording state.

    available is None until something was recorded or attempted. failures counts every
    event this process could not store; blocked means this process has seen critical actions
    refused (or lost a critical event) and has not yet had one accepted again. The durable,
    cross-process state is AuditJournal.unresolved().
    """

    available: bool | None
    failures: int
    critical_failures: int
    blocked: bool
    last_problem: str | None


COMPONENT_ACTOR = Actor(ActorKind.COMPONENT, "audit_journal")


class AuditJournal:
    """Validate, store and account for audit events in one journal."""

    def __init__(self, store: SQLiteJournalStore, run_id: str | None = None) -> None:
        """Use store; run_id identifies this process run in every event."""
        self.store = store
        self.run_id = run_id or uuid.uuid4().hex
        self._project_id: str | None = None
        self._lock = threading.RLock()
        self._listeners: list[Callable[[AuditNotice], None]] = []
        self._available: bool | None = None
        self._failures = 0
        self._critical_failures = 0
        self._unreported = 0
        self._unreported_critical = 0
        self._lost_type: str | None = None
        self._last_kind: str | None = None
        self._last_problem: str | None = None
        self._blocked = False
        self._in_flight: set[str] = set()

    def __repr__(self) -> str:
        """Describe the journal without its location."""
        return f"AuditJournal(run_id={self.run_id!r})"

    # Context ------------------------------------------------------------------------

    @property
    def project_id(self) -> str | None:
        """Return the project events are associated with by default, if any."""
        return self._project_id

    @project_id.setter
    def project_id(self, value: str | None) -> None:
        """Associate later events with a project ID (the context store's project_id())."""
        if value is not None and not _PROJECT_ID.fullmatch(str(value)):
            raise ValueError("project_id is malformed.")
        self._project_id = value

    def add_listener(self, listener: Callable[[AuditNotice], None]) -> None:
        """Call listener with each notice about a recording failure or recovery."""
        with self._lock:
            self._listeners.append(listener)

    def remove_listener(self, listener: Callable[[AuditNotice], None]) -> None:
        """Stop calling listener; unknown listeners are ignored."""
        with self._lock:
            if listener in self._listeners:
                self._listeners.remove(listener)

    def _notify(self, level: str, message: str) -> None:
        """Send a notice to every listener; a failing listener never affects recording."""
        notice = AuditNotice(level, message)
        for listener in list(self._listeners):
            try:
                listener(notice)
            except Exception:  # A display problem must not hide or break audit recording.
                pass

    def status(self) -> RecordingStatus:
        """Return this process's recording state."""
        with self._lock:
            return RecordingStatus(self._available, self._failures, self._critical_failures,
                                   self._blocked, self._last_problem)

    # Recording ----------------------------------------------------------------------

    def _payload(self, event: AuditEvent) -> dict[str, Any]:
        """Return the event's stored form with the default project and correlation."""
        payload = event.payload(self.run_id)
        if "project_id" not in payload and self._project_id is not None:
            payload["project_id"] = self._project_id
        if "correlation_id" not in payload and _correlation.get() is not None:
            payload["correlation_id"] = _correlation.get()
        return payload

    def _append(self, event: AuditEvent, guard: bool = False) -> AuditResult:
        """Store the event, first writing a summary of earlier failures if there are any.

        With guard, the event starts a protected action: the store refuses it (JournalBlocked)
        while another protected action is unresolved, and accepting it lifts this process's
        block. Other writes never lift the block.
        """
        with self._lock:
            if self._unreported:
                summary = AuditEvent(
                    "journal.recording_failed", Outcome.FAILED, COMPONENT_ACTOR,
                    resource=Resource(ResourceKind.JOURNAL, "journal"),
                    metadata={"failed_events": self._unreported,
                              "critical_events": self._unreported_critical,
                              "error_kind": self._last_kind or "unknown",
                              "lost_type": self._lost_type or "unknown"})
                self.store.append(self._payload(summary))
                self._unreported = self._unreported_critical = 0
                self._lost_type = None
            if guard:
                stored = self.store.append(self._payload(event), frozenset(self._in_flight))
                self._blocked = False
            else:
                stored = self.store.append(self._payload(event))
            recovered = self._available is False
            self._available = True
        if recovered:
            self._notify("warning", "The audit journal is recording again; the events that were "
                                    "missed are counted in it.")
        return AuditResult(True, event.event_id, stored.seq, stored.hash)

    def _failed(self, event: AuditEvent, error: BaseException, notify: bool,
                after_action: bool) -> AuditResult:
        """Account for an event that could not be stored and tell the user if needed."""
        kind = getattr(error, "kind", None) if isinstance(error, JournalError) else None
        kind = kind or "internal_error"
        problem = safe_text(str(error)) if isinstance(error, JournalError) else \
            f"Internal error ({type(error).__name__})."
        critical = event.importance is Importance.CRITICAL
        with self._lock:
            first = self._available is not False
            self._available = False
            self._failures += 1
            self._unreported += 1
            self._last_kind, self._last_problem = kind, problem
            self._lost_type = event.type
            if critical:
                self._critical_failures += 1
                self._unreported_critical += 1
                self._blocked = True
        if critical and notify:
            happened = ("The action was carried out, but its outcome" if after_action
                        else "A critical audit event")
            self._notify("error", f"{happened} ({event.type}) could not be recorded in the audit "
                                  f"journal: {problem} Nothing was undone. Protected actions are "
                                  "blocked in every CODER AI process until this is resolved; "
                                  "see `coder audit status`, then `coder audit resolve`.")
        elif notify and first:
            self._notify("warning", f"The audit journal is unavailable: {problem} Work "
                                    "continues, but events are not being recorded; see `coder "
                                    "audit status`.")
        return AuditResult(False, event.event_id, problem=problem, kind=kind)

    def record(self, event: AuditEvent, after_action: bool = False) -> AuditResult:
        """Store a normal, diagnostic or outcome event; a failure is reported, not raised.

        after_action marks the outcome of an action that already happened, so a failure
        message never suggests it was undone.
        """
        try:
            return self._append(event)
        except Exception as error:  # Any failure is accounted for and reported, never lost.
            return self._failed(event, error, notify=True, after_action=after_action)

    def require(self, event: AuditEvent) -> AuditResult:
        """Durably store an event before a protected action, or raise AuditUnavailable.

        A critical event is refused while any protected action (in any process) has no
        recorded outcome; the check and the write are one transaction. If the journal cannot
        be read or written, the action is refused too (fail closed).
        """
        guard = event.importance is Importance.CRITICAL
        try:
            return self._append(event, guard=guard)
        except JournalBlocked as blocked:  # The journal works; earlier actions are unresolved.
            with self._lock:
                self._blocked = True
                self._last_problem = str(blocked)
            raise AuditUnavailable(f"This action was not performed. {blocked}") from None
        except Exception as error:  # The action must not run without its audit record.
            result = self._failed(event, error, notify=False, after_action=False)
            raise AuditUnavailable(f"The audit journal could not record this action, so it was "
                                   f"not performed: {result.problem}") from None

    def critical(self, intent: AuditEvent) -> CriticalAction:
        """Return a context manager that requires intent, then records the outcome."""
        return CriticalAction(self, intent)

    def _start_action(self, event_id: str) -> None:
        """Mark a protected action of this process as running (not unresolved)."""
        with self._lock:
            self._in_flight.add(event_id)

    def _end_action(self, event_id: str) -> None:
        """Mark a protected action of this process as finished."""
        with self._lock:
            self._in_flight.discard(event_id)

    def unresolved(self) -> tuple[PendingAction, ...]:
        """Return the protected actions, from any process, with no recorded outcome.

        This process's own running actions are left out. Raises JournalError if the journal
        cannot be read.
        """
        with self._lock:
            running = frozenset(self._in_flight)
        return self.store.unresolved(running)

    def reconcile(self, event_ids: frozenset[str] | set[str]) -> int:
        """Record that the outcome of each unresolved action in event_ids is unknown.

        Each gets a journal.reconciled event naming it as its cause; nothing is removed or
        changed. IDs that are no longer unresolved are skipped. Returns how many were
        reconciled; raises AuditUnavailable if one cannot be recorded.
        """
        count = 0
        for pending in self.unresolved():
            if pending.event_id not in event_ids:
                continue
            event = AuditEvent("journal.reconciled", Outcome.SUCCEEDED, USER,
                               resource=Resource(ResourceKind.JOURNAL, "journal"),
                               causation_id=pending.event_id,
                               metadata={"reconciled_type": pending.type,
                                         "reconciled_seq": pending.seq, "result": "unknown"})
            try:
                self._append(event)
            except Exception as error:  # The resolution must be durable or not happen.
                result = self._failed(event, error, notify=False, after_action=False)
                raise AuditUnavailable(f"The resolution could not be recorded: "
                                       f"{result.problem}") from None
            count += 1
        return count

    # Journal management -------------------------------------------------------------

    def info(self) -> JournalInfo:
        """Return the stored journal's identity, size, head and archive link."""
        return self.store.info()

    def verify(self) -> VerifyReport:
        """Verify the journal and record the result (when the journal can be read)."""
        report = self.store.verify()
        if report.state != "unreadable":
            self.record(AuditEvent(
                "journal.verified", Outcome.SUCCEEDED if report.ok else Outcome.FAILED,
                COMPONENT_ACTOR, resource=Resource(ResourceKind.JOURNAL, "journal"),
                metadata={"events": report.events, "problems": report.problem_count,
                          "warnings": len(report.warnings)}))
        return report

    def export(self, destination: Path) -> ExportResult:
        """Export the journal to a new file and record that it was exported."""
        result = self.store.export(destination)
        self.record(AuditEvent("journal.exported", Outcome.SUCCEEDED, Actor(ActorKind.USER, "user"),
                               resource=Resource(ResourceKind.JOURNAL, "journal"),
                               metadata={"events": result.events,
                                         "head_seq": result.head_seq or 0}))
        return result

    def archive(self) -> tuple[VerifyReport, ArchiveResult]:
        """Verify, archive the journal and start a linked one; record it in the new journal.

        Verification and the move happen under the store's exclusive cross-process lock.
        """
        report, result = self.store.archive()
        self.record(AuditEvent(
            "journal.archived", Outcome.SUCCEEDED, Actor(ActorKind.USER, "user"),
            resource=Resource(ResourceKind.JOURNAL, "journal"),
            metadata={"previous_journal_id": result.previous_journal_id,
                      "previous_head_seq": result.previous_head_seq,
                      "previous_verified": result.previous_verified}), after_action=True)
        return report, result


class CriticalAction:
    """Require an intent event, run the action, then record its outcome.

    Use as ``with journal.critical(intent) as action:``. Leaving the block normally records
    'succeeded' (or what set_outcome() chose); an exception records 'failed', or 'cancelled'
    for an interruption where the type allows it. The exception is never swallowed.
    """

    def __init__(self, journal: AuditJournal, intent: AuditEvent) -> None:
        """Remember the journal and the intent event."""
        self.journal = journal
        self.intent = intent
        self.metadata: dict[str, Any] = {}
        self.outcome: Outcome | None = None
        self.error: ErrorSummary | None = None
        self._started = 0.0

    def note(self, **metadata: Any) -> None:
        """Add allowlisted metadata (such as a count) to the outcome event."""
        self.metadata.update(metadata)

    def set_outcome(self, outcome: Outcome, error: ErrorSummary | None = None) -> None:
        """Choose the outcome (and error summary) recorded if the block ends normally."""
        self.outcome = outcome
        self.error = error

    def __enter__(self) -> CriticalAction:
        """Record the intent durably; raise AuditUnavailable if that is not possible."""
        self.journal.require(self.intent)
        self.journal._start_action(self.intent.event_id)
        self._started = time.monotonic()
        return self

    def __exit__(self, kind: Any, error: BaseException | None, traceback: Any) -> bool:
        """Record the outcome; never suppresses the action's exception."""
        allowed = self.intent.spec.outcomes
        summary = None
        if error is None:
            outcome = self.outcome or Outcome.SUCCEEDED
            summary = self.error
        elif isinstance(error, (KeyboardInterrupt, asyncio.CancelledError)) and \
                Outcome.CANCELLED in allowed:
            outcome = Outcome.CANCELLED
        else:
            outcome = Outcome.FAILED
            summary = ErrorSummary.of(error)
        try:
            event = replace(self.intent, outcome=outcome, error=summary,
                            duration_ms=int((time.monotonic() - self._started) * 1000),
                            metadata={**self.intent.metadata, **self.metadata},
                            causation_id=self.intent.event_id, event_id=str(uuid.uuid4()))
        except ValueError as problem:  # A programming error must not hide the action's result.
            event = replace(self.intent, outcome=Outcome.FAILED if outcome not in allowed
                            else outcome, error=ErrorSummary("invalid_outcome", str(problem)),
                            causation_id=self.intent.event_id, event_id=str(uuid.uuid4()))
        try:
            self.journal.record(event, after_action=True)
        finally:  # A lost outcome leaves the intent unresolved for every process.
            self.journal._end_action(self.intent.event_id)
        return False


@contextmanager
def correlation(correlation_id: str) -> Iterator[str]:
    """Associate events recorded in this context (thread or task) with correlation_id."""
    token = _correlation.set(correlation_id)
    try:
        yield correlation_id
    finally:
        _correlation.reset(token)


def current_correlation_id() -> str | None:
    """Return the correlation id for events in this context, if any."""
    return _correlation.get()


def new_correlation_id() -> str:
    """Return a new random correlation ID."""
    return uuid.uuid4().hex


def default_directory() -> Path:
    """Return the per-user audit folder: <user data folder>/coder-ai/audit."""
    import platformdirs

    from coder_ai.config.settings import APP_NAME

    return Path(platformdirs.user_data_dir(APP_NAME, appauthor=False)) / AUDIT_FOLDER


_process_journal: AuditJournal | None = None
_process_lock = threading.Lock()


def get_journal() -> AuditJournal:
    """Return this process's journal, created on first use at default_directory()."""
    global _process_journal
    with _process_lock:
        if _process_journal is None:
            _process_journal = AuditJournal(SQLiteJournalStore(default_directory()))
        return _process_journal


def set_journal(journal: AuditJournal | None) -> AuditJournal | None:
    """Replace this process's journal (tests and embedding only); return the previous one.

    This is not a way to switch auditing off: None means the default journal is opened
    again on next use.
    """
    global _process_journal
    with _process_lock:
        previous, _process_journal = _process_journal, journal
        return previous


def actor(component: str) -> Actor:
    """Return the actor for a CODER AI component, such as 'config_editor'."""
    return Actor(ActorKind.COMPONENT, component)


USER = Actor(ActorKind.USER, "user")
MODEL = Actor(ActorKind.MODEL, "model")
