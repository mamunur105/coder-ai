"""The audit journal's SQLite storage: append-only rows linked by a SHA-256 hash chain.

What this gives (ADR-021), stated precisely:
- Append-only application storage: CODER AI only ever inserts. Triggers also abort UPDATE and
  DELETE, which catches mistakes in CODER AI's own code; they are not protection, since
  anyone who can write the file can drop them.
- Tamper detection: each event stores the hash of the previous one, so verify() finds an
  edited, missing (in the middle), reordered or duplicated event, and SQLite's own integrity
  check finds a damaged file.
- No tamper resistance: someone with your user rights (or an administrator) can delete the
  newest events, delete the whole file, or rewrite every event and hash consistently. A
  local hash chain cannot detect that; only a head hash written down elsewhere can (status
  and export print it).

Every append is one short transaction started with BEGIN IMMEDIATE, so writers in other
threads and other processes take turns through SQLite's own file locking. WAL mode and
synchronous=FULL make a committed event survive a crash or power loss; an interrupted
transaction is rolled back by SQLite. A connection is opened per operation, so an archive
done by another process is noticed at the next write.

Unresolved protected actions are read from the journal itself, so every process sees them: a
critical intent (outcome 'requested') with no later event naming it as causation_id is
unresolved. append(..., guard=...) refuses a new protected action while one exists, checking
and appending in the same BEGIN IMMEDIATE transaction, so two processes cannot both pass the
check. Nothing is ever removed to lift the block: a later outcome or a journal.reconciled
event is appended instead.

Archiving renames the journal file, and SQLite's own locks belong to the file being renamed,
so they cannot coordinate the rename itself. One OS advisory lock on a fixed file,
audit/journal.lock, does: every connection to the journal (read or write) is opened and
closed while holding it shared, and archiving (or finishing an interrupted archive) holds
it exclusive. So no process has the journal open while it is moved, and no writer can reach
the old file afterwards. The lock is always taken before any SQLite connection is opened
(never while a transaction is open), waits at most BUSY_TIMEOUT_SECONDS, and fails closed
with kind 'locked'. The operating system releases it when a process ends, even if killed,
so a dead process never leaves a permanent lock.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import sqlite3
import stat
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from coder_ai.audit.events import event_from_record

try:  # POSIX advisory locks (macOS, Linux).
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]
try:  # Windows byte-range locks.
    import msvcrt
except ImportError:
    msvcrt = None  # type: ignore[assignment]

FORMAT = "coder-ai-audit-journal"
EXPORT_FORMAT = "coder-ai-audit-export"
EXPORT_VERSION = 1
STORE_SCHEMA = 2
JOURNAL_FILE = "journal.sqlite3"
ARCHIVE_DIR = "archive"
PENDING_FILE = "archive-pending.json"
LOCK_FILE = "journal.lock"
SIDE_SUFFIXES = ("-wal", "-shm", "-journal")
BUSY_TIMEOUT_SECONDS = 5.0
MAX_REPORTED_PROBLEMS = 50
POSIX = os.name == "posix"

VERIFIED = "verified"
FAILED = "failed"
UNREADABLE = "unreadable"
CAUSATION_FROM = "causation_indexed_from_seq"


class JournalError(Exception):
    """The journal could not be used. Messages never contain paths, events or secrets."""

    kind = "journal_error"

    def __init__(self, message: str, kind: str | None = None) -> None:
        """Store a safe message and an optional more specific kind."""
        super().__init__(message)
        if kind is not None:
            self.kind = kind


class JournalUnavailable(JournalError):
    """The journal cannot be opened or written (permissions, disk full, locked, missing)."""

    kind = "unavailable"


class UnsafeJournalPath(JournalUnavailable):
    """The journal folder or a journal file is a link, the wrong type or someone else's."""

    kind = "unsafe_path"


class JournalCorrupt(JournalError):
    """The journal's file or hash chain is damaged; nothing is written to it."""

    kind = "corrupt"


class JournalBlocked(JournalError):
    """A protected action was refused: earlier protected actions have no recorded outcome."""

    kind = "unresolved_actions"

    def __init__(self, message: str, pending: tuple[PendingAction, ...] = ()) -> None:
        """Store a safe message and the unresolved actions (identifiers only)."""
        super().__init__(message)
        self.pending = pending


class DuplicateEvent(JournalError):
    """An event with this event_id is already stored."""

    kind = "duplicate_event"


class ExportError(JournalError):
    """An export was refused or could not be written."""

    kind = "export_failed"


def canonical(record: Mapping[str, Any]) -> str:
    """Return the one JSON text that is hashed: sorted keys, no spaces, UTF-8 characters."""
    return json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False)


def digest(text: str) -> str:
    """Return the SHA-256 hex digest of text encoded as UTF-8."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def genesis_hash(journal_id: str) -> str:
    """Return the previous-hash value of a journal's first event."""
    return digest(f"{FORMAT}:genesis:{journal_id}")


def utc_now() -> str:
    """Return the current UTC time with millisecond precision, e.g. 2026-12-11T09:30:00.123Z."""
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


@dataclass(frozen=True)
class StoredEvent:
    """One stored event: its sequence number, hash and parsed record (None if unreadable)."""

    seq: int
    hash: str
    record: dict[str, Any] | None


@dataclass(frozen=True)
class PendingAction:
    """A protected action whose intent is stored but whose outcome is not.

    Only identifiers are kept: the intent's number, event ID, type, time and process run.
    """

    seq: int
    event_id: str
    type: str
    recorded_at: str | None
    run_id: str | None


@dataclass(frozen=True)
class Problem:
    """One integrity problem found by verification."""

    kind: str
    detail: str
    seq: int | None = None


@dataclass(frozen=True)
class VerifyReport:
    """The result of checking a journal or an export.

    state is 'verified' (no problems), 'failed' (an integrity problem was found) or
    'unreadable' (the journal could not be opened or read at all).
    """

    state: str
    journal_id: str | None = None
    events: int = 0
    head_seq: int | None = None
    head_hash: str | None = None
    problems: tuple[Problem, ...] = ()
    problem_count: int = 0
    warnings: tuple[str, ...] = ()
    reason: str | None = None

    @property
    def ok(self) -> bool:
        """Return True only if every check passed."""
        return self.state == VERIFIED


@dataclass(frozen=True)
class JournalInfo:
    """What `coder audit status` shows; reading it checks no hashes."""

    journal_id: str
    created_at: str | None
    store_schema: int
    events: int
    head_seq: int | None
    head_hash: str | None
    previous: dict[str, Any] = field(default_factory=dict)
    archive_pending: bool = False


@dataclass(frozen=True)
class ExportResult:
    """What an export wrote."""

    events: int
    head_seq: int | None
    head_hash: str | None
    report: VerifyReport


@dataclass(frozen=True)
class ArchiveResult:
    """Where the previous journal was preserved and how it is linked to the new one."""

    archive_name: str
    previous_journal_id: str
    previous_head_seq: int
    previous_head_hash: str
    previous_verified: str
    new_journal_id: str


_V1_STATEMENTS = (
    "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    """CREATE TABLE IF NOT EXISTS events (
        seq INTEGER PRIMARY KEY,
        event_id TEXT NOT NULL UNIQUE,
        recorded_at TEXT NOT NULL,
        type TEXT NOT NULL,
        category TEXT NOT NULL,
        importance TEXT NOT NULL,
        outcome TEXT NOT NULL,
        project_id TEXT,
        correlation_id TEXT,
        body TEXT NOT NULL,
        prev_hash TEXT NOT NULL,
        hash TEXT NOT NULL UNIQUE)""",
    "CREATE INDEX IF NOT EXISTS events_by_type ON events (type, seq)",
    "CREATE INDEX IF NOT EXISTS events_by_category ON events (category, seq)",
    "CREATE INDEX IF NOT EXISTS events_by_outcome ON events (outcome, seq)",
    "CREATE INDEX IF NOT EXISTS events_by_project ON events (project_id, seq)",
    "CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events "
    "BEGIN SELECT RAISE(ABORT, 'audit events are append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events "
    "BEGIN SELECT RAISE(ABORT, 'audit events are append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS meta_no_update BEFORE UPDATE ON meta "
    "BEGIN SELECT RAISE(ABORT, 'audit journal metadata is write-once'); END",
    "CREATE TRIGGER IF NOT EXISTS meta_no_delete BEFORE DELETE ON meta "
    "BEGIN SELECT RAISE(ABORT, 'audit journal metadata is write-once'); END",
)


def _create_v1(conn: sqlite3.Connection) -> None:
    """Create the version 1 tables, indexes and append-only triggers (inside a transaction)."""
    for statement in _V1_STATEMENTS:
        conn.execute(statement)


def _create_v2(conn: sqlite3.Connection) -> None:
    """Add an indexed causation_id column, so unresolved protected actions are found quickly.

    Events stored before this version keep a NULL column (rows are never rewritten); the
    first sequence number that has it is kept in the metadata.
    """
    conn.execute("ALTER TABLE events ADD COLUMN causation_id TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS events_by_causation ON events (causation_id)")
    first = (conn.execute("SELECT max(seq) FROM events").fetchone()[0] or 0) + 1
    conn.execute("INSERT OR IGNORE INTO meta (key, value) VALUES (?, ?)",
                 (CAUSATION_FROM, str(first)))


# Additive migrations by the schema version they create. A migration may add tables,
# columns or indexes; it must never rewrite or delete stored events.
MIGRATIONS: dict[int, Callable[[sqlite3.Connection], None]] = {1: _create_v1, 2: _create_v2}

_COLUMNS = ("seq, event_id, recorded_at, type, category, importance, outcome, project_id, "
            "correlation_id, body, prev_hash, hash")
_INSERT_COLUMNS = _COLUMNS + ", causation_id"


def _try_lock(fd: int, exclusive: bool) -> bool:
    """Try once to lock fd (shared or exclusive); return False if another holder conflicts.

    POSIX uses flock, which conflicts between separate open files even in one process.
    Windows has no shared lock in msvcrt, so every holder there is exclusive (readers then
    take turns too). Raises JournalUnavailable if the platform has no file locking.
    """
    if fcntl is not None:
        try:
            fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        except OSError as error:
            if error.errno in (errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES):
                return False
            raise
        return True
    if msvcrt is not None:  # pragma: no cover - Windows
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True
    raise JournalUnavailable("This system offers no file locking, so the journal cannot be "
                             "used safely.", "no_locking")  # pragma: no cover


def _unlock(fd: int) -> None:
    """Release a lock taken by _try_lock (closing the file also releases it)."""
    try:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_UN)
        elif msvcrt is not None:  # pragma: no cover - Windows
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    except OSError:
        pass


def _translate(error: BaseException) -> JournalError:
    """Return a safe JournalError for a SQLite or OS error; its text is not kept."""
    if isinstance(error, JournalError):
        return error
    if isinstance(error, OSError):
        code = error.errno
        if code == errno.ENOSPC:
            return JournalUnavailable("The disk is full.", "disk_full")
        if code in (errno.EACCES, errno.EPERM, errno.EROFS):
            return JournalUnavailable("Permission denied.", "permission_denied")
        return JournalUnavailable(f"The journal could not be accessed ({errno.errorcode.get(code, 'OSError')}).",
                                  "io_error")
    text = str(error).lower()
    if "locked" in text or "busy" in text:
        return JournalUnavailable("The journal is locked by another process.", "locked")
    if "full" in text:
        return JournalUnavailable("The disk is full.", "disk_full")
    if "readonly" in text or "read-only" in text or "permission" in text:
        return JournalUnavailable("The journal cannot be written (read-only or permission "
                                  "denied).", "permission_denied")
    if "unable to open" in text:
        return JournalUnavailable("The journal file could not be opened.", "cannot_open")
    if "not a database" in text or "malformed" in text or "corrupt" in text:
        return JournalCorrupt("The journal file is damaged or is not an audit journal.")
    if "disk i/o" in text:
        return JournalUnavailable("A disk error occurred.", "io_error")
    return JournalUnavailable(f"SQLite error ({type(error).__name__}).", "sqlite_error")


class SQLiteJournalStore:
    """One journal file in a private folder, plus its archives."""

    def __init__(self, directory: Path,
                 migrations: Mapping[int, Callable[[sqlite3.Connection], None]] | None = None
                 ) -> None:
        """Use directory for the journal; nothing is created until the first write."""
        self.directory = Path(directory)
        self.migrations = dict(MIGRATIONS if migrations is None else migrations)
        self.latest = max(self.migrations)
        self._held = threading.local()

    @property
    def path(self) -> Path:
        """Return the journal file's path."""
        return self.directory / JOURNAL_FILE

    @property
    def archive_directory(self) -> Path:
        """Return the folder that holds archived journals."""
        return self.directory / ARCHIVE_DIR

    # Path safety -----------------------------------------------------------------

    def _check_folder(self, folder: Path, create: bool) -> bool:
        """Check that folder is a real, private directory of this user; return if it exists.

        A link, another type or another owner is refused. Permissions wider than 0700 on
        a folder this user owns are narrowed.
        """
        try:
            info = os.lstat(folder)
        except FileNotFoundError:
            if not create:
                return False
            folder.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.mkdir(folder, 0o700)
            except FileExistsError:
                pass
            except OSError as error:
                raise _translate(error) from None
            info = os.lstat(folder)
        except OSError as error:
            raise _translate(error) from None
        if stat.S_ISLNK(info.st_mode):
            raise UnsafeJournalPath("The audit folder is a symbolic link; it was not used.")
        if not stat.S_ISDIR(info.st_mode):
            raise UnsafeJournalPath("The audit folder is not a directory; it was not used.")
        if POSIX:
            if info.st_uid != os.geteuid():
                raise UnsafeJournalPath("The audit folder belongs to another user; it was not "
                                        "used.")
            if info.st_mode & 0o077:
                os.chmod(folder, 0o700)
        return True

    def _check_file(self, path: Path) -> bool:
        """Check that path, if it exists, is a private regular file of this user.

        Returns whether it exists. Links (symbolic or hard), other types and other owners
        are refused; permissions wider than 0600 on a file this user owns are narrowed.
        """
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            return False
        except OSError as error:
            raise _translate(error) from None
        if stat.S_ISLNK(info.st_mode):
            raise UnsafeJournalPath("A journal file is a symbolic link; it was not used.")
        if not stat.S_ISREG(info.st_mode):
            raise UnsafeJournalPath("A journal file is not a regular file; it was not used.")
        if POSIX:
            if info.st_uid != os.geteuid():
                raise UnsafeJournalPath("A journal file belongs to another user; it was not "
                                        "used.")
            if info.st_nlink > 1:
                raise UnsafeJournalPath("A journal file has another hard link; it was not used.")
            if info.st_mode & 0o077:
                os.chmod(path, 0o600)
        return True

    def _side_files(self, base: Path) -> list[Path]:
        """Return the SQLite side files (-wal, -shm, -journal) that exist next to base."""
        return [Path(f"{base}{suffix}") for suffix in SIDE_SUFFIXES
                if os.path.lexists(f"{base}{suffix}")]

    def _check_paths(self, create: bool) -> bool:
        """Check the folder, journal and side files; return whether the journal exists."""
        if not self._check_folder(self.directory, create):
            return False
        exists = self._check_file(self.path)
        for side in self._side_files(self.path):
            self._check_file(side)
        if not exists and self._side_files(self.path):
            raise JournalUnavailable("SQLite side files exist without the journal; nothing was "
                                     "created over them. Run `coder audit status`.",
                                     "orphaned_files")
        return exists

    def _create_file(self) -> None:
        """Create the empty journal file with mode 0600, never following a link."""
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        flags |= getattr(os, "O_CLOEXEC", 0)
        try:
            os.close(os.open(self.path, flags, 0o600))
        except FileExistsError:
            self._check_file(self.path)
        except OSError as error:
            raise _translate(error) from None

    # Connections -----------------------------------------------------------------

    def _open(self, *, write: bool, link: Mapping[str, Any] | None = None) -> sqlite3.Connection:
        """Open the journal; with write, create or migrate it first.

        Raises JournalUnavailable (kind 'missing') if there is no journal and write is
        False. A damaged file is never replaced. Callers hold the journal lock (_connection).
        """
        exists = self._check_paths(create=write)
        if not exists:
            if not write:
                raise JournalUnavailable("No audit journal exists yet.", "missing")
            self._create_file()
        try:
            conn = sqlite3.connect(str(self.path), timeout=BUSY_TIMEOUT_SECONDS,
                                   isolation_level=None, check_same_thread=False)
        except sqlite3.Error as error:
            raise _translate(error) from None
        try:
            conn.execute(f"PRAGMA busy_timeout={int(BUSY_TIMEOUT_SECONDS * 1000)}")
            conn.execute("PRAGMA trusted_schema=OFF")
            conn.execute("PRAGMA synchronous=FULL")
            if write and conn.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                conn.execute("PRAGMA journal_mode=WAL")
            self._prepare(conn, write, link)
            for side in self._side_files(self.path):
                self._check_file(side)
        except BaseException as error:
            conn.close()
            if isinstance(error, (sqlite3.Error, OSError)):
                raise _translate(error) from None
            raise
        return conn

    def _prepare(self, conn: sqlite3.Connection, write: bool,
                 link: Mapping[str, Any] | None) -> None:
        """Check the schema version; with write, create or migrate the schema."""
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version > self.latest:
            raise JournalUnavailable("The journal was written by a newer CODER AI; it was not "
                                     "changed.", "newer_format")
        if version == self.latest:
            return
        objects = conn.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]
        if version == 0 and objects:
            raise JournalCorrupt("The journal file is not a CODER AI audit journal.")
        if not write:
            if version == 0:
                raise JournalUnavailable("No audit journal exists yet.", "missing")
            return  # An older schema is read as it is; only writers migrate.
        conn.execute("BEGIN IMMEDIATE")
        try:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version == 0 and conn.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]:
                raise JournalCorrupt("The journal file is not a CODER AI audit journal.")
            for number in range(version + 1, self.latest + 1):
                self.migrations[number](conn)
            if version == 0:
                import uuid

                values = {"format": FORMAT, "journal_id": str(uuid.uuid4()),
                          "created_at": utc_now(), "created_schema": str(self.latest)}
                for key, value in (link or {}).items():
                    values[f"previous_{key}"] = str(value)
                conn.executemany("INSERT INTO meta (key, value) VALUES (?, ?)",
                                 sorted(values.items()))
            conn.execute(f"PRAGMA user_version={self.latest}")
            conn.execute("COMMIT")
        except BaseException:
            _rollback(conn)
            raise

    # Cross-process coordination -------------------------------------------------------

    @property
    def lock_path(self) -> Path:
        """Return the file whose OS lock coordinates journal access with archiving."""
        return self.directory / LOCK_FILE

    def _open_lock_file(self) -> int:
        """Open (creating with mode 0600) the lock file, refusing links and other owners."""
        flags = (os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
                 | getattr(os, "O_CLOEXEC", 0))
        try:
            fd = os.open(self.lock_path, flags, 0o600)
        except OSError as error:
            if error.errno == errno.ELOOP:
                raise UnsafeJournalPath("The journal lock file is a symbolic link; it was not "
                                        "used.") from None
            raise _translate(error) from None
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise UnsafeJournalPath("The journal lock file is not a regular file.")
            if POSIX:
                if info.st_uid != os.geteuid():
                    raise UnsafeJournalPath("The journal lock file belongs to another user.")
                if info.st_nlink > 1:
                    raise UnsafeJournalPath("The journal lock file has another hard link.")
                if info.st_mode & 0o077:
                    os.fchmod(fd, 0o600)
        except BaseException:
            os.close(fd)
            raise
        return fd

    @contextmanager
    def _coordination(self, *, exclusive: bool, create: bool) -> Iterator[None]:
        """Hold the journal lock (shared or exclusive) for the block; bounded and fail-closed.

        Re-entrant within one thread for the same store (an archive reads the journal while
        holding the exclusive lock); asking for exclusive while holding shared is a bug and
        raises. If the audit folder does not exist (and create is False) there is nothing to
        coordinate with. Waits at most BUSY_TIMEOUT_SECONDS, then raises JournalUnavailable
        (kind 'locked').
        """
        held = getattr(self._held, "mode", None)
        if held is not None:
            if exclusive and held != "exclusive":
                raise JournalError("Internal error: the journal lock cannot be upgraded.",
                                   "lock_upgrade")
            yield
            return
        if not self._check_folder(self.directory, create):
            yield
            return
        fd = self._open_lock_file()
        try:
            deadline = time.monotonic() + BUSY_TIMEOUT_SECONDS
            while True:
                try:
                    if _try_lock(fd, exclusive):
                        break
                except OSError as error:
                    raise _translate(error) from None
                if time.monotonic() >= deadline:
                    raise JournalUnavailable(
                        "The audit journal is busy: another CODER AI process is archiving or "
                        "using it. Nothing was done; try again.", "locked")
                time.sleep(0.01)
            self._held.mode = "exclusive" if exclusive else "shared"
            try:
                yield
            finally:
                self._held.mode = None
                _unlock(fd)
        finally:
            os.close(fd)

    @contextmanager
    def _access(self, write: bool) -> Iterator[None]:
        """Hold the shared journal lock; before a write, finish an interrupted archive first.

        An archive record left by a process that stopped is finished under the exclusive
        lock, never while other processes have the journal open.
        """
        if getattr(self._held, "mode", None) is not None:
            yield
            return
        for _ in range(3):
            with self._coordination(exclusive=False, create=write):
                if not (write and os.path.lexists(self.directory / PENDING_FILE)):
                    yield
                    return
            with self._coordination(exclusive=True, create=True):
                self._resolve_pending()
        raise JournalUnavailable("An interrupted archive could not be finished; nothing was "
                                 "written. Run `coder audit status`.", "archive_pending")

    @contextmanager
    def _connection(self, *, write: bool) -> Iterator[sqlite3.Connection]:
        """Yield an open connection, under the shared journal lock; close it afterwards."""
        with self._access(write):
            conn = self._open(write=write)
            try:
                yield conn
            except sqlite3.IntegrityError as error:
                if "event_id" in str(error):
                    raise DuplicateEvent("An event with this ID is already recorded.") from None
                raise _translate(error) from None
            except (sqlite3.Error, OSError) as error:
                raise _translate(error) from None
            finally:
                conn.close()

    @staticmethod
    def _meta(conn: sqlite3.Connection) -> dict[str, str]:
        """Return the metadata table; raise JournalCorrupt if the identity is missing."""
        meta = dict(conn.execute("SELECT key, value FROM meta").fetchall())
        if meta.get("format") != FORMAT or not meta.get("journal_id"):
            raise JournalCorrupt("The journal's identity is missing or wrong.")
        return meta

    # Writing -----------------------------------------------------------------------

    def append(self, payload: Mapping[str, Any],
               guard: frozenset[str] | None = None) -> StoredEvent:
        """Append one validated event payload, assigning its sequence number and hashes.

        The newest stored event's hash is checked first, so nothing is chained onto an
        edited event. Raises DuplicateEvent, JournalCorrupt or JournalUnavailable.

        With guard (the event IDs of this process's own protected actions still running),
        the event is a new protected action: it is refused with JournalBlocked if any other
        protected action is unresolved, checked in the same transaction as the append.

        SQLite waits up to the busy timeout for other writers. A few operations (such as
        another process switching a new journal to WAL mode) report "locked" at once, so a
        locked journal is tried again until the same deadline.
        """
        deadline = time.monotonic() + BUSY_TIMEOUT_SECONDS
        while True:
            try:
                return self._append(payload, guard)
            except JournalUnavailable as error:
                if error.kind != "locked" or time.monotonic() >= deadline:
                    raise
                time.sleep(0.02)

    def _append(self, payload: Mapping[str, Any], guard: frozenset[str] | None) -> StoredEvent:
        """Append one event in a single BEGIN IMMEDIATE transaction (checking guard first)."""
        with self._connection(write=True) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                meta = self._meta(conn)
                journal_id = meta["journal_id"]
                if guard is not None:
                    pending = self._unresolved(conn, meta, guard)
                    if pending:
                        raise JournalBlocked(blocked_message(len(pending)), pending)
                last = conn.execute("SELECT seq, hash, body FROM events ORDER BY seq DESC "
                                    "LIMIT 1").fetchone()
                if last is None:
                    seq, previous = 1, genesis_hash(journal_id)
                else:
                    if digest(last[2]) != last[1]:
                        raise JournalCorrupt("The newest event does not match its hash, so "
                                             "nothing more is added. Run `coder audit verify`.")
                    seq, previous = last[0] + 1, last[1]
                record = dict(payload, seq=seq, recorded_at=utc_now(), prev_hash=previous)
                body = canonical(record)
                value = digest(body)
                values = (seq, record["event_id"], record["recorded_at"], record["type"],
                          record["category"], record["importance"], record["outcome"],
                          record.get("project_id"), record.get("correlation_id"), body,
                          previous, value)
                if _has_causation(conn):
                    conn.execute(f"INSERT INTO events ({_INSERT_COLUMNS}) VALUES "
                                 "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                 (*values, record.get("causation_id")))
                else:  # A store configured without schema 2 (older layouts, tests).
                    conn.execute(f"INSERT INTO events ({_COLUMNS}) VALUES "
                                 "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", values)
                conn.execute("COMMIT")
            except BaseException:
                _rollback(conn)
                raise
            return StoredEvent(seq, value, record)

    def _unresolved(self, conn: sqlite3.Connection, meta: Mapping[str, str],
                    running: frozenset[str] = frozenset()) -> tuple[PendingAction, ...]:
        """Return the protected actions with no later outcome, except those in running.

        Events stored before schema 2 have no causation_id column; for them the stored
        bodies are read instead. Unreadable bodies never resolve anything (fail closed).
        """
        indexed = _has_causation(conn)
        if indexed:
            rows = conn.execute(
                "SELECT seq, event_id, type, recorded_at, body FROM events AS intent "
                "WHERE outcome = 'requested' AND importance = 'critical' AND NOT EXISTS "
                "(SELECT 1 FROM events AS later WHERE later.causation_id = intent.event_id) "
                "ORDER BY seq").fetchall()
            first = int(meta.get(CAUSATION_FROM, "1"))
        else:
            rows = conn.execute("SELECT seq, event_id, type, recorded_at, body FROM events "
                                "WHERE outcome = 'requested' AND importance = 'critical' "
                                "ORDER BY seq").fetchall()
            first = None
        rows = [row for row in rows if row[1] not in running]
        if rows and (first is None or rows[0][0] < first):
            limit = "" if first is None else f" AND seq < {int(first)}"
            resolved = set()
            for (body,) in conn.execute(f"SELECT body FROM events WHERE seq > ?{limit}",
                                        (rows[0][0],)):
                try:
                    cause = json.loads(body).get("causation_id")
                except (ValueError, AttributeError):
                    continue
                if isinstance(cause, str):
                    resolved.add(cause)
            rows = [row for row in rows if row[1] not in resolved]
        pending = []
        for seq, event_id, type_, recorded_at, body in rows:
            try:
                run_id = json.loads(body).get("run_id")
            except (ValueError, AttributeError):
                run_id = None
            pending.append(PendingAction(seq, event_id, type_, recorded_at,
                                         run_id if isinstance(run_id, str) else None))
        return tuple(pending)

    def unresolved(self, running: frozenset[str] = frozenset()) -> tuple[PendingAction, ...]:
        """Return the protected actions whose outcome is not recorded (none if no journal).

        Raises JournalError if the journal exists but cannot be read, so callers can fail
        closed.
        """
        if not self._check_paths(create=False):
            return ()
        with self._connection(write=False) as conn:
            conn.execute("BEGIN")
            try:
                return self._unresolved(conn, self._meta(conn), running)
            finally:
                _rollback(conn)

    def probe(self) -> None:
        """Check that the journal can be written now, without adding anything."""
        with self._connection(write=True) as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("ROLLBACK")

    # Reading -----------------------------------------------------------------------

    def info(self) -> JournalInfo:
        """Return the journal's identity, size, head and archive link; checks no hashes."""
        pending = os.path.lexists(self.directory / PENDING_FILE)
        with self._connection(write=False) as conn:
            meta = self._meta(conn)
            count = conn.execute("SELECT count(*) FROM events").fetchone()[0]
            head = conn.execute("SELECT seq, hash FROM events ORDER BY seq DESC "
                                "LIMIT 1").fetchone()
            version = conn.execute("PRAGMA user_version").fetchone()[0]
        previous = {key.removeprefix("previous_"): value for key, value in meta.items()
                    if key.startswith("previous_")}
        return JournalInfo(meta["journal_id"], meta.get("created_at"), version, count,
                           head[0] if head else None, head[1] if head else None, previous,
                           pending)

    def events(self, *, limit: int = 20, type_: str | None = None,
               category: str | None = None, outcome: str | None = None,
               project_id: str | None = None) -> list[StoredEvent]:
        """Return up to limit stored events, newest first, matching every given filter."""
        clauses, values = [], []
        for column, value in (("type", type_), ("category", category), ("outcome", outcome),
                              ("project_id", project_id)):
            if value is not None:
                clauses.append(f"{column} = ?")
                values.append(value)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connection(write=False) as conn:
            rows = conn.execute(f"SELECT seq, hash, body FROM events {where} ORDER BY seq DESC "
                                "LIMIT ?", (*values, max(0, int(limit)))).fetchall()
        result = []
        for seq, value, body in rows:
            try:
                record = json.loads(body)
            except (TypeError, ValueError):
                record = None
            result.append(StoredEvent(seq, value, record if isinstance(record, dict) else None))
        return result

    # Verification ----------------------------------------------------------------

    def verify(self) -> VerifyReport:
        """Check SQLite's integrity and the whole hash chain; never changes anything."""
        try:
            with self._connection(write=False) as conn:
                conn.execute("BEGIN")
                try:
                    return self._verify(conn)
                finally:
                    _rollback(conn)
        except JournalCorrupt as error:
            return VerifyReport(FAILED, problems=(Problem("corrupt", str(error)),),
                                problem_count=1, reason=str(error))
        except JournalError as error:
            return VerifyReport(UNREADABLE, reason=str(error))

    def _verify(self, conn: sqlite3.Connection,
                sink: Callable[[int, str, dict[str, Any]], None] | None = None) -> VerifyReport:
        """Verify within the caller's read transaction; pass each readable event to sink."""
        problems: list[Problem] = []
        warnings: list[str] = []
        integrity = [row[0] for row in conn.execute("PRAGMA integrity_check").fetchall()]
        if integrity != ["ok"]:
            problems.append(Problem("sqlite_integrity", "SQLite reports the file is damaged."))
        meta = self._meta(conn)
        journal_id = meta["journal_id"]
        checker = ChainChecker(journal_id)
        indexed = _has_causation(conn)
        first = int(meta.get(CAUSATION_FROM, "1")) if indexed else None
        select = _INSERT_COLUMNS if indexed else _COLUMNS + ", NULL"
        for row in conn.execute(f"SELECT {select} FROM events ORDER BY seq"):
            seq, event_id, recorded_at, type_, category, importance, outcome, project_id, \
                correlation_id, body, prev_hash, value, causation_id = row
            record = checker.check(seq, body, value, prev_hash)
            if record is not None:
                columns = {"event_id": event_id, "recorded_at": recorded_at, "type": type_,
                           "category": category, "importance": importance,
                           "outcome": outcome, "project_id": project_id,
                           "correlation_id": correlation_id}
                if first is not None and isinstance(seq, int) and seq >= first:
                    columns["causation_id"] = causation_id
                if any(record.get(key) != wanted for key, wanted in columns.items()):
                    checker.problem("column_mismatch", "The indexed columns do not match "
                                                       "the stored event.", seq)
                if sink is not None:
                    sink(seq, value, record)
        problems += checker.problems
        warnings += checker.warnings
        return VerifyReport(VERIFIED if not problems else FAILED, journal_id, checker.count,
                            checker.head_seq, checker.head_hash,
                            tuple(problems[:MAX_REPORTED_PROBLEMS]), len(problems),
                            tuple(warnings[:MAX_REPORTED_PROBLEMS]))

    # Export ------------------------------------------------------------------------

    def export(self, destination: Path) -> ExportResult:
        """Write the journal as verifiable JSON Lines to a new file at destination.

        The first line is a header with the journal's identity and head; then one line per
        event, in sequence order, with its hash. An existing destination (including a link)
        is never overwritten, and a partly written file is removed.
        """
        destination = Path(destination)
        if os.path.lexists(destination):
            raise ExportError("The export file already exists; choose a new name.", "exists")
        parent = destination.parent
        if not parent.is_dir():
            raise ExportError("The export folder does not exist.", "no_folder")
        try:
            if parent.resolve() in (self.directory.resolve(), self.archive_directory.resolve()):
                raise ExportError("Export to a folder outside the audit folder.", "unsafe")
        except OSError as error:
            raise _translate(error) from None
        with self._connection(write=False) as conn:
            conn.execute("BEGIN")  # One snapshot for both passes, so header and events agree.
            report = self._verify(conn)
            meta = self._meta(conn)
            flags = (os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_CLOEXEC", 0))
            try:
                handle = os.open(destination, flags, 0o600)
            except FileExistsError:
                raise ExportError("The export file already exists; choose a new name.",
                                  "exists") from None
            except OSError as error:
                raise ExportError(f"The export file could not be created: "
                                  f"{_translate(error)}", "cannot_create") from None
            try:
                with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
                    header = {
                        "format": EXPORT_FORMAT, "export_version": EXPORT_VERSION,
                        "journal_id": meta["journal_id"], "created_at": meta.get("created_at"),
                        "store_schema": conn.execute("PRAGMA user_version").fetchone()[0],
                        "exported_at": utc_now(), "events": report.events,
                        "head_seq": report.head_seq, "head_hash": report.head_hash,
                        "genesis_hash": genesis_hash(meta["journal_id"]),
                        "verified": report.ok, "problems": report.problem_count,
                        "previous_journal": {key.removeprefix("previous_"): value
                                             for key, value in meta.items()
                                             if key.startswith("previous_")} or None,
                    }
                    stream.write(canonical(header) + "\n")

                    def write(seq: int, value: str, record: dict[str, Any]) -> None:
                        """Write one event line."""
                        stream.write(canonical({"seq": seq, "hash": value, "event": record})
                                     + "\n")

                    again = self._verify(conn, write)
                    if (again.head_seq, again.head_hash) != (report.head_seq, report.head_hash):
                        raise ExportError("The journal changed during the export.", "changed")
                    stream.flush()
                    os.fsync(stream.fileno())
                _rollback(conn)
            except BaseException as error:
                _rollback(conn)
                try:
                    os.unlink(destination)
                except OSError:
                    pass
                if isinstance(error, (OSError, sqlite3.Error)):
                    raise ExportError(f"The export could not be written: {_translate(error)}",
                                      "write_failed") from None
                raise
        return ExportResult(report.events, report.head_seq, report.head_hash, report)

    # Archive -----------------------------------------------------------------------

    def _write_private(self, path: Path, data: Mapping[str, Any]) -> None:
        """Write a small JSON file atomically with mode 0600."""
        temp = path.with_name(f".{path.name}.tmp")
        flags = (os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
                 | getattr(os, "O_CLOEXEC", 0))
        if os.path.lexists(temp):
            self._check_file(temp)
        handle = os.open(temp, flags, 0o600)
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                stream.write(json.dumps(dict(data), indent=2, sort_keys=True) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, path)
        except BaseException:
            try:
                os.unlink(temp)
            except OSError:
                pass
            raise

    def _read_pending(self) -> dict[str, Any] | None:
        """Return the unfinished archive's record, or None if there is none."""
        path = self.directory / PENDING_FILE
        if not self._check_file(path):
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise JournalUnavailable("An unfinished archive record is unreadable; nothing was "
                                     "changed. Run `coder audit status`.",
                                     "archive_pending") from None
        if not isinstance(data, dict) or not isinstance(data.get("archive_name"), str):
            raise JournalUnavailable("An unfinished archive record is malformed; nothing was "
                                     "changed.", "archive_pending")
        return data

    def _resolve_pending(self) -> None:
        """Finish or clear an archive that was interrupted, before any write.

        If the journal was already moved aside, the new journal is created with the link to
        it (moving any leftover side files first); if the journal is still in place, the
        archive never happened or already finished, and the record is removed.
        """
        if not self._check_folder(self.directory, create=False):
            return
        pending = self._read_pending()
        if pending is None:
            return
        name = Path(pending["archive_name"]).name
        target = self.archive_directory / name
        if self._check_file(self.path):
            (self.directory / PENDING_FILE).unlink()
            return
        if not self._check_file(target):
            raise JournalUnavailable("An archive was interrupted and the previous journal "
                                     "cannot be found; nothing was created. Run `coder audit "
                                     "status`.", "archive_pending")
        for side in self._side_files(self.path):
            moved = Path(f"{target}{str(side)[len(str(self.path)):]}")
            if not os.path.lexists(moved):
                os.rename(side, moved)
        self._create_linked(pending)

    def _create_linked(self, pending: Mapping[str, Any]) -> None:
        """Create the new journal linked to the archived one, then drop the pending record."""
        link = {key.removeprefix("previous_"): pending[key] for key in (
            "previous_journal_id", "previous_head_seq", "previous_head_hash",
            "previous_verified")}
        link["archive"] = Path(pending["archive_name"]).name
        self._check_folder(self.directory, create=True)
        self._create_file()
        conn = self._open_new(link)
        conn.close()
        (self.directory / PENDING_FILE).unlink(missing_ok=True)

    def _open_new(self, link: Mapping[str, Any]) -> sqlite3.Connection:
        """Open the freshly created journal file and write its schema and linked identity."""
        try:
            conn = sqlite3.connect(str(self.path), timeout=BUSY_TIMEOUT_SECONDS,
                                   isolation_level=None, check_same_thread=False)
            conn.execute("PRAGMA trusted_schema=OFF")
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute("PRAGMA journal_mode=WAL")
            self._prepare(conn, True, link)
            return conn
        except sqlite3.Error as error:
            raise _translate(error) from None

    def archive(self) -> tuple[VerifyReport, ArchiveResult]:
        """Verify the journal, move it into the archive folder and start a new, linked one.

        Everything happens under the exclusive journal lock, so no other process has the
        journal open, and none can write to it, between verification and the move; the
        verification recorded is therefore of exactly the file archived. If another process
        holds the lock for longer than BUSY_TIMEOUT_SECONDS, nothing is changed and
        JournalUnavailable (kind 'locked') is raised. Nothing is deleted or overwritten: the
        old file (and its side files) are renamed into the archive folder, a manifest with
        the verification result is written next to it, and the new journal's metadata records
        the old identity, head and verification state. If this stops partway, the next write
        finishes it from the pending record (also under the exclusive lock).
        """
        with self._coordination(exclusive=True, create=False):
            self._resolve_pending()
            if not self._check_paths(create=False):
                raise JournalUnavailable("No audit journal exists yet; there is nothing to "
                                         "archive.", "missing")
            report = self.verify()
            return report, self._archive_locked(report)

    def _archive_locked(self, report: VerifyReport) -> ArchiveResult:
        """Archive the journal just verified as report; the caller holds the exclusive lock."""
        try:
            unresolved: tuple[PendingAction, ...] | None = self.unresolved()
        except JournalError:  # A damaged journal is still archived; the manifest says so.
            unresolved = None
        if unresolved:
            raise JournalBlocked(f"{len(unresolved)} protected action(s) have no recorded "
                                 "outcome. Archiving now would hide them, so nothing was "
                                 "archived; run `coder audit resolve` first.", unresolved)
        self._check_folder(self.archive_directory, create=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        previous_id = report.journal_id or "unknown"
        name = f"journal-{stamp}-{previous_id[:8]}.sqlite3"
        target = self.archive_directory / name
        if os.path.lexists(target):
            raise JournalUnavailable("An archive with this name already exists; try again.",
                                     "archive_exists")
        pending = {
            "archive_name": name, "previous_journal_id": previous_id,
            "previous_head_seq": report.head_seq or 0,
            "previous_head_hash": report.head_hash or "",
            "previous_verified": report.state, "previous_problems": report.problem_count,
            "problem_kinds": sorted({problem.kind for problem in report.problems}),
            "unresolved_actions": "unknown" if unresolved is None else 0,
            "started_at": utc_now(),
        }
        try:
            self._write_private(self.archive_directory / f"{name}.json", pending)
            self._write_private(self.directory / PENDING_FILE, pending)
        except OSError as error:
            raise _translate(error) from None
        try:  # Fold the WAL into the main file, so the archive is usually one file.
            with closing(sqlite3.connect(str(self.path), timeout=BUSY_TIMEOUT_SECONDS,
                                         isolation_level=None)) as conn:
                conn.execute("PRAGMA trusted_schema=OFF")
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                conn.execute("PRAGMA journal_mode=DELETE")
        except sqlite3.Error:
            pass  # A damaged or busy journal is moved with its side files as it is.
        try:
            os.rename(self.path, target)
        except OSError as error:
            (self.directory / PENDING_FILE).unlink(missing_ok=True)
            raise _translate(error) from None
        try:
            for side in self._side_files(self.path):
                os.rename(side, Path(f"{target}{str(side)[len(str(self.path)):]}"))
            self._create_linked(pending)
            with self._connection(write=False) as conn:
                meta = self._meta(conn)
        except (OSError, sqlite3.Error) as error:
            raise _translate(error) from None
        new_id = meta["journal_id"]
        if meta.get("previous_journal_id") != previous_id:
            raise JournalUnavailable(
                "Another CODER AI process started a new journal at the same moment, so the new "
                "journal is not linked. The previous journal is preserved in the archive folder "
                f"as {name}, with its verification result in {name}.json.", "archive_race")
        return ArchiveResult(name, previous_id, pending["previous_head_seq"],
                             pending["previous_head_hash"], report.state, new_id)


def _has_causation(conn: sqlite3.Connection) -> bool:
    """Return True if the events table has the schema 2 causation_id column."""
    return "causation_id" in {row[1] for row in conn.execute("PRAGMA table_info(events)")}


def blocked_message(count: int) -> str:
    """Return the safe explanation shown when protected actions are blocked."""
    return (f"{count} earlier protected action(s) have no recorded outcome: each may or may "
            "not have happened, or may still be running in another CODER AI process. "
            "Protected actions stay blocked until each is resolved; see `coder audit status`, "
            "then `coder audit resolve`.")


def _rollback(conn: sqlite3.Connection) -> None:
    """Roll back the open transaction, if any, ignoring errors."""
    try:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
    except sqlite3.Error:
        pass


class ChainChecker:
    """Check events one by one against the hash chain of one journal."""

    def __init__(self, journal_id: str) -> None:
        """Start at the journal's genesis value."""
        self.expected_seq = 1
        self.previous = genesis_hash(journal_id)
        self.seen: set[str] = set()
        self.last_time: str | None = None
        self.count = 0
        self.head_seq: int | None = None
        self.head_hash: str | None = None
        self.problems: list[Problem] = []
        self.warnings: list[str] = []

    def problem(self, kind: str, detail: str, seq: int | None) -> None:
        """Record one problem."""
        self.problems.append(Problem(kind, detail, seq))

    def check(self, seq: Any, body: Any, value: Any, prev_hash: Any) -> dict[str, Any] | None:
        """Check one stored event; return its record if it can be read, else None."""
        self.count += 1
        if not isinstance(seq, int) or seq != self.expected_seq:
            self.problem("sequence_gap", f"Expected event {self.expected_seq}; events are "
                                         "missing or out of order.", seq if isinstance(seq, int)
                         else None)
        self.expected_seq = (seq if isinstance(seq, int) else self.expected_seq) + 1
        self.head_seq, self.head_hash = seq, value
        if not isinstance(body, str) or not isinstance(value, str):
            self.problem("unreadable_event", "The event is not stored as text.", seq)
            self.previous = value
            return None
        if digest(body) != value:
            self.problem("hash_mismatch", "The event was changed after it was recorded.", seq)
        if prev_hash != self.previous:
            self.problem("chain_break", "The event does not follow the previous event; events "
                                        "were removed, inserted or reordered.", seq)
        self.previous = value
        try:
            record = json.loads(body)
        except ValueError:
            self.problem("unreadable_event", "The event is not valid JSON.", seq)
            return None
        if not isinstance(record, dict):
            self.problem("unreadable_event", "The event is not an object.", seq)
            return None
        if canonical(record) != body:
            self.problem("not_canonical", "The event is not in canonical form.", seq)
        if record.get("seq") != seq:
            self.problem("sequence_mismatch", "The event's own number does not match its "
                                              "position; events were reordered.", seq)
        if record.get("prev_hash") != prev_hash:
            self.problem("chain_break", "The event's previous-hash field was changed.", seq)
        event_id = record.get("event_id")
        if event_id in self.seen:
            self.problem("duplicate_event", "The same event ID appears more than once.", seq)
        if isinstance(event_id, str):
            self.seen.add(event_id)
        try:
            event_from_record(record)
        except ValueError as error:
            self.problem("invalid_event", str(error), seq)
        recorded_at = record.get("recorded_at")
        if not isinstance(recorded_at, str):
            self.problem("invalid_event", "The event has no timestamp.", seq)
        else:
            if self.last_time is not None and recorded_at < self.last_time:
                self.warnings.append(f"Event {seq} has an earlier time than the event before "
                                     "it (the clock may have changed); order is by number.")
            self.last_time = recorded_at
        return record


def verify_export(path: Path) -> VerifyReport:
    """Check an exported file on its own: its header, every hash and the whole chain."""
    try:
        with open(path, encoding="utf-8") as stream:
            lines = stream.read().splitlines()
    except (OSError, UnicodeDecodeError) as error:
        return VerifyReport(UNREADABLE, reason=f"The export could not be read "
                                               f"({type(error).__name__}).")
    try:
        header = json.loads(lines[0]) if lines else None
    except ValueError:
        header = None
    if (not isinstance(header, dict) or header.get("format") != EXPORT_FORMAT
            or not isinstance(header.get("journal_id"), str)):
        return VerifyReport(UNREADABLE, reason="This is not a CODER AI audit export.")
    journal_id = header["journal_id"]
    checker = ChainChecker(journal_id)
    if header.get("genesis_hash") != genesis_hash(journal_id):
        checker.problem("header", "The header's genesis hash does not match its journal ID.",
                        None)
    for number, line in enumerate(lines[1:], start=2):
        try:
            item = json.loads(line)
            event = item["event"]
            body = canonical(event)
            checker.check(item["seq"], body, item["hash"],
                          event.get("prev_hash") if isinstance(event, dict) else None)
        except (ValueError, KeyError, TypeError, AttributeError):
            checker.problem("unreadable_event", f"Line {number} is not a valid event line.", None)
    if (checker.count, checker.head_seq, checker.head_hash) != (
            header.get("events"), header.get("head_seq"), header.get("head_hash")):
        checker.problem("header", "The events do not match the header's count and head; the "
                                  "export was cut short or changed.", None)
    problems = checker.problems
    return VerifyReport(VERIFIED if not problems else FAILED, journal_id, checker.count,
                        checker.head_seq, checker.head_hash,
                        tuple(problems[:MAX_REPORTED_PROBLEMS]), len(problems),
                        tuple(checker.warnings[:MAX_REPORTED_PROBLEMS]))


__all__ = ["ArchiveResult", "DuplicateEvent", "ExportError", "ExportResult", "JournalCorrupt",
           "JournalError", "JournalInfo", "JournalUnavailable", "Problem", "SQLiteJournalStore",
           "StoredEvent", "UnsafeJournalPath", "VerifyReport", "canonical", "digest",
           "genesis_hash", "verify_export"]
