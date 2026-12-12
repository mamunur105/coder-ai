# ADR-025: Safe file writes inside the project workspace (Phase 4.3)

- **Status:** Implemented (Phase 4.3), 2026-12-12, under the owner's authorization to begin Phase 4.3. The behaviour below is the implementation of the roadmap's 4.3 scope (writes inside the workspace, race-safe, approval with a diff preview) on top of [ADR-022](ADR-022-policy-engine.md) and [ADR-003](ARCHITECTURE_DECISIONS.md#adr-003-actions-only-through-the-central-executor). It does not start Phase 4.4.
- **Verification:** automated tests on macOS (`tests/test_file_writes.py`, plus the full suite). **Not verified:** the manual checks in [MANUAL_VERIFICATION_PLAN.md](MANUAL_VERIFICATION_PLAN.md), Windows and Linux.
- **Index:** listed in [ARCHITECTURE_DECISIONS.md](ARCHITECTURE_DECISIONS.md#index). Related: [ADR-022](ADR-022-policy-engine.md), [Architecture R-08](ARCHITECTURE.md#known-architectural-risks-and-findings).

## Context

Before Phase 4.3 every built-in tool was read-only. The policy engine already asked before a write and recorded a protected-run intent, but no shipped tool used that path. The roadmap's acceptance line is: writes only inside the project boundary, and only according to policy.

Phase 4.4 (changesets, snapshots and rollback) is a separate phase and is not part of this work. A write that succeeds cannot yet be reverted by CODER AI.

## Decision

Three tools, registered with the existing built-ins and executed only by `ToolExecutor`:

| Tool | Effect | Permission | Confirmation |
|---|---|---|---|
| `create_file` | Create a new UTF-8 text file. Refuses if the name exists | `write_requires_approval` | Approval, not typed |
| `write_file` | Replace the whole contents of an existing text file | `write_requires_approval`, destructive | Approval, then type `approve` |
| `edit_file` | Replace one exact occurrence of text in an existing text file | `write_requires_approval`, destructive | Approval, then type `approve` |

Rules:

1. **Policy is unchanged.** These tools do not add a bypass. Read-only tools stay allowed. With no approver, a write is denied and the approver is not called. External tools stay denied. One approval is one call, bound to a fingerprint of the exact arguments, including the file hash added below.
2. **The hash is not a model argument.** Before the person is asked, CODER AI reads the current bytes and stores their SHA-256 on the call. The approval fingerprint includes that hash. At publish time the bytes must still match, or the file is left unchanged. `create_file` has no hash; it publishes only if the name is still absent.
3. **The dialog shows a diff.** `write_file` and `edit_file` put a unified diff in the approval impact. `create_file` shows the new text. The impact is truncated for display; the approval still covers the full text, which is capped at 65,536 characters.
4. **Paths.** The path must be relative, with no `..`, no absolute path and no `~`. Each component is opened from the workspace root with `O_NOFOLLOW`. Symlinks are not followed, including ones that point inside the project. Sensitive names and ignored or sensitive parent folders are refused. Missing parent folders are not created. Binary files (a NUL byte, or text that is not UTF-8) are refused.
5. **Publish.** The new bytes are written to a temporary file in the same directory, flushed, then published under `commit_or_abort`. `create_file` uses `os.link`, which fails if the name exists. `write_file` and `edit_file` use `os.replace` after re-checking the hash, and keep the old file's permission bits except setuid, setgid and sticky. The directory is flushed afterwards. Temporary files are removed if publish does not happen.
6. **Timeout.** The executor still cannot kill a worker thread. On timeout it sets an abort flag while holding the publish lock. A publish that has not entered the lock does not enter it. A publish already inside the lock is allowed to finish and is reported as that result, not as a timeout. If the lock cannot be taken within 2 seconds and the handler does not finish within another 2 seconds, the run is `timed_out` and a replace stuck inside the lock may still finish. That residual is the same class of limit as R-07; it is not a path escape.
7. **Audit.** The existing `tool.protected_run` intent is recorded before the handler runs. If that record fails, nothing is written. If the write finishes but the outcome record fails, the intent stays unresolved and later protected actions are blocked until `coder audit resolve`. The journal still does not store paths, contents or the hash.
8. **No delete, no mkdir, no rollback, no Git commit.** Those stay out of this phase.

On a system without `O_NOFOLLOW` (Windows, as shipped by CPython), every write is refused. That is fail-closed until those platforms are verified.

## Consequences

- A model that can call tools can change project text, but only after the person approves that one call, and only inside the checks above.
- `create_file` will not overwrite. `write_file` will not create. An edit that matches zero times or more than once is refused before the dialog.
- A file that changes while the dialog is open is not overwritten. The protected run is recorded as failed.
- Phase 4.4 is still required before an AI change can be reverted exactly.
- Manual checks for 4.1, 4.2 and 4.3, and Windows/Linux verification, stay pending.
