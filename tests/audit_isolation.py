"""Keep every test off the user's real audit journal.

Each test module imports this first. It points the default journal folder at a temporary
folder that is removed when the test run ends, so code that records audit events in tests
(CLI commands, the TUI, providers, config and credential changes) never touches
<user data folder>/coder-ai/audit.
"""

import atexit
import shutil
import tempfile
from pathlib import Path

from coder_ai.audit import journal as journal_module
from coder_ai.audit import AuditJournal, SQLiteJournalStore, set_journal

FOLDER = Path(tempfile.mkdtemp(prefix="coder-ai-test-audit-"))
atexit.register(shutil.rmtree, FOLDER, True)


def test_directory() -> Path:
    """Return the temporary folder used instead of the real audit folder."""
    return FOLDER / "audit"


test_directory.__test__ = False  # Not a test, despite its name.
journal_module.default_directory = test_directory
set_journal(AuditJournal(SQLiteJournalStore(test_directory())))


def fresh_journal(folder: Path | None = None) -> AuditJournal:
    """Make a new journal (in folder, or a new temporary one) this process's journal."""
    folder = folder or Path(tempfile.mkdtemp(dir=FOLDER, prefix="journal-"))
    journal = AuditJournal(SQLiteJournalStore(folder / "audit"))
    set_journal(journal)
    return journal
