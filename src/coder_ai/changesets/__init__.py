"""AI file changesets and rollback outside the project tree (Phase 4.4, ADR-027)."""

__all__ = [
    "ChangesetError",
    "ChangesetStore",
    "RollbackConflict",
    "changesets_root",
    "record_successful_write",
    "rollback_changeset",
]


def __getattr__(name: str):  # PEP 562 lazy exports break import cycles with tools.builtin.
    if name == "ChangesetError":
        from coder_ai.changesets.store import ChangesetError
        return ChangesetError
    if name == "ChangesetStore":
        from coder_ai.changesets.store import ChangesetStore
        return ChangesetStore
    if name == "changesets_root":
        from coder_ai.changesets.store import changesets_root
        return changesets_root
    if name == "record_successful_write":
        from coder_ai.changesets.record import record_successful_write
        return record_successful_write
    if name == "RollbackConflict":
        from coder_ai.changesets.rollback import RollbackConflict
        return RollbackConflict
    if name == "rollback_changeset":
        from coder_ai.changesets.rollback import rollback_changeset
        return rollback_changeset
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")