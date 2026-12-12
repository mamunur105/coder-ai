"""The local, append-only audit journal (ADR-021).

The journal records what CODER AI did and what you decided: model calls, tool calls,
approvals, configuration and credential changes, deletions, downloads and security refusals.
It never records prompts, answers, file contents, tool input or output, command arguments,
credentials or absolute paths, and it never leaves this computer.

It is append-only application storage with tamper detection, not tamper-proof storage:
someone with your user rights can still delete or rewrite the whole file.
"""

from coder_ai.audit.events import (
    Action,
    Actor,
    ActorKind,
    Approval,
    AuditEvent,
    Category,
    Channel,
    Decision,
    ErrorSummary,
    Importance,
    Outcome,
    ProviderIdentity,
    Resource,
    ResourceKind,
    Tokens,
    identifier,
    is_provider_id,
    project_ref,
    safe_text,
    without_credentials,
)
from coder_ai.audit.journal import (
    MODEL,
    USER,
    AuditJournal,
    AuditNotice,
    AuditResult,
    AuditUnavailable,
    CriticalAction,
    RecordingStatus,
    actor,
    correlation,
    current_correlation_id,
    default_directory,
    get_journal,
    new_correlation_id,
    set_journal,
)
from coder_ai.audit.sqlite_store import (
    JournalBlocked,
    JournalCorrupt,
    JournalError,
    JournalUnavailable,
    PendingAction,
    SQLiteJournalStore,
    VerifyReport,
    verify_export,
)

__all__ = [
    "MODEL", "USER", "Action", "Actor", "ActorKind", "Approval", "AuditEvent", "AuditJournal",
    "AuditNotice", "AuditResult", "AuditUnavailable", "Category", "Channel", "CriticalAction",
    "Decision", "ErrorSummary", "Importance", "JournalBlocked", "JournalCorrupt",
    "JournalError", "JournalUnavailable", "Outcome", "PendingAction", "ProviderIdentity",
    "RecordingStatus", "Resource", "ResourceKind", "SQLiteJournalStore", "Tokens", "VerifyReport", "actor", "correlation",
    "current_correlation_id", "default_directory", "get_journal", "identifier", "is_provider_id", "new_correlation_id",
    "project_ref",
    "safe_text", "set_journal", "verify_export", "without_credentials",
]
