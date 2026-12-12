# ADR-027: Changesets, snapshots and rollback (Phase 4.4)

- **Status:** Accepted and implemented (Phase 4.4), 2026-12-12. Implements ADR-006 rollback via changesets, not Git. Builds on [ADR-025](ADR-025-safe-file-writes.md) and [ADR-022](ADR-022-policy-engine.md).
- **Verification:** automated tests on macOS (`tests/test_changesets.py`, plus the full suite). **Not verified:** manual TUI/CLI checks; Windows and Linux.
- **Index:** [ARCHITECTURE_DECISIONS.md](ARCHITECTURE_DECISIONS.md#index).

## Context

Phase 4.3 writes project text only after approval, with hash binding and safe paths, but left no way to revert a successful AI change. ADR-006 requires rollback through CODER AI's own changesets, not `git revert` or commits.

## Decisions

1. **Storage (outside the project).** Snapshots and manifests live under the user data folder (`changesets/projects/<project_id>/`), like context storage. The journal records only a changeset id and counts, never paths or file contents.
2. **Grouping.** One changeset per audit **correlation id** (one assistant tool turn). Each successful `create_file`, `write_file` or `edit_file` appends one **entry**. Standalone writes with no correlation id get a single-entry changeset.
3. **Snapshot contents.** Before publish, the tool already has the prior bytes for modifies. After a successful publish, an entry stores: relative path, tool name, kind (`create` or `modify`), `before_sha256` and optional before blob, `after_sha256`, and permission mode (0o777 only, same as writes).
4. **Integrity.** Blobs are content-addressed (SHA-256). Before rollback, the store verifies manifests and blobs. Missing or mismatched data refuses rollback (fail closed).
5. **Conflict detection.** Rollback restores only if each file's current bytes still equal that entry's `after_sha256`. If the user changed the file afterwards, that entry is a **conflict**; the whole rollback is refused and nothing is overwritten.
6. **Creates on rollback.** Reverting a create removes the file with the same `O_NOFOLLOW` path rules, only when the file still matches the post-create hash. Directories are not removed.
7. **Modifies on rollback.** Restore prior bytes and mode through the same temp-file + `commit_or_abort` path as writes.
8. **Tools.** `list_changesets` (read-only) and `rollback_changeset` (`write_requires_approval`, destructive, typed confirmation). Rollback uses the policy engine and `tool.protected_run` like other protected tools.
9. **Audit.** `changeset.recorded` (normal) after a stored entry; `changeset.rollback` (critical) for rollback intent/outcomes. Metadata: changeset id, file/entry counts, conflict count only.
10. **Retention.** Snapshots are not deleted automatically. Purge is out of scope.
11. **Not in scope:** Git commits/resets, deleting arbitrary user files except rollback of AI creates, command-output rollback, task engine wiring (5.2).

## Consequences

- Any successful AI file change can be reverted exactly while the file still matches the post-change hash.
- User edits after the AI change block rollback for that changeset until resolved manually.
- If manifest recording fails after a successful write, the file remains changed but rollback may be unavailable; recording uses the same atomic-write pattern as context and fails the tool outcome when persistence cannot complete.