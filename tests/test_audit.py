"""Tests for the audit journal core: events, privacy, SQLite storage, hash chain and policy."""

import json
import os
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import audit_isolation  # noqa: F401  Keeps tests off the real audit journal.

from coder_ai.audit import (
    Actor,
    ActorKind,
    Approval,
    AuditEvent,
    AuditJournal,
    AuditUnavailable,
    Decision,
    ErrorSummary,
    Outcome,
    ProviderIdentity,
    Resource,
    ResourceKind,
    SQLiteJournalStore,
    actor,
    identifier,
    safe_text,
)
from coder_ai.audit import events as events_module
from coder_ai.audit import sqlite_store
from coder_ai.audit.events import CATALOGUE, EventSpec, Importance, event_from_record
from coder_ai.audit.sqlite_store import (
    DuplicateEvent,
    JournalCorrupt,
    JournalUnavailable,
    UnsafeJournalPath,
    canonical,
    digest,
    verify_export,
)

SRC = str(Path(__file__).resolve().parents[1] / "src")
POSIX = os.name == "posix"


def command_event(code: int = 0, **changes) -> AuditEvent:
    """Return a valid diagnostic event."""
    return AuditEvent("cli.command", Outcome.SUCCEEDED if code == 0 else Outcome.FAILED,
                      actor("cli"), metadata={"command": "models", "exit_code": code}, **changes)


def config_event(outcome: Outcome = Outcome.REQUESTED) -> AuditEvent:
    """Return a valid critical event."""
    return AuditEvent("config.changed", outcome, actor("config_editor"),
                      resource=Resource(ResourceKind.CONFIG, "ollama.model"),
                      metadata={"key": "ollama.model", "value": "qwen2.5-coder:7b"})


class Folder(unittest.TestCase):
    """A test with a private temporary folder and a store in it."""

    def setUp(self) -> None:
        """Create the folder and a store."""
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.store = SQLiteJournalStore(self.base / "audit")
        self.journal = AuditJournal(self.store)

    def fill(self, count: int) -> None:
        """Record count events."""
        for _ in range(count):
            self.assertTrue(self.journal.record(command_event()).ok)

    def raw(self) -> sqlite3.Connection:
        """Return a plain connection to the journal, as a person editing it would use."""
        conn = sqlite3.connect(self.store.path, isolation_level=None)
        self.addCleanup(conn.close)
        return conn

    def tamper(self, *statements: str) -> None:
        """Drop the append-only triggers and run statements, like a deliberate edit."""
        conn = self.raw()
        conn.execute("DROP TRIGGER events_no_update")
        conn.execute("DROP TRIGGER events_no_delete")
        for statement in statements:
            conn.execute(statement)
        conn.close()


class EventValidationTests(unittest.TestCase):
    """Events follow the closed catalogue and the privacy rules."""

    def test_valid_event_has_every_required_field(self) -> None:
        """A valid event's payload carries schema, identity, type, actor and outcome."""
        payload = command_event().payload("run1")
        for key in ("schema", "event_id", "run_id", "type", "category", "importance", "actor",
                    "action", "outcome"):
            self.assertIn(key, payload)
        self.assertEqual(payload["category"], "lifecycle")
        self.assertEqual(payload["importance"], "diagnostic")
        self.assertEqual(payload["action"], "run")

    def test_unknown_or_malformed_events_are_rejected(self) -> None:
        """Unknown types and values outside the catalogue never become events."""
        cases = [
            lambda: AuditEvent("policy.decided", Outcome.ALLOWED, actor("x")),
            lambda: AuditEvent("egress.sent", Outcome.SUCCEEDED, actor("x")),
            lambda: AuditEvent("cli.command", Outcome.ALLOWED, actor("cli")),
            lambda: AuditEvent("cli.command", "succeeded", actor("cli")),
            lambda: AuditEvent("config.changed", Outcome.REQUESTED, actor("x"),
                               action=events_module.Action.DELETE),
            lambda: AuditEvent("cli.command", Outcome.SUCCEEDED, actor("cli"),
                               resource=Resource(ResourceKind.CREDENTIAL, "x")),
            lambda: AuditEvent("cli.command", Outcome.SUCCEEDED, actor("cli"),
                               metadata={"prompt": "hello"}),
            lambda: AuditEvent("cli.command", Outcome.SUCCEEDED, actor("cli"),
                               metadata={"exit_code": "0"}),
            lambda: AuditEvent("cli.command", Outcome.SUCCEEDED, actor("cli"),
                               metadata={"exit_code": True}),
            lambda: AuditEvent("security.refused", Outcome.REFUSED, actor("x"),
                               metadata={"reason": "anything"}),
            lambda: AuditEvent("cli.command", Outcome.SUCCEEDED, actor("cli"), duration_ms=-1),
            lambda: AuditEvent("cli.command", Outcome.SUCCEEDED, actor("cli"), event_id="1"),
            lambda: AuditEvent("cli.command", Outcome.SUCCEEDED, actor("cli"), project_id="x"),
            lambda: AuditEvent("cli.command", Outcome.SUCCEEDED, Actor(ActorKind.USER, "a b")),
        ]
        for case in cases:
            with self.subTest(case=case), self.assertRaises(ValueError):
                case()

    def test_egress_events_are_catalogued(self) -> None:
        """Phase 6.0 egress events are allowlisted."""
        egress = sorted(name for name in CATALOGUE if name.startswith("egress."))
        self.assertEqual(egress, ["egress.decided", "egress.requested", "egress.transferred"])
        self.assertEqual(sorted(name for name in CATALOGUE if name.startswith("policy.")),
                         ["policy.allowed", "policy.decided"])

    def test_metadata_size_is_limited(self) -> None:
        """Metadata larger than 2 KB is rejected."""
        spec = EventSpec("x.y", events_module.Category.AUDIT, Importance.NORMAL,
                         (events_module.Action.RECORD,), frozenset({Outcome.FAILED}),
                         {f"k{index}": str for index in range(20)})
        values = {f"k{index}": "v" * 150 for index in range(20)}
        with self.assertRaises(ValueError):
            events_module._metadata(spec, values)
        self.assertEqual(events_module._metadata(spec, {"k1": "v"}), {"k1": "v"})

    def test_free_text_is_redacted_and_sanitized(self) -> None:
        """Error summaries lose secrets, terminal escapes, newlines and absolute paths."""
        message = ("token sk-abcdefghijklmnopqrstuvwxyz0123 at /Users/someone/project/x.py "
                   "and C:\\Users\\someone and ~/secret and http://user:hunter22@host:1/api "
                   "\x1b[31mred\x07\nnext\r")
        summary = ErrorSummary("failed", message)
        for unsafe in ("sk-abc", "/Users/someone", "C:\\Users", "~/secret", "hunter22",
                       "\x1b", "\x07", "\n", "\r"):
            self.assertNotIn(unsafe, summary.message)
        self.assertIn("[REDACTED]", summary.message)
        self.assertIn("[path]", summary.message)
        self.assertIn("http://user:[REDACTED]@host:1/api", summary.message)
        self.assertLessEqual(len(safe_text("x" * 500)), events_module.MAX_TEXT)
        self.assertEqual(safe_text(summary.message), summary.message)

    def test_identifiers_never_hold_paths_or_secrets(self) -> None:
        """Resource and model identifiers refuse paths and secrets; identifier() coerces."""
        for bad in ("/etc/passwd", "~/x", "C:/Users/x", "C:\\x", "a b", "x\x1b", "",
                    "sk-abcdefghijklmnopqrstuvwxyz0123", "x" * 200):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    Resource(ResourceKind.MODEL, bad)
                self.assertEqual(identifier(bad), events_module.INVALID_IDENTIFIER)
        for good in ("qwen2.5-coder:7b", "library/llama3:8b", "hf.co/user/model:Q4_K_M",
                     "read_file", "ollama.model"):
            self.assertEqual(identifier(good), good)
            Resource(ResourceKind.MODEL, good)
        with self.assertRaises(ValueError):
            ProviderIdentity("Ollama")

    def test_stored_records_are_revalidated(self) -> None:
        """A record with an extra field or a raw secret is rejected when read back."""
        event = AuditEvent("approval.decided", Outcome.ALLOWED, actor("tool_executor"),
                           resource=Resource(ResourceKind.TOOL, "write_file"),
                           approval=Approval(Decision.APPROVED),
                           provider=ProviderIdentity("ollama", "m:1"),
                           error=ErrorSummary("x", "y"))
        record = dict(event.payload("run1"), seq=1, recorded_at="t", prev_hash="h")
        rebuilt, run_id = event_from_record(record)
        self.assertEqual((rebuilt, run_id), (event, "run1"))
        for change in ({"prompt": "the user's prompt"},
                       {"error": {"kind": "x", "message": "sk-abcdefghijklmnopqrstuvwxyz012"}},
                       {"schema": 2}, {"category": "user"}, {"run_id": "a b"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                event_from_record({**record, **change})


class StorageTests(Folder):
    """The SQLite store: creation, permissions, path safety, append-only and concurrency."""

    def test_events_are_appended_in_order_with_contiguous_numbers(self) -> None:
        """Each event gets the next number and links to the previous hash."""
        self.fill(5)
        rows = self.raw().execute("SELECT seq, prev_hash, hash, body FROM events ORDER BY seq")
        rows = rows.fetchall()
        self.assertEqual([row[0] for row in rows], [1, 2, 3, 4, 5])
        info = self.store.info()
        self.assertEqual(rows[0][1], sqlite_store.genesis_hash(info.journal_id))
        for before, after in zip(rows, rows[1:]):
            self.assertEqual(after[1], before[2])
        for row in rows:
            self.assertEqual(digest(row[3]), row[2])
            self.assertEqual(canonical(json.loads(row[3])), row[3])
        self.assertEqual((info.events, info.head_seq, info.head_hash), (5, 5, rows[-1][2]))

    def test_wal_and_full_synchronous_mode(self) -> None:
        """The journal uses WAL mode; writes use synchronous=FULL."""
        self.fill(1)
        self.assertEqual(self.raw().execute("PRAGMA journal_mode").fetchone()[0], "wal")
        conn = self.store._open(write=True)
        self.addCleanup(conn.close)
        self.assertEqual(conn.execute("PRAGMA synchronous").fetchone()[0], 2)
        self.assertEqual(conn.execute("PRAGMA busy_timeout").fetchone()[0], 5000)

    @unittest.skipUnless(POSIX, "POSIX permissions")
    def test_folder_and_file_are_private(self) -> None:
        """The folder is 0700 and the journal file 0600; wider modes are narrowed."""
        self.fill(1)
        self.assertEqual(stat.S_IMODE(os.stat(self.store.directory).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(self.store.path).st_mode), 0o600)
        os.chmod(self.store.directory, 0o755)
        os.chmod(self.store.path, 0o644)
        self.fill(1)
        self.assertEqual(stat.S_IMODE(os.stat(self.store.directory).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(self.store.path).st_mode), 0o600)

    @unittest.skipUnless(POSIX, "symbolic links")
    def test_symbolic_links_are_refused(self) -> None:
        """A linked folder or journal file is never followed or written."""
        elsewhere = self.base / "elsewhere"
        elsewhere.mkdir()
        os.symlink(elsewhere, self.base / "audit")
        with self.assertRaises(UnsafeJournalPath):
            self.store.append(command_event().payload("r"))
        self.assertEqual(list(elsewhere.iterdir()), [])

        (self.base / "audit").unlink()
        (self.base / "audit").mkdir(mode=0o700)
        target = elsewhere / "target.sqlite3"
        target.write_bytes(b"")
        os.symlink(target, self.store.path)
        result = self.journal.record(command_event())
        self.assertFalse(result.ok)
        self.assertEqual(result.kind, "unsafe_path")
        self.assertEqual(target.read_bytes(), b"")

    @unittest.skipUnless(POSIX, "hard links")
    def test_hard_linked_journal_is_refused(self) -> None:
        """A journal file with another hard link is not used."""
        self.fill(1)
        os.link(self.store.path, self.base / "copy")
        with self.assertRaises(UnsafeJournalPath):
            self.store.append(command_event().payload("r"))

    @unittest.skipUnless(POSIX, "file ownership")
    def test_files_of_another_user_are_refused(self) -> None:
        """A folder or file owned by another user is not used."""
        self.fill(1)
        with mock.patch.object(sqlite_store.os, "geteuid", return_value=os.geteuid() + 1):
            with self.assertRaises(UnsafeJournalPath):
                self.store.append(command_event().payload("r"))
            self.assertEqual(self.store.verify().state, "unreadable")

    def test_updates_and_deletes_are_refused_by_triggers(self) -> None:
        """Rows cannot be updated or deleted without first dropping the triggers."""
        self.fill(2)
        conn = self.raw()
        for statement in ("UPDATE events SET outcome = 'failed'", "DELETE FROM events",
                          "UPDATE meta SET value = 'x'", "DELETE FROM meta"):
            with self.subTest(statement=statement), self.assertRaises(sqlite3.DatabaseError) as raised:
                conn.execute(statement)
            self.assertIn("audit", str(raised.exception))
        self.assertEqual(self.store.verify().state, "verified")

    def test_duplicate_event_ids_are_rejected(self) -> None:
        """Storing the same event twice fails clearly and changes nothing."""
        event = command_event()
        self.assertTrue(self.journal.record(event).ok)
        with self.assertRaises(DuplicateEvent):
            self.store.append(event.payload("r"))
        self.assertEqual(self.store.info().events, 1)

    def test_concurrent_threads_append_safely(self) -> None:
        """Threads with their own connections take turns; numbers stay contiguous."""
        journals = [AuditJournal(SQLiteJournalStore(self.store.directory)) for _ in range(6)]
        shared = AuditJournal(SQLiteJournalStore(self.store.directory))
        results: list[bool] = []

        def work(journal: AuditJournal) -> None:
            """Record 20 events."""
            for _ in range(20):
                results.append(journal.record(command_event()).ok)

        threads = [threading.Thread(target=work, args=(journal,))
                   for journal in journals + [shared, shared]]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(results.count(True), 160)
        report = self.store.verify()
        self.assertEqual((report.state, report.events, report.head_seq), ("verified", 160, 160))

    def test_concurrent_processes_append_safely(self) -> None:
        """Separate processes take turns through SQLite's file locking."""
        code = ("import sys; from pathlib import Path; "
                "from coder_ai.audit import AuditJournal, SQLiteJournalStore, AuditEvent, "
                "Outcome, actor\n"
                "j = AuditJournal(SQLiteJournalStore(Path(sys.argv[1])))\n"
                "for _ in range(25):\n"
                "    r = j.record(AuditEvent('cli.command', Outcome.SUCCEEDED, actor('cli')))\n"
                "    assert r.ok, r\n")
        env = {**os.environ, "PYTHONPATH": SRC}
        processes = [subprocess.Popen([sys.executable, "-c", code, str(self.store.directory)],
                                      env=env) for _ in range(4)]
        self.assertEqual([process.wait(timeout=120) for process in processes], [0] * 4)
        report = self.store.verify()
        self.assertEqual((report.state, report.events), ("verified", 100))

    @unittest.skipUnless(POSIX, "SIGKILL")
    def test_killed_writer_leaves_a_valid_journal(self) -> None:
        """A process killed while appending leaves only complete, chained events."""
        code = ("import sys; from pathlib import Path; "
                "from coder_ai.audit import AuditJournal, SQLiteJournalStore, AuditEvent, "
                "Outcome, actor\n"
                "j = AuditJournal(SQLiteJournalStore(Path(sys.argv[1])))\n"
                "print('ready', flush=True)\n"
                "while True:\n"
                "    j.record(AuditEvent('cli.command', Outcome.SUCCEEDED, actor('cli')))\n")
        process = subprocess.Popen([sys.executable, "-c", code, str(self.store.directory)],
                                   env={**os.environ, "PYTHONPATH": SRC}, stdout=subprocess.PIPE)
        self.assertEqual(process.stdout.readline().strip(), b"ready")
        time.sleep(0.5)
        process.send_signal(signal.SIGKILL)
        process.wait(timeout=30)
        process.stdout.close()
        report = self.store.verify()
        self.assertEqual(report.state, "verified")
        self.assertGreater(report.events, 0)
        self.assertTrue(self.journal.record(command_event()).ok)
        self.assertEqual(self.store.verify().head_seq, report.events + 1)

    def test_failed_transaction_is_rolled_back(self) -> None:
        """An error inside an append leaves no partial row; the next number is unchanged."""
        self.fill(2)
        with mock.patch.object(sqlite_store, "canonical", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                self.store.append(command_event().payload("r"))
        self.fill(1)
        report = self.store.verify()
        self.assertEqual((report.state, report.head_seq), ("verified", 3))

    def test_full_disk_is_reported_and_nothing_is_written(self) -> None:
        """SQLite's 'database or disk is full' becomes a disk_full failure."""
        self.fill(1)
        original = SQLiteJournalStore._open

        def tiny(store, **kwargs):
            """Open the journal with a page limit that is already reached."""
            conn = original(store, **kwargs)
            pages = conn.execute("PRAGMA page_count").fetchone()[0]
            conn.execute(f"PRAGMA max_page_count={pages}")
            return conn

        with mock.patch.object(SQLiteJournalStore, "_open", tiny):
            for _ in range(40):
                result = self.journal.record(AuditEvent(
                    "cli.command", Outcome.SUCCEEDED, actor("cli"),
                    error=ErrorSummary("x", "y" * 150)))
                if not result.ok:
                    break
        self.assertFalse(result.ok)
        self.assertEqual(result.kind, "disk_full")
        self.assertEqual(self.store.verify().state, "verified")

    @unittest.skipUnless(POSIX and os.geteuid() != 0, "POSIX permissions, not root")
    def test_permission_denied_is_reported(self) -> None:
        """A read-only journal cannot be written; the failure says so without paths."""
        self.fill(1)
        os.chmod(self.store.directory, 0o500)
        self.addCleanup(os.chmod, self.store.directory, 0o700)
        os.chmod(self.store.path, 0o400)
        self.addCleanup(os.chmod, self.store.path, 0o600)
        result = self.journal.record(command_event())
        self.assertFalse(result.ok)
        self.assertIn(result.kind, ("permission_denied", "cannot_open"))
        self.assertNotIn(str(self.base), result.problem)

    def test_garbage_file_is_detected_and_never_replaced(self) -> None:
        """A file that is not a database stays untouched; writes and verify fail."""
        self.store.directory.mkdir(mode=0o700)
        self.store.path.write_bytes(b"not a database" * 100)
        os.chmod(self.store.path, 0o600)
        result = self.journal.record(command_event())
        self.assertFalse(result.ok)
        self.assertEqual(result.kind, "corrupt")
        self.assertEqual(self.store.verify().state, "failed")
        self.assertEqual(self.store.path.read_bytes(), b"not a database" * 100)

    def test_damaged_pages_fail_verification(self) -> None:
        """Overwritten bytes inside the database are found by SQLite's integrity check."""
        for _ in range(300):
            self.journal.record(command_event(error=ErrorSummary("x", "y" * 150)))
        self.raw().execute("PRAGMA wal_checkpoint(TRUNCATE)")
        data = bytearray(self.store.path.read_bytes())
        page = 4096
        for offset in range(page * 3 + 100, page * 3 + 2000):
            data[offset] = 0x5A
        self.store.path.write_bytes(bytes(data))
        self.assertEqual(self.store.verify().state, "failed")

    def test_other_sqlite_files_are_not_journals(self) -> None:
        """A database with other tables is refused, not migrated."""
        self.store.directory.mkdir(mode=0o700)
        conn = sqlite3.connect(self.store.path)
        conn.execute("CREATE TABLE other (x)")
        conn.commit()
        conn.close()
        os.chmod(self.store.path, 0o600)
        with self.assertRaises(JournalCorrupt):
            self.store.append(command_event().payload("r"))

    def test_missing_journal_is_unavailable_for_reading(self) -> None:
        """Reading commands do not create a journal."""
        with self.assertRaises(JournalUnavailable) as raised:
            self.store.info()
        self.assertEqual(raised.exception.kind, "missing")
        self.assertEqual(self.store.verify().state, "unreadable")
        self.assertFalse(self.store.path.exists())

    def test_additive_migration_keeps_every_event(self) -> None:
        """A newer schema adds things; stored events and hashes are not rewritten."""
        self.fill(3)
        before = self.raw().execute("SELECT seq, body, hash FROM events").fetchall()

        def version_3(conn: sqlite3.Connection) -> None:
            """Add an index and a table, as a future migration might."""
            conn.execute("CREATE INDEX events_by_time ON events (recorded_at)")
            conn.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY)")

        newer = SQLiteJournalStore(self.store.directory,
                                   {**sqlite_store.MIGRATIONS, 3: version_3})
        AuditJournal(newer).record(command_event())
        conn = self.raw()
        self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 3)
        self.assertEqual(conn.execute("SELECT seq, body, hash FROM events WHERE seq <= 3")
                         .fetchall(), before)
        self.assertEqual(newer.verify().state, "verified")
        with self.assertRaises(JournalUnavailable) as raised:
            self.store.append(command_event().payload("r"))
        self.assertEqual(raised.exception.kind, "newer_format")


class ChainTests(Folder):
    """verify() finds changes in the middle; its limits are documented and tested."""

    def setUp(self) -> None:
        """Record five events."""
        super().setUp()
        self.fill(5)

    def problems(self) -> set[str]:
        """Return the kinds of problem verification finds."""
        report = self.store.verify()
        self.assertEqual(report.state, "failed" if report.problems else "verified")
        return {problem.kind for problem in report.problems}

    def test_intact_chain_verifies(self) -> None:
        """An untouched journal verifies with its head."""
        report = self.store.verify()
        self.assertTrue(report.ok)
        self.assertEqual((report.events, report.head_seq), (5, 5))

    def test_modified_event_is_detected(self) -> None:
        """Changing an event's content breaks its hash."""
        self.tamper("UPDATE events SET body = replace(body, '\"exit_code\":0', "
                    "'\"exit_code\":1') WHERE seq = 3")
        self.assertIn("hash_mismatch", self.problems())

    def test_rehashed_modified_event_breaks_the_chain(self) -> None:
        """Recomputing a changed event's own hash still breaks the next link."""
        body = self.raw().execute("SELECT body FROM events WHERE seq = 3").fetchone()[0]
        changed = body.replace('"exit_code":0', '"exit_code":1')
        self.tamper(f"UPDATE events SET body = '{changed}', hash = '{digest(changed)}' "
                    "WHERE seq = 3")
        self.assertIn("chain_break", self.problems())

    def test_missing_middle_event_is_detected(self) -> None:
        """Deleting an event in the middle leaves a gap and a broken link."""
        self.tamper("DELETE FROM events WHERE seq = 3")
        self.assertTrue({"sequence_gap", "chain_break"} <= self.problems())

    def test_reordered_events_are_detected(self) -> None:
        """Swapping two events' positions is found."""
        rows = dict((seq, (body, prev, value)) for seq, body, prev, value in self.raw().execute(
            "SELECT seq, body, prev_hash, hash FROM events WHERE seq IN (2, 3)"))
        self.tamper("UPDATE events SET seq = 100 WHERE seq = 2",
                    "UPDATE events SET seq = 2 WHERE seq = 3",
                    "UPDATE events SET seq = 3 WHERE seq = 100")
        problems = self.problems()
        self.assertTrue({"sequence_mismatch", "chain_break"} <= problems)
        self.assertTrue(rows)

    def test_wrong_previous_hash_is_detected(self) -> None:
        """A changed previous-hash column is found."""
        self.tamper(f"UPDATE events SET prev_hash = '{'0' * 64}' WHERE seq = 4")
        self.assertIn("chain_break", self.problems())

    def test_wrong_event_hash_is_detected(self) -> None:
        """A changed hash column is found."""
        self.tamper(f"UPDATE events SET hash = '{'1' * 64}' WHERE seq = 2")
        self.assertTrue({"hash_mismatch", "chain_break"} <= self.problems())

    def test_changed_index_columns_are_detected(self) -> None:
        """Indexed columns that disagree with the hashed event are found."""
        self.tamper("UPDATE events SET outcome = 'failed' WHERE seq = 2")
        self.assertIn("column_mismatch", self.problems())

    def test_writes_stop_after_the_newest_event_was_changed(self) -> None:
        """Nothing is chained onto a changed newest event."""
        self.tamper("UPDATE events SET body = body || ' ' WHERE seq = 5")
        result = self.journal.record(command_event())
        self.assertFalse(result.ok)
        self.assertEqual(result.kind, "corrupt")

    def test_deleting_the_newest_events_is_not_detected_by_the_chain(self) -> None:
        """Known limit: removing the tail leaves a valid, shorter chain.

        Only a head noted elsewhere (status or an export) shows the loss.
        """
        noted = self.store.info()
        self.tamper("DELETE FROM events WHERE seq >= 4")
        report = self.store.verify()
        self.assertTrue(report.ok)
        self.assertNotEqual((report.head_seq, report.head_hash), (noted.head_seq, noted.head_hash))

    def test_clock_going_backwards_is_a_warning_only(self) -> None:
        """Order comes from the sequence; an earlier timestamp only warns."""
        with mock.patch.object(sqlite_store, "utc_now", return_value="2000-01-01T00:00:00.000Z"):
            self.fill(1)
        report = self.store.verify()
        self.assertTrue(report.ok)
        self.assertTrue(report.warnings)


class ExportTests(Folder):
    """Exports are verifiable on their own and never overwrite anything."""

    def setUp(self) -> None:
        """Record three events."""
        super().setUp()
        self.fill(3)
        self.target = self.base / "export.jsonl"

    def test_export_verifies_independently(self) -> None:
        """The export holds a header, every event with its hash, and verifies alone."""
        result = self.store.export(self.target)
        lines = self.target.read_text(encoding="utf-8").splitlines()
        header = json.loads(lines[0])
        self.assertEqual(header["format"], "coder-ai-audit-export")
        self.assertEqual((header["events"], header["head_seq"], header["head_hash"]),
                         (3, result.head_seq, result.head_hash))
        self.assertEqual([json.loads(line)["seq"] for line in lines[1:]], [1, 2, 3])
        self.assertEqual(verify_export(self.target).state, "verified")
        if POSIX:
            self.assertEqual(stat.S_IMODE(os.stat(self.target).st_mode), 0o600)

    def test_export_never_overwrites(self) -> None:
        """An existing file or link at the destination is refused and left alone."""
        self.target.write_text("keep", encoding="utf-8")
        with self.assertRaises(sqlite_store.ExportError):
            self.store.export(self.target)
        self.assertEqual(self.target.read_text(encoding="utf-8"), "keep")
        if POSIX:
            link = self.base / "link.jsonl"
            os.symlink(self.base / "missing-target", link)
            with self.assertRaises(sqlite_store.ExportError):
                self.store.export(link)
            self.assertFalse((self.base / "missing-target").exists())

    def test_export_into_the_audit_folder_is_refused(self) -> None:
        """Exports go outside the journal's own folder."""
        with self.assertRaises(sqlite_store.ExportError):
            self.store.export(self.store.directory / "x.jsonl")

    def test_changed_or_shortened_exports_fail(self) -> None:
        """Editing, removing or reordering lines in an export is found."""
        self.store.export(self.target)
        lines = self.target.read_text(encoding="utf-8").splitlines()
        variants = {
            "edited": [lines[0], lines[1].replace('"exit_code"', '"exit_code"'
                                                  ).replace("models", "modelz"), *lines[2:]],
            "shortened": lines[:-1],
            "reordered": [lines[0], lines[2], lines[1], lines[3]],
            "duplicated": [lines[0], lines[1], lines[1], *lines[2:]],
        }
        for name, content in variants.items():
            path = self.base / f"{name}.jsonl"
            path.write_text("\n".join(content) + "\n", encoding="utf-8")
            with self.subTest(name=name):
                self.assertEqual(verify_export(path).state, "failed")
        (self.base / "other.jsonl").write_text("{}\n", encoding="utf-8")
        self.assertEqual(verify_export(self.base / "other.jsonl").state, "unreadable")


class ArchiveTests(Folder):
    """Archiving preserves the old journal and links the new one to it."""

    def test_archive_preserves_and_links(self) -> None:
        """The old journal moves to the archive folder intact; the new one points to it."""
        self.fill(4)
        old = self.store.info()
        report, result = self.journal.archive()
        self.assertTrue(report.ok)
        archived_path = self.store.archive_directory / result.archive_name
        self.assertTrue(archived_path.is_file())
        conn = sqlite3.connect(archived_path)
        self.addCleanup(conn.close)
        self.assertEqual(conn.execute("SELECT count(*) FROM events").fetchone()[0], 4)
        manifest = json.loads((self.store.archive_directory /
                               f"{result.archive_name}.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["previous_verified"], "verified")
        new = self.store.info()
        self.assertNotEqual(new.journal_id, old.journal_id)
        self.assertEqual(new.previous["journal_id"], old.journal_id)
        self.assertEqual((int(new.previous["head_seq"]), new.previous["head_hash"]),
                         (old.head_seq, old.head_hash))
        self.assertEqual(new.previous["verified"], "verified")
        self.assertEqual(self.store.events(limit=1)[0].record["type"], "journal.archived")
        self.assertTrue(self.store.verify().ok)
        self.assertFalse((self.store.directory / sqlite_store.PENDING_FILE).exists())

    def test_damaged_journal_is_archived_as_failed_and_kept(self) -> None:
        """A damaged journal is preserved byte for byte and never called verified."""
        self.store.directory.mkdir(mode=0o700)
        self.store.path.write_bytes(b"garbage" * 50)
        os.chmod(self.store.path, 0o600)
        report, result = self.journal.archive()
        self.assertEqual((report.state, result.previous_verified), ("failed", "failed"))
        archived = self.store.archive_directory / result.archive_name
        self.assertEqual(archived.read_bytes(), b"garbage" * 50)
        self.assertEqual(self.store.info().previous["verified"], "failed")
        self.assertTrue(self.journal.record(command_event()).ok)

    def test_interrupted_archive_is_finished_on_the_next_write(self) -> None:
        """If archiving stops after the move, the next write creates the linked journal."""
        self.fill(2)
        old = self.store.info()
        with mock.patch.object(SQLiteJournalStore, "_create_linked",
                               side_effect=OSError(28, "No space left on device")):
            with self.assertRaises(JournalUnavailable):
                self.store.archive()
        self.assertFalse(self.store.path.exists())
        self.assertTrue((self.store.directory / sqlite_store.PENDING_FILE).exists())
        self.assertTrue(self.journal.record(command_event()).ok)
        new = self.store.info()
        self.assertEqual(new.previous["journal_id"], old.journal_id)
        self.assertFalse((self.store.directory / sqlite_store.PENDING_FILE).exists())

    def test_stale_pending_record_is_cleared_when_nothing_moved(self) -> None:
        """A pending record from an archive that never moved the journal is dropped."""
        self.fill(2)
        old = self.store.info()
        (self.store.directory / sqlite_store.PENDING_FILE).write_text(
            json.dumps({"archive_name": "journal-x.sqlite3"}), encoding="utf-8")
        os.chmod(self.store.directory / sqlite_store.PENDING_FILE, 0o600)
        self.fill(1)
        self.assertEqual(self.store.info().journal_id, old.journal_id)
        self.assertFalse((self.store.directory / sqlite_store.PENDING_FILE).exists())

    def test_nothing_to_archive(self) -> None:
        """Archiving without a journal fails clearly."""
        with self.assertRaises(JournalUnavailable):
            self.journal.archive()


class FailingStore(SQLiteJournalStore):
    """A store whose writes fail while failing is True."""

    failing = False

    def append(self, payload, guard=None):
        """Fail like a full disk, or append normally."""
        if self.failing:
            raise JournalUnavailable("The disk is full.", "disk_full")
        return super().append(payload, guard)


class PolicyTests(unittest.TestCase):
    """Critical events block actions; normal failures warn; nothing fails silently."""

    def setUp(self) -> None:
        """Make a journal on a store that can be made to fail, and collect notices."""
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = FailingStore(Path(self.temp.name) / "audit")
        self.journal = AuditJournal(self.store)
        self.notices = []
        self.journal.add_listener(self.notices.append)

    def test_normal_failure_warns_once_and_continues(self) -> None:
        """A normal event that cannot be stored is reported, not raised."""
        self.store.failing = True
        first = self.journal.record(command_event())
        second = self.journal.record(command_event())
        self.assertFalse(first.ok or second.ok)
        self.assertEqual(first.kind, "disk_full")
        self.assertEqual([notice.level for notice in self.notices], ["warning"])
        status = self.journal.status()
        self.assertEqual((status.available, status.failures, status.blocked), (False, 2, False))

    def test_critical_failure_blocks_the_action(self) -> None:
        """If the intent cannot be stored, the protected action does not run."""
        self.store.failing = True
        ran = []
        with self.assertRaises(AuditUnavailable) as raised:
            with self.journal.critical(config_event()):
                ran.append(True)
        self.assertEqual(ran, [])
        self.assertIn("not performed", str(raised.exception))

    def test_lost_outcome_is_reported_and_blocks_until_resolved(self) -> None:
        """A lost outcome is reported without claiming a rollback; later actions wait.

        A working journal alone does not lift the block: the unresolved action must be
        resolved, which appends a journal.reconciled event and removes nothing.
        """
        with self.journal.critical(config_event()):
            self.store.failing = True
        self.assertEqual(self.notices[-1].level, "error")
        self.assertIn("was carried out", self.notices[-1].message)
        self.assertIn("Nothing was undone", self.notices[-1].message)
        self.assertIn("coder audit resolve", self.notices[-1].message)
        self.assertTrue(self.journal.status().blocked)
        with self.assertRaises(AuditUnavailable):
            self.journal.require(config_event())

        self.store.failing = False
        self.assertTrue(self.journal.record(command_event()).ok)  # A normal event: still blocked.
        self.assertTrue(self.journal.status().blocked)
        with self.assertRaises(AuditUnavailable) as raised:
            with self.journal.critical(config_event()):
                self.fail("A protected action ran while one was unresolved.")
        self.assertIn("no recorded outcome", str(raised.exception))
        pending = self.journal.unresolved()
        self.assertEqual([item.type for item in pending], ["config.changed"])

        self.assertEqual(self.journal.reconcile({pending[0].event_id}), 1)
        with self.journal.critical(config_event()):
            pass
        self.assertFalse(self.journal.status().blocked)
        types = [item.record["type"] for item in reversed(self.store.events(limit=10))]
        self.assertEqual(types, ["config.changed", "journal.recording_failed", "cli.command",
                                 "journal.reconciled", "config.changed", "config.changed"])
        summary = self.store.events(type_="journal.recording_failed")[0].record
        # The lost outcome and the refused intent after it: two critical events not stored.
        self.assertEqual(summary["metadata"]["critical_events"], 2)
        self.assertEqual(summary["metadata"]["lost_type"], "config.changed")
        reconciled = self.store.events(type_="journal.reconciled")[0].record
        self.assertEqual(reconciled["causation_id"], pending[0].event_id)
        self.assertEqual(reconciled["metadata"]["result"], "unknown")
        self.assertTrue(self.store.verify().ok)

    def test_outcome_records_failure_and_cancellation(self) -> None:
        """An exception in the action is recorded as failed and re-raised."""
        with self.assertRaises(OSError):
            with self.journal.critical(config_event()):
                raise OSError("disk /Users/someone/x failed")
        outcome = self.store.events(limit=1)[0].record
        self.assertEqual(outcome["outcome"], "failed")
        self.assertEqual(outcome["error"]["kind"], "OSError")
        self.assertNotIn("/Users/someone", json.dumps(outcome))
        intent = self.store.events(limit=2)[1].record
        self.assertEqual(outcome["causation_id"], intent["event_id"])

        download = AuditEvent("model.download", Outcome.REQUESTED, actor("setup"),
                              resource=Resource(ResourceKind.MODEL, "m:1"))
        with self.assertRaises(KeyboardInterrupt):
            with self.journal.critical(download):
                raise KeyboardInterrupt
        self.assertEqual(self.store.events(limit=1)[0].record["outcome"], "cancelled")

    def test_recording_works_again_after_a_normal_failure(self) -> None:
        """Recovery is announced and the missed events are recorded as a summary."""
        self.store.failing = True
        self.journal.record(command_event())
        self.store.failing = False
        self.assertTrue(self.journal.record(command_event()).ok)
        self.assertTrue(self.journal.status().available)
        self.assertIn("recording again", self.notices[-1].message)
        self.assertEqual(self.store.events(limit=2)[1].record["type"], "journal.recording_failed")

    def test_unexpected_errors_are_failures_not_crashes(self) -> None:
        """A bug in storage becomes a reported failure for normal events."""
        with mock.patch.object(FailingStore, "append", side_effect=RuntimeError("bug")):
            result = self.journal.record(command_event())
            with self.assertRaises(AuditUnavailable):
                self.journal.require(config_event())
        self.assertFalse(result.ok)
        self.assertEqual(result.kind, "internal_error")

    def test_a_broken_listener_does_not_affect_recording(self) -> None:
        """Listener errors are ignored."""
        self.journal.add_listener(lambda notice: 1 / 0)
        self.store.failing = True
        self.assertFalse(self.journal.record(command_event()).ok)

    def test_default_project_and_correlation_are_applied(self) -> None:
        """Events get the process's project and the current correlation ID."""
        from coder_ai.audit import correlation

        self.journal.project_id = "0123456789abcdef"
        with correlation("turn1"):
            self.journal.record(command_event())
        record = self.store.events(limit=1)[0].record
        self.assertEqual((record["project_id"], record["correlation_id"]),
                         ("0123456789abcdef", "turn1"))
        with self.assertRaises(ValueError):
            self.journal.project_id = "/Users/x"


# A child process for the cross-process tests. argv: journal folder, mode.
#   lose:  run a protected action whose outcome cannot be recorded, then exit normally
#   crash: record a protected action's intent, then die before its outcome
#   try:   attempt a protected action; exit 0 if it ran, 3 if refused
#   note:  record a normal event; exit 0 if stored
#   hold:  start a protected action and wait (print 'started') until stdin closes
CHILD = r"""
import os, sys
from pathlib import Path
from coder_ai.audit import (AuditEvent, AuditJournal, AuditUnavailable, Outcome, Resource,
                            ResourceKind, SQLiteJournalStore, actor)
from coder_ai.audit.sqlite_store import JournalUnavailable

class Failing(SQLiteJournalStore):
    '''A store whose writes fail like a full disk while failing is True.'''
    failing = False
    def append(self, payload, guard=None):
        '''Fail, or append normally.'''
        if self.failing:
            raise JournalUnavailable("The disk is full.", "disk_full")
        return super().append(payload, guard)

store = Failing(Path(sys.argv[1]))
journal = AuditJournal(store)
intent = AuditEvent("config.changed", Outcome.REQUESTED, actor("config_editor"),
                    resource=Resource(ResourceKind.CONFIG, "ollama.model"),
                    metadata={"key": "ollama.model", "value": "m:1"})
mode = sys.argv[2]
if mode == "lose":
    with journal.critical(intent):
        store.failing = True
    sys.exit(0 if journal.status().blocked else 1)
if mode == "crash":
    with journal.critical(intent):
        os._exit(9)
if mode == "try":
    try:
        with journal.critical(intent):
            pass
    except AuditUnavailable:
        sys.exit(3)
    sys.exit(0)
if mode == "note":
    sys.exit(0 if journal.record(AuditEvent("cli.command", Outcome.SUCCEEDED,
                                            actor("cli"))).ok else 1)
if mode == "hold":
    with journal.critical(intent):
        print("started", flush=True)
        sys.stdin.read()
"""


class PersistentBlockTests(Folder):
    """An unresolved protected action blocks every process, across restarts (Fix 1)."""

    def child(self, mode: str, **options) -> subprocess.CompletedProcess:
        """Run the child script in a new Python process against this test's journal."""
        return subprocess.run([sys.executable, "-c", CHILD, str(self.store.directory), mode],
                              env={**os.environ, "PYTHONPATH": SRC}, capture_output=True,
                              timeout=120, **options)

    def lose_outcome(self) -> FailingStore:
        """Run a protected action in another journal instance whose outcome is lost."""
        store = FailingStore(self.store.directory)
        journal = AuditJournal(store)
        with journal.critical(config_event()):
            store.failing = True
        self.assertTrue(journal.status().blocked)
        store.failing = False
        return store

    def assert_refused(self, journal: AuditJournal) -> None:
        """Assert that a protected action is refused and does not run."""
        ran = []
        with self.assertRaises(AuditUnavailable):
            with journal.critical(config_event()):
                ran.append(True)
        self.assertEqual(ran, [])

    def test_lost_outcome_in_another_process_blocks_this_one(self) -> None:
        """Process A loses an outcome; process B (this test) is refused."""
        self.assertEqual(self.child("lose").returncode, 0)
        self.assert_refused(self.journal)
        self.assertEqual([item.type for item in self.journal.unresolved()], ["config.changed"])
        self.assertTrue(self.journal.status().blocked)

    def test_lost_outcome_here_blocks_another_process(self) -> None:
        """An independently built journal in this process and a new process are refused."""
        self.lose_outcome()
        self.assert_refused(AuditJournal(SQLiteJournalStore(self.store.directory)))
        self.assertEqual(self.child("try").returncode, 3)

    def test_block_survives_restarts(self) -> None:
        """A process killed during a protected action leaves a block for every later run."""
        self.assertEqual(self.child("crash").returncode, 9)
        for _ in range(2):  # Two fresh processes, one after the other.
            self.assertEqual(self.child("try").returncode, 3)
        self.assert_refused(AuditJournal(SQLiteJournalStore(self.store.directory)))

    def test_normal_events_do_not_lift_the_block(self) -> None:
        """Normal events are still recorded, but the block stays."""
        self.lose_outcome()
        self.assertEqual(self.child("note").returncode, 0)
        self.assertTrue(self.journal.record(command_event()).ok)
        self.assertTrue(self.journal.export(self.base / "copy.jsonl").events > 0)
        self.assertEqual(self.child("try").returncode, 3)
        self.assert_refused(self.journal)

    def test_recovery_keeps_the_failure_until_resolved(self) -> None:
        """Resolving appends a record; the intent and the failure summary stay in the chain."""
        store = self.lose_outcome()
        before = self.store.verify().events
        pending = self.journal.unresolved()
        self.assertEqual(len(pending), 1)
        self.assert_refused(self.journal)
        self.assertEqual(self.journal.reconcile({pending[0].event_id}), 1)
        self.assertEqual(self.journal.unresolved(), ())
        # The intent is still stored, unchanged; nothing was removed.
        records = [item.record for item in reversed(self.store.events(limit=100))]
        self.assertIn(pending[0].event_id, [record["event_id"] for record in records])
        self.assertEqual(records[-1]["type"], "journal.reconciled")
        report = self.store.verify()
        self.assertTrue(report.ok)
        self.assertGreater(report.events, before)
        # Every process may act again, including the one that lost the outcome.
        self.assertEqual(self.child("try").returncode, 0)
        with AuditJournal(store).critical(config_event()):
            pass
        with self.journal.critical(config_event()):
            pass
        self.assertFalse(self.journal.status().blocked)

    def test_only_unresolved_ids_are_reconciled(self) -> None:
        """Resolving an unknown ID records nothing and does not lift the block."""
        self.lose_outcome()
        self.assertEqual(self.journal.reconcile({"00000000-0000-4000-8000-000000000000"}), 0)
        self.assertEqual(len(self.journal.unresolved()), 1)
        self.assertEqual(self.store.events(type_="journal.reconciled"), [])

    def test_concurrent_attempts_cannot_bypass_the_block(self) -> None:
        """Threads (each with its own journal) and processes racing are all refused."""
        self.lose_outcome()
        barrier = threading.Barrier(8)
        ran, refused = [], []

        def attempt() -> None:
            """Wait for the others, then try a protected action."""
            journal = AuditJournal(SQLiteJournalStore(self.store.directory))
            barrier.wait()
            try:
                with journal.critical(config_event()):
                    ran.append(True)
            except AuditUnavailable:
                refused.append(True)

        threads = [threading.Thread(target=attempt) for _ in range(8)]
        processes = [subprocess.Popen([sys.executable, "-c", CHILD, str(self.store.directory),
                                       "try"], env={**os.environ, "PYTHONPATH": SRC})
                     for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        self.assertEqual((len(ran), len(refused)), (0, 8))
        self.assertEqual([process.wait(timeout=120) for process in processes], [3] * 4)

    def test_check_and_write_are_one_transaction(self) -> None:
        """The check runs inside the write transaction: no other writer can slip in between."""
        seen = []
        original = SQLiteJournalStore._unresolved

        def checking(store, conn, meta, running=frozenset()):
            """Record whether the check runs while this connection holds the write lock."""
            seen.append(conn.in_transaction)
            other = sqlite3.connect(store.path, timeout=0, isolation_level=None)
            try:
                with self.assertRaises(sqlite3.OperationalError):
                    other.execute("BEGIN IMMEDIATE")
            finally:
                other.close()
            return original(store, conn, meta, running)

        with mock.patch.object(SQLiteJournalStore, "_unresolved", checking):
            with self.journal.critical(config_event()):
                pass
        self.assertEqual(seen, [True])

    def test_running_action_elsewhere_blocks_until_it_ends(self) -> None:
        """An action still running in another process counts as unresolved (fail closed)."""
        process = subprocess.Popen([sys.executable, "-c", CHILD, str(self.store.directory),
                                    "hold"], env={**os.environ, "PYTHONPATH": SRC},
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        try:
            self.assertEqual(process.stdout.readline().strip(), b"started")
            self.assert_refused(self.journal)
        finally:
            process.stdin.close()
            self.assertEqual(process.wait(timeout=120), 0)
            process.stdout.close()
        with self.journal.critical(config_event()):  # Its outcome is recorded: unblocked.
            pass

    def test_own_running_action_does_not_block_this_process(self) -> None:
        """A protected action started inside another one in the same journal may proceed."""
        with self.journal.critical(config_event()):
            with self.journal.critical(config_event()):
                pass
        self.assertEqual(self.journal.unresolved(), ())

    def test_unreadable_journal_fails_closed(self) -> None:
        """If the block state cannot be read, protected actions are refused."""
        self.fill(1)
        self.store.path.write_bytes(b"not a database" * 100)
        self.assert_refused(self.journal)
        with self.assertRaises(sqlite_store.JournalError):
            self.journal.unresolved()

    @unittest.skipUnless(POSIX, "file permissions")
    def test_unwritable_journal_fails_closed(self) -> None:
        """A journal that cannot be opened refuses protected actions."""
        if os.geteuid() == 0:
            self.skipTest("root ignores file permissions")
        self.fill(1)
        os.chmod(self.store.path, 0)
        self.addCleanup(os.chmod, self.store.path, 0o600)
        with mock.patch.object(SQLiteJournalStore, "_check_file", return_value=True):
            self.assert_refused(AuditJournal(SQLiteJournalStore(self.store.directory)))

    def test_archive_refuses_to_hide_unresolved_actions(self) -> None:
        """Archiving would start a clean journal, so it is refused while actions are open."""
        self.lose_outcome()
        with self.assertRaises(sqlite_store.JournalBlocked):
            self.journal.archive()
        self.assertFalse(self.store.archive_directory.exists()
                         and any(self.store.archive_directory.iterdir()))
        self.assertEqual(len(self.journal.unresolved()), 1)

    def test_older_schema_events_are_still_checked(self) -> None:
        """An intent and outcome stored before schema 2 are matched from the event bodies."""
        old = SQLiteJournalStore(self.store.directory, {1: sqlite_store._create_v1})
        journal = AuditJournal(old)
        with journal.critical(config_event()):  # Resolved: its outcome is stored.
            pass
        lost = config_event()
        journal.require(lost)  # Unresolved: no outcome.
        self.assertEqual(len(self.journal.unresolved()), 1)  # Read before migration.
        self.assert_refused(self.journal)  # Migrates to schema 2, then refuses.
        self.assertEqual([item.event_id for item in self.journal.unresolved()], [lost.event_id])
        self.assertTrue(self.store.verify().ok)
        self.journal.reconcile({lost.event_id})
        with self.journal.critical(config_event()):
            pass
        self.assertTrue(self.store.verify().ok)


# A child process for the archive concurrency tests. argv: journal folder, mode, [count].
#   hold:    hold the journal lock as a writer does, print 'holding', wait until stdin
#            closes, then record one event (a write in progress)
#   lock:    take the exclusive journal lock, print 'locked', then sleep until killed
#   write:   print 'started' after the first event, record count events in total;
#            exit 0 only if every one was stored
#   archive: archive, but stop dead (os._exit) after moving the journal aside
ARCHIVE_CHILD = r"""
import os, sys, time
from pathlib import Path
from coder_ai.audit import AuditEvent, AuditJournal, Outcome, SQLiteJournalStore, actor

store = SQLiteJournalStore(Path(sys.argv[1]))
journal = AuditJournal(store)
mode = sys.argv[2]

event = lambda: AuditEvent("cli.command", Outcome.SUCCEEDED, actor("cli"),  # noqa: E731
                           metadata={"command": "child", "exit_code": 0})

if mode == "hold":
    with store._access(True):
        print("holding", flush=True)
        sys.stdin.read()
        sys.exit(0 if journal.record(event()).ok else 1)
if mode == "lock":
    with store._coordination(exclusive=True, create=True):
        print("locked", flush=True)
        time.sleep(600)
if mode == "write":
    count = int(sys.argv[3])
    ok = journal.record(event()).ok
    print("started", flush=True)
    for _ in range(count - 1):
        ok = journal.record(event()).ok and ok
    sys.exit(0 if ok else 1)
if mode == "archive":
    SQLiteJournalStore._create_linked = lambda self, pending: os._exit(7)
    journal.archive()
"""


class ArchiveConcurrencyTests(Folder):
    """Archiving and journal access are coordinated across processes by one OS lock."""

    def child(self, mode: str, *extra: str, stdin: bool = False) -> subprocess.Popen:
        """Start the archive child script in a new Python process."""
        process = subprocess.Popen(
            [sys.executable, "-c", ARCHIVE_CHILD, str(self.store.directory), mode, *extra],
            env={**os.environ, "PYTHONPATH": SRC}, stdout=subprocess.PIPE,
            stdin=subprocess.PIPE if stdin else subprocess.DEVNULL)
        self.addCleanup(self.stop, process)
        return process

    @staticmethod
    def stop(process: subprocess.Popen) -> None:
        """Make sure a child process has ended and its pipes are closed."""
        if process.poll() is None:
            process.kill()
        process.wait(timeout=60)
        for stream in (process.stdin, process.stdout):
            if stream is not None:
                stream.close()

    def short_timeout(self, seconds: float = 0.3) -> None:
        """Shorten the lock and busy timeout in this process for the rest of the test."""
        patcher = mock.patch.object(sqlite_store, "BUSY_TIMEOUT_SECONDS", seconds)
        patcher.start()
        self.addCleanup(patcher.stop)

    def archived_store(self, name: str) -> SQLiteJournalStore:
        """Return a store for a copy of an archived journal, to verify and read it."""
        folder = Path(tempfile.mkdtemp(dir=self.base)) / "audit"
        folder.mkdir(mode=0o700)
        copy = folder / sqlite_store.JOURNAL_FILE
        copy.write_bytes((self.store.archive_directory / name).read_bytes())
        os.chmod(copy, 0o600)
        return SQLiteJournalStore(folder)

    def assert_untouched(self, before) -> None:
        """Assert the journal is still in place, unchanged in identity, and not archived."""
        self.assertTrue(self.store.path.is_file())
        self.assertEqual(self.store.info().journal_id, before.journal_id)
        self.assertFalse((self.store.directory / sqlite_store.PENDING_FILE).exists())
        self.assertFalse(self.store.archive_directory.exists()
                         and any(self.store.archive_directory.glob("*.sqlite3")))
        self.assertTrue(self.store.verify().ok)

    def test_archive_cannot_move_the_journal_while_a_write_is_in_progress(self) -> None:
        """Process A is writing; process B's archive times out safely and changes nothing."""
        self.fill(2)
        before = self.store.info()
        writer = self.child("hold", stdin=True)
        self.assertEqual(writer.stdout.readline().strip(), b"holding")
        self.short_timeout()
        with self.assertRaises(JournalUnavailable) as raised:
            self.journal.archive()
        self.assertEqual(raised.exception.kind, "locked")
        self.assert_untouched(before)
        writer.stdin.close()
        self.assertEqual(writer.wait(timeout=60), 0)
        report, result = self.journal.archive()
        # The write that was in progress is in the archived journal, which verifies.
        archived = self.archived_store(result.archive_name)
        self.assertEqual((archived.verify().state, archived.verify().events), ("verified", 3))
        self.assertEqual((report.head_seq, result.previous_head_seq), (3, 3))

    def test_archive_waits_for_a_short_write_then_proceeds(self) -> None:
        """Within the time limit, archive waits for the writer instead of failing."""
        self.fill(1)
        writer = self.child("hold", stdin=True)
        self.assertEqual(writer.stdout.readline().strip(), b"holding")
        results = []
        archiver = threading.Thread(target=lambda: results.append(self.journal.archive()))
        archiver.start()
        archiver.join(0.3)
        self.assertTrue(archiver.is_alive())  # Waiting for the writer's lock.
        self.assertTrue(self.store.path.is_file())
        writer.stdin.close()
        archiver.join(60)
        self.assertEqual(writer.wait(timeout=60), 0)
        report, result = results[0]
        self.assertEqual((report.events, result.previous_head_seq), (2, 2))

    def test_writer_during_archive_waits_and_writes_to_the_new_journal(self) -> None:
        """A writer starting mid-archive cannot reach the old file; it lands in the new one."""
        self.fill(2)
        inside, go = threading.Event(), threading.Event()
        original = SQLiteJournalStore._archive_locked

        def paused(store, report):
            """Stop inside the archive's critical section until the test continues."""
            inside.set()
            self.assertTrue(go.wait(60))
            return original(store, report)

        results = []
        with mock.patch.object(SQLiteJournalStore, "_archive_locked", paused):
            archiver = threading.Thread(target=lambda: results.append(self.journal.archive()))
            archiver.start()
            self.assertTrue(inside.wait(60))
            writer = self.child("write", "1")
            self.assertIsNone(writer.poll())
            time.sleep(0.3)
            self.assertIsNone(writer.poll())  # Blocked on the lock, not writing.
            go.set()
            archiver.join(60)
        self.assertEqual(writer.wait(timeout=60), 0)
        report, result = results[0]
        archived = self.archived_store(result.archive_name)
        self.assertEqual(archived.verify().events, 2)
        self.assertEqual(archived.events(type_="cli.command", limit=10)[0].record["metadata"]
                         ["command"], "models")
        commands = [item.record["metadata"]["command"]
                    for item in self.store.events(type_="cli.command", limit=10)]
        self.assertEqual(commands, ["child"])
        self.assertTrue(self.store.verify().ok)
        self.assertEqual(self.store.info().previous["journal_id"], report.journal_id)

    def test_no_event_is_lost_or_duplicated_across_archives(self) -> None:
        """Writers keep appending in three processes while the journal is archived twice."""
        self.fill(1)
        writers = [self.child("write", "40") for _ in range(3)]
        for writer in writers:
            self.assertEqual(writer.stdout.readline().strip(), b"started")
        results = [self.journal.archive()[1] for _ in range(2)]
        self.assertEqual([writer.wait(timeout=120) for writer in writers], [0, 0, 0])
        stores = [self.archived_store(result.archive_name) for result in results] + [self.store]
        ids = []
        for store in stores:
            report = store.verify()
            self.assertEqual(report.state, "verified")
            ids += [item.record["event_id"] for item in store.events(type_="cli.command",
                                                                     limit=1000)
                    if item.record["metadata"]["command"] == "child"]
        self.assertEqual(len(ids), 120)
        self.assertEqual(len(set(ids)), 120)
        # Each manifest's head is exactly the archived file's head, and the links chain.
        for result, store in zip(results, stores):
            self.assertEqual((store.verify().head_seq, store.verify().head_hash),
                             (result.previous_head_seq, result.previous_head_hash))
        self.assertEqual(self.archived_store(results[1].archive_name).info().previous
                         ["journal_id"], results[0].previous_journal_id)
        self.assertEqual(self.store.info().previous["journal_id"], results[1].previous_journal_id)

    def test_concurrent_archives_do_not_corrupt_anything(self) -> None:
        """Four archivers at once: each succeeds in turn or refuses; all journals verify."""
        self.fill(3)
        barrier = threading.Barrier(4)
        done, refused = [], []

        def archive() -> None:
            """Archive with this thread's own store and journal."""
            journal = AuditJournal(SQLiteJournalStore(self.store.directory))
            barrier.wait()
            try:
                done.append(journal.archive()[1])
            except JournalUnavailable as error:
                refused.append(error.kind)

        threads = [threading.Thread(target=archive) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(120)
        self.assertEqual(len(done) + len(refused), 4)
        self.assertGreaterEqual(len(done), 1)
        self.assertTrue(set(refused) <= {"locked"})
        archived_ids = set()
        for result in done:
            store = self.archived_store(result.archive_name)
            self.assertEqual(store.verify().state, "verified")
            archived_ids.add(store.info().journal_id)
        self.assertEqual(len(archived_ids), len(done))
        self.assertIn(self.store.info().previous["journal_id"], archived_ids)
        self.assertTrue(self.store.verify().ok)
        self.assertFalse((self.store.directory / sqlite_store.PENDING_FILE).exists())

    @unittest.skipUnless(POSIX, "SIGKILL")
    def test_killed_lock_holder_leaves_no_permanent_lock(self) -> None:
        """While another process holds the lock, protected actions fail closed; after it is
        killed, the operating system has released the lock and everything works again."""
        self.fill(1)
        holder = self.child("lock")
        self.assertEqual(holder.stdout.readline().strip(), b"locked")
        self.short_timeout()
        result = self.journal.record(command_event())
        self.assertEqual((result.ok, result.kind), (False, "locked"))
        with self.assertRaises(AuditUnavailable):
            with self.journal.critical(config_event()):
                self.fail("A protected action ran without its record.")
        holder.send_signal(signal.SIGKILL)
        holder.wait(timeout=60)
        self.assertTrue(self.journal.record(command_event()).ok)
        with self.journal.critical(config_event()):
            pass
        self.assertTrue(self.journal.archive()[0].ok)

    def test_failed_move_leaves_the_journal_in_place_and_usable(self) -> None:
        """If the journal cannot be moved, it stays where it was and recording continues."""
        self.fill(2)
        before = self.store.info()
        real_rename = os.rename

        def refuse(source, target):
            """Refuse to move the main journal file."""
            if Path(source) == self.store.path:
                raise PermissionError(13, "Permission denied")
            return real_rename(source, target)

        with mock.patch.object(sqlite_store.os, "rename", refuse):
            with self.assertRaises(JournalUnavailable) as raised:
                self.journal.archive()
        self.assertEqual(raised.exception.kind, "permission_denied")
        self.assertTrue(self.store.path.is_file())
        self.assertEqual(self.store.info().journal_id, before.journal_id)
        self.assertFalse((self.store.directory / sqlite_store.PENDING_FILE).exists())
        self.assertTrue(self.journal.record(command_event()).ok)
        self.assertTrue(self.store.verify().ok)
        self.assertEqual(self.journal.archive()[1].previous_journal_id, before.journal_id)

    def test_archive_interrupted_by_a_dying_process_is_finished_by_the_next_write(self) -> None:
        """A process that dies after moving the journal leaves a record the next write uses."""
        self.fill(2)
        before = self.store.info()
        archiver = self.child("archive")
        self.assertEqual(archiver.wait(timeout=60), 7)
        self.assertFalse(self.store.path.exists())
        self.assertTrue((self.store.directory / sqlite_store.PENDING_FILE).exists())
        self.assertTrue(self.journal.record(command_event()).ok)
        info = self.store.info()
        self.assertEqual((info.previous["journal_id"], int(info.previous["head_seq"])),
                         (before.journal_id, before.head_seq))
        self.assertFalse((self.store.directory / sqlite_store.PENDING_FILE).exists())
        name = info.previous["archive"]
        self.assertEqual(self.archived_store(name).verify().events, 2)
        self.assertTrue(self.store.verify().ok)

    def test_lock_file_is_private_and_links_are_refused(self) -> None:
        """The lock file is created 0600; a symbolic link in its place fails closed."""
        self.fill(1)
        if POSIX:
            self.assertEqual(stat.S_IMODE(os.stat(self.store.lock_path).st_mode), 0o600)
        self.store.lock_path.unlink()
        if not POSIX:
            return
        os.symlink(self.base / "elsewhere", self.store.lock_path)
        result = self.journal.record(command_event())
        self.assertEqual((result.ok, result.kind), (False, "unsafe_path"))
        with self.assertRaises(AuditUnavailable):
            self.journal.require(config_event())
        self.assertFalse((self.base / "elsewhere").exists())

    def test_unresolved_actions_still_block_archiving(self) -> None:
        """The refusal is checked under the lock, so it cannot be raced."""
        store = FailingStore(self.store.directory)
        with AuditJournal(store).critical(config_event()):
            store.failing = True
        with self.assertRaises(sqlite_store.JournalBlocked):
            self.journal.archive()
        self.assertTrue(self.store.path.is_file())
        self.assertFalse((self.store.directory / sqlite_store.PENDING_FILE).exists())


if __name__ == "__main__":
    unittest.main()
