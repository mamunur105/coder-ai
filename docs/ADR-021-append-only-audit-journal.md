# ADR-021: Append-only audit journal

- **Status:** Accepted and implemented (Phase 3.5), 2026-12-11. Decisions A1–A10 below were approved by the project owner on 2026-12-11.
- **Verification:** automated tests on macOS (`tests/test_audit.py`, `tests/test_audited_provider.py`, `tests/test_audit_integration.py`, plus the existing suites, which all run against a temporary journal). The `coder audit` commands were also run end to end against a journal in a temporary home folder. **Not verified:** real Windows and Linux runs (file ownership, permissions, locking and renames behave differently there; see [Platform limits](#platform-limits)), and an interactive check in a real terminal window.
- **Index:** listed in [ARCHITECTURE_DECISIONS.md](ARCHITECTURE_DECISIONS.md#index). Related: [ADR-003](ARCHITECTURE_DECISIONS.md#adr-003-actions-only-through-the-central-executor), [ADR-015](ARCHITECTURE_DECISIONS.md#adr-015-explicit-consent-for-external-data-transfer), [ADR-019](ARCHITECTURE_DECISIONS.md#adr-019-async-streaming-contract-and-cancellation), [ADR-020](ADR-020-model-identity-registry-and-capability-profiles.md), [D-002](ARCHITECTURE_DECISIONS.md#d-002-credential-storage).

## Context

Before Phase 3.5 CODER AI kept no record of what it did: the log folder was created but never written ([R-09](ARCHITECTURE.md#known-architectural-risks-and-findings)). Later phases (policy engine 4.1, file changes 4.3, commands 4.5, routing 7.1) need a trustworthy trace of model calls, tool actions and user decisions. That trace must not itself become a leak: it must never hold prompts, code or credentials.

## Decisions

| ID | Decision |
|---|---|
| A1 | Storage is SQLite from the Python standard library (`sqlite3`); no new dependency |
| A2 | One journal per user at `user_data_dir()/audit/journal.sqlite3`; each event carries the `project_id` it belongs to |
| A3 | If a normal event cannot be recorded, CODER AI continues, shows a visible warning and reports the journal as unavailable |
| A4 | There is no `--no-audit` option and no other way to switch auditing off |
| A5 | Paths are never stored as absolute or home paths; project-relative paths only where necessary (none are needed today) |
| A6 | Nothing is ever deleted automatically |
| A7 | `coder audit archive`, with explicit confirmation, keeps the old journal and starts a new one linked to the old identity and verified head |
| A8 | One provider-neutral `AuditedProvider` wraps every chat provider |
| A9 | Integrity is a SHA-256 hash chain; no HMAC and no Keychain key |
| A10 | Real Windows and Linux verification is still pending and is documented as such |

### Scope

Only features that already exist are audited. Future work (agent execution, policy, egress, reviewers) is not. The task states you set on a plan exist already and are audited (`task.state_changed`). The category `egress.*` is **reserved** for Phase 6.0; no such events exist. Phase 4.1 added the `policy.*` events and `tool.protected_run` ([ADR-022](ADR-022-policy-engine.md)).

## Storage and format

- **Location:** `user_data_dir()/audit/` (macOS: `~/Library/Application Support/coder-ai/audit/`). Inside: `journal.sqlite3` (plus SQLite's `-wal`/`-shm` side files while it is open), `journal.lock` (an empty file used only for its OS lock; see [Cross-process coordination](#cross-process-coordination-with-archiving)) and `archive/`.
- **Owner-only:** the folders are `0700` and the files `0600`. The journal file is created with `O_CREAT|O_EXCL|O_NOFOLLOW`. Before every open, CODER AI refuses a folder or file that is a symbolic link, not a regular file, owned by another user, or hard-linked (`nlink > 1`), and narrows wider permissions. Side files without a main file are refused rather than adopted.
- **SQLite settings:** WAL mode, `synchronous=FULL`, `busy_timeout=5000`, `trusted_schema=OFF`. One connection per operation, so no connection is shared between threads. Appends use `BEGIN IMMEDIATE`; a locked database is retried for up to 5 seconds. Every connection is opened under the shared journal lock (below).
- **Schema:** `meta` (write-once key/value: `format`, `journal_id`, `created_at`, `created_schema`, and the `previous_*` link after an archive) and `events` (`seq`, `event_id`, `recorded_at`, `type`, `category`, `importance`, `outcome`, `project_id`, `correlation_id`, `body`, `prev_hash`, `hash`, and since schema 2 an indexed `causation_id`). The `body` is the canonical JSON of the whole event; the other columns are copies for filtering and are checked against it during verification. Triggers abort every `UPDATE` and `DELETE` on both tables.
- **Versioning:** `PRAGMA user_version` holds the schema version (2). Migrations are additive only and never rewrite events. Migration 2 (acceptance fix, 2026-12-12) adds the `causation_id` column and its index, and stores in `meta` the first sequence number that has it (`causation_indexed_from_seq`); older rows keep `NULL` there and are matched from their stored body instead. A journal from a newer CODER AI is refused (`newer_format`), never modified. A database that is not a CODER AI journal is refused.

## Event model

Every event is an allowlisted record, validated when it is created and again when it is read:

`schema`, `event_id` (UUID), `run_id` (one per process), `seq`, `recorded_at` (UTC, milliseconds), `type`, `category`, `importance`, `action`, `outcome`, `actor` (`user`, `model` or a named component), optional `resource` (kind + safe reference), `provider` (id + model, and the model's build when the provider already reported it), `approval` (approver, channel, decision), `error` (kind + sanitized message), `tokens`, `duration_ms`, `project_id`, `correlation_id`, `causation_id`, and `metadata` restricted per type (at most 2 KiB).

- **Outcomes:** `requested`, `allowed`, `denied`, `succeeded`, `failed`, `cancelled`, `timed_out`, `refused`.
- **Importance:** `critical`, `normal`, `diagnostic` (see [Failure policy](#failure-policy)).
- **Correlation:** one tool turn shares a `correlation_id` across its model requests and tool calls. An outcome event's `causation_id` points to the event that requested it.

### Catalogue

| Type | Importance | Recorded where | Metadata (allowlist) |
|---|---|---|---|
| `app.started`, `app.stopped` | diagnostic | Terminal UI mount/unmount | `interface` |
| `cli.command` | diagnostic | Every `coder` run | `command`, `subcommand`, `exit_code` (never arguments) |
| `model.invocation` | normal | `AuditedProvider`: `chat`, `stream_chat`, `ask`; setup's inference check | `operation`, `tools`, `structured`, `messages`, `tool_calls`, `finish_reason`; token counts; `provider.build` when known (see [Provider wrapper](#provider-wrapper)) |
| `model.session_switched` | normal | `/model NAME` in the UI | `previous_model` |
| `model.download` | critical | Consented `coder setup` download | — |
| `tool.call` | normal | Central executor (ADR-003) | `permission`, `status`, `truncated` |
| `tool.turn_stopped` | normal | Tool session: cancelled or limit reached | `reason` |
| `approval.requested` | normal | Executor, before asking | `permission`, `destructive` |
| `approval.decided` | critical | Executor, before an approved tool runs | `permission` |
| `policy.allowed` | normal | Executor, policy engine allowed a read-only tool (4.1, ADR-022) | `reason`, `permission`, `policy_version` |
| `policy.decided` | critical | Executor, policy engine asked a person (`deferred`, stored with `require()`) or denied (`denied`) (4.1) | `decision`, `reason`, `permission`, `destructive`, `policy_version` |
| `tool.protected_run` | critical | Executor, intent before an approved protected tool runs, then its outcome (4.1) | `permission`, `destructive` |
| `plan.created` | normal | Planner | `tasks` |
| `plan.decided` | critical | Plan approve/reject, before it is saved | `revision` |
| `task.state_changed` | normal | `plan task start/done/fail/block/unblock/pause/reopen/cancel` and removing a draft task, after the plan is saved | `task` (ID such as `T1`), `action`, `from_status`, `to_status`, `plan_status`, `saved` (never titles, notes or reasons) |
| `plan.deleted` | critical | `PlanStore.clear` | `count` |
| `context.deleted` | critical | Context index/session deletion | `scope`, `count` |
| `config.created` | critical | `write_default_config` (`coder setup` creating the default config file) | `created` (never the path or content) |
| `config.changed` | critical | `coder provider use`, `coder models use`, setup activation | `key` (`provider` or `ollama.model`), `value` |
| `credential.changed` | critical | Credential store save, replace, remove | `backend` (a label; never the key, its length or a hash) |
| `security.refused` | critical | Remote or unconfirmed model refused (ADR-020 F8); unsafe Git repository (ADR-018) | `reason` |
| `git.inspected` | diagnostic | Safe Git status reads | `repository`, `truncated` |
| `journal.verified`, `journal.exported`, `journal.archived`, `journal.recording_failed` | diagnostic / normal / critical / diagnostic | The journal itself | counts, head, previous identity |
| `journal.reconciled` | critical | `coder audit resolve` | `reconciled_type`, `reconciled_seq`, `result` (always `unknown`); `causation_id` names the unresolved intent |

## Privacy

The journal is local only and is never sent anywhere. **It never contains:** API keys, credentials, tokens, passwords, cookies or authorization headers; prompts, answers, source code, diffs or file contents; tool arguments or raw tool results; environment variables; private keys; absolute or home paths; unredacted exception messages.

How this is enforced:

- **Allowlists, not filters.** Each event type declares its metadata keys and their types; anything else is rejected. Enumerated values (scopes, reasons, config keys) must be one of a fixed set.
- **Identifiers are checked.** Tool, model and provider references must match a safe identifier pattern, otherwise they are stored as `invalid-identifier`. A project is referred to only by its `project_id`.
- **Text is sanitized.** The few free-text fields (error messages) pass through the existing secret redaction (`context/privacy.py`), lose control characters, have absolute paths replaced with `[path]` and are truncated to 200 characters. Errors from outside CODER AI keep only their class name.
- **Re-sanitized on display.** `coder audit list` and the TUI pass everything through the existing terminal sanitizer (S11), so a damaged or edited journal cannot inject control sequences.
- **No unkeyed hashes of private data.** Hashing a prompt or key without a secret would allow guessing; nothing private is hashed.
- `project_id` is an identifier for filtering, not a privacy measure: it is derived from the project path and is the same value the context store already uses.

## Failure policy

| Importance | When it cannot be recorded |
|---|---|
| **Critical** | The intent is recorded with `require()` **before** the action. If that fails, the action is **not performed** and the user sees "…so it was not performed". If the action ran but its outcome cannot be recorded, CODER AI says so prominently, never claims a rollback ("Nothing was undone"), and **further critical actions are blocked in every process** until the unresolved action is resolved (see [Cross-process block](#cross-process-block-on-protected-actions)). |
| **Normal** | CODER AI continues, shows a visible warning, and reports the journal as unavailable (`Audit: unavailable` in the TUI status line; a warning on stderr in the CLI). |
| **Diagnostic** | Best effort, but counted. |

- Missed events are counted per process (the block is not; see below). When recording works again, the first write is a `journal.recording_failed` summary (how many events, how many critical, the error kind and the type lost), so `coder audit status` can report gaps from the journal itself.
- A refusal is never turned into permission: if `security.refused` cannot be recorded, the refusal still stands.
- Error kinds are classified (`disk_full`, `permission_denied`, `locked`, `cannot_open`, `corrupt`, `io_error`, `sqlite_error`, `unsafe_path`, `newer_format`, …); SQLite and OS error text is not kept.

### Cross-process block on protected actions

Added by the acceptance fix of 2026-12-12; it replaces the earlier per-process block.

- **State in the journal itself.** A protected action is *unresolved* when its critical intent (outcome `requested`) is stored but no later event names it as `causation_id`. This covers an outcome that could not be written and a process killed during the action. No separate state file exists, so nothing else can get out of step with the journal.
- **Checked atomically.** Every critical `require()` (intents and the approval decisions `approval.decided` and `plan.decided`) checks for unresolved actions **inside the same `BEGIN IMMEDIATE` transaction** that appends it. Two processes cannot both pass the check, and no action can start between the check and the write.
- **Every process, across restarts.** Any process, including a new one after a restart, is refused while an unresolved action exists: "This action was not performed. N earlier protected action(s) have no recorded outcome …". The CLI exits 1 with "Not done:".
- **Fail closed.** If the journal cannot be opened, read or written, the check cannot run and the protected action is refused.
- **Normal events never lift it.** Normal and diagnostic events, and the `journal.recording_failed` summary, are still recorded but do not count as outcomes.
- **Resolving.** Only an appended outcome or `coder audit resolve` lifts the block. The resolve command lists each unresolved action (number, type, time, run), asks the user to check it themselves, and with confirmation (or `--yes`) appends one `journal.reconciled` event per action, outcome `unknown`. Nothing is removed or changed; the original intent, the failure summary and the resolution all stay in the chain and verify.
- **Archive cannot hide it.** `coder audit archive` refuses while actions are unresolved (exit 1). A journal too damaged to check is still archived; its manifest then says `unresolved_actions: unknown`.
- **Running actions elsewhere.** A protected action still running in **another** process (such as a long model download) has no outcome yet. It therefore blocks protected actions in other processes until it ends; the message says it may still be running. A process's own running actions do not block it.
- `coder audit status` shows `Protected: allowed`, or `BLOCKED in every CODER AI process` with the list, or `refused` when the state cannot be read.

## Provider wrapper

`providers/audited.py` defines `AuditedProvider`. It lives in the **provider layer**, not in `audit/`, so the audit package stays independent of providers; this is a deliberate deviation from the file list in the design. `create_provider` and `as_provider` return wrapped providers, so every model request made through the provider interface is recorded.

- The whole `ChatProvider` interface is preserved: metadata methods are delegated explicitly, everything else is forwarded.
- **Streaming contract (ADR-019) unchanged:** events (`TextDelta`, `Usage`, `StreamEnd`, `StreamInterrupted`) are passed through one by one, never buffered, so the answer is reconstructed exactly. `CancelledError` and `GeneratorExit` are never swallowed; closing the stream closes the inner stream (`aclosing`).
- **Exactly one terminal outcome** per invocation: a `requested` event, then one of `succeeded`, `failed`, `cancelled`, `timed_out` or `refused`. A stream closed after `StreamEnd` is a success; closed earlier, it is cancelled.
- No content is recorded: only counts, the finish reason and token usage.
- **Model build (acceptance fix, 2026-12-12).** `provider.build` is recorded only when the provider has already reported the build in this session. The wrapper remembers build identifiers that pass through `list_models()`, `describe_models()`, `describe_model()` and `model_build()`; for Ollama this is the `/api/tags` digest. A newer report replaces the remembered value, and a report without a build removes it. The wrapper never sends an extra request to learn the build and never infers it from the model's name or tag. A value that is not a safe identifier is left out, and a missing build never affects the request. Setup's inference check passes the digest Ollama listed just before. The field stays provider-neutral: `ProviderIdentity` = provider id + model + optional build.

## Hash chain and its limits

- `hash = SHA-256(canonical JSON of the event)` — sorted keys, compact separators, UTF-8, no NaN. Each event contains `prev_hash`; the first event's `prev_hash` is `SHA-256("coder-ai-audit-journal:genesis:<journal_id>")`. Each append re-checks the newest stored hash inside the write transaction.
- `coder audit verify` checks SQLite's `integrity_check`, then every event: sequence gaps, unreadable or invalid events, non-canonical bodies, hash mismatches, chain breaks, duplicate IDs, and mismatches between columns and body. Clock jumps backwards are warnings.

**What the terms mean here:**

| Property | Provided? | How |
|---|---|---|
| Append-only **behaviour** | Yes, for CODER AI itself | The code only inserts; triggers refuse `UPDATE`/`DELETE`; archive moves files, never rewrites them |
| Tamper **detection** (tamper-evident) | Partly | Editing, removing (from the middle), reordering or duplicating events is found by `verify` |
| Tamper **resistance** (tamper-proof) | **No** | Anyone who can write the file as you can drop the triggers, rewrite events and recompute every hash, or delete the file |

Specifically **not detected:** removal of the newest events (truncation), a complete consistent rewrite, deletion or replacement of the whole file, and a journal from another identity put in its place. To detect these, compare the head (`seq` + hash, shown by `status`, `verify` and `export`) with a value noted or exported earlier. A keyed chain (HMAC with a key in the OS store) was considered and rejected (A9): it adds a credential dependency and still does not stop someone with access to the key.

## CLI

| Command | Does | Exit codes |
|---|---|---|
| `coder audit status` (or `coder audit`) | Location (home shown as `~`), journal ID, created, event count, head seq/hash, writable, last verification, missed events (from earlier runs and this run), previous-journal link, interrupted archive | 0, or 2 if unavailable |
| `coder audit verify [--export FILE]` | Verifies the journal (recorded as `journal.verified`) or an exported file | 0 intact, 1 integrity problem, 2 unavailable/unreadable |
| `coder audit list [--limit N] [--type T] [--category C] [--outcome O] [--project ID] [--json]` | Newest first; at most 1000; filters validated against the catalogue; output sanitized | 0, or 2 for an invalid filter or unavailable journal |
| `coder audit export FILE` | JSON Lines: a header (`format`, version, journal ID, head, verification result), then one `{seq, hash, event}` per line, from one consistent snapshot; written `0600` and fsynced | 0, 1 refused, 2 unavailable |
| `coder audit archive [--yes]` | See below | 0 archived, 1 declined or refused (unresolved actions), 2 unavailable |
| `coder audit resolve [--yes]` | Lists protected actions without an outcome; once confirmed, records each as `unknown` (`journal.reconciled`) | 0 resolved or nothing to resolve, 1 declined or not recorded |

Export never overwrites: it refuses an existing path or a symbolic link (`O_EXCL|O_NOFOLLOW`), a destination inside the audit folder, and a missing parent folder; a partial file is removed on failure.

## Cross-process coordination with archiving

Added on 2026-12-12 (final acceptance fix); it replaces the earlier, documented archive race.

- **Root cause.** Archiving renames the journal file. SQLite's locks belong to the file itself, so they move with it and cannot guard the rename. Before this fix, three things could go wrong:
  - a writer in another process that had opened the journal before the rename could commit into the moved (archived) file after its head was recorded;
  - a write between verification and the rename made the recorded head stale;
  - a writer could finish a pending archive at the same moment as the archiver.
- **Mechanism.** One OS advisory lock on the fixed file `audit/journal.lock`. No new dependency: `fcntl.flock` on POSIX, `msvcrt.locking` on Windows. It is a second mechanism next to SQLite's locks because SQLite's locks cannot coordinate a rename, and a process-local mutex cannot reach other processes.
  - Every journal connection, read or write, is opened and closed while holding the lock **shared**, so ordinary reads and writes do not block each other beyond SQLite's own locking.
  - **Archiving holds it exclusive**, and so does finishing an interrupted archive. It holds it for the whole critical section: finish any pending archive, verify, check for unresolved actions, write the manifest and recovery record, checkpoint, rename, create the linked journal.
  - So while the journal is verified and moved, no other process has it open, and no writer can reach the old file afterwards. A writer that arrives during an archive waits, then writes to the new journal.
  - The recorded head is exactly the head of the file archived.
- **Lock order.** The file lock is always taken before any SQLite connection is opened, never while a transaction is open, so the two cannot deadlock. Inside one thread the lock is re-entrant (an archive reads the journal while holding it); upgrading from shared to exclusive is refused as a programming error.
- **Timeout and failure.**
  - Waiting is bounded by the same 5 seconds as SQLite's busy timeout, then the operation fails with kind `locked`. For a normal event this means a warning (the journal is shown as unavailable). For a protected action it means **refusal (fail closed)**. For an archive it means "busy … nothing was done", with nothing changed.
  - A lock file that is a symbolic link, another type, another user's or hard-linked is refused (`unsafe_path`), which also fails closed. It is created `0600` with `O_NOFOLLOW` and never deleted.
- **Stale locks.** The operating system releases the lock when the holding process ends, even if it is killed, so a dead process never leaves a permanent lock (tested with `SIGKILL`).
- **Interrupted archive.** If an archiver dies after writing the recovery record, the next write sees `archive-pending.json`. It takes the exclusive lock and finishes the archive (or clears a record whose move never happened), then writes. Nothing is lost or created twice.

## Archive

`coder audit archive` asks for confirmation (Yes/No; `--yes` skips it, as elsewhere in the CLI; without a terminal it refuses).

The CLI first verifies and checks for unresolved actions to show what will happen. After confirmation, steps 1–4 run under the exclusive journal lock, and verification is repeated there.

1. Verify the journal. A journal that fails verification is archived **as failed** (or `unreadable`), never as verified. While protected actions are unresolved, nothing is archived (exit 1); a journal too damaged to check is archived with `unresolved_actions: unknown` in its manifest.
2. Write a manifest `archive/<name>.json` (the old identity, head seq and hash, verification state) and `archive-pending.json` (same content) — the recovery record.
3. Checkpoint the WAL, switch the journal to `journal_mode=DELETE`, and rename the main file, then any side files, into `archive/` as `journal-<UTC time>-<id>.sqlite3`.
4. Create a new journal whose write-once `meta` holds `previous_journal_id`, `previous_head_seq`, `previous_head_hash`, `previous_verified` and `previous_archive`; then remove `archive-pending.json` and record `journal.archived`.

Nothing is deleted at any step. If the process stops partway, the pending record stays; the next write finishes the archive from it (and `status` reports it). Other CODER AI windows may stay open: their reads and writes wait for the archive (up to 5 seconds) and then use the new journal. If another process keeps the journal busy for longer than that, the archive is refused and nothing changes. The `archive_race` check (a new journal not linked to the archived one) remains as a defence, but the lock now prevents that situation.

## Performance

About 0.8 ms per event on the development Mac (Apple Silicon, SSD) with `synchronous=FULL`, measured within the full test suite. Each model request adds two events and each tool call two to four. Verification and export read the journal once (export twice, from one snapshot).

## Platform limits

- **macOS:** tested (automated suite and the CLI end to end in a temporary home folder).
- **Windows: not verified.** Owner and permission-mode checks are skipped (POSIX only); `O_NOFOLLOW` is unavailable. The journal lock uses `msvcrt.locking`, which has no shared mode, so every holder is exclusive there: readers and writers take turns. None of this has been run on Windows; real verification is pending.
- **Linux: not verified.** The POSIX checks and `flock` apply, but behaviour on network file systems (where SQLite locking and `flock` are unreliable) and with other users' `umask` settings has not been tested.

## Known limitations

- Failure *counts* are per process (the block on protected actions is not: it is read from the journal by every process).
- A protected action still running in another process blocks protected actions elsewhere until it ends (fail closed). If such a process is killed, its action stays unresolved until `coder audit resolve`.
- If an outcome is lost and the journal is then deleted, replaced or rewritten, the block is lost with it. This is the same limit as for all tamper detection here.
- `coder audit resolve` relies on the user to check what actually happened; CODER AI records only that the outcome is unknown.
- Setting a task's priority and adding a requirement are plan edits, not task-state changes, and are not audited.
- The executor does not know which interface asked for approval, so the approval channel is `unknown` there.
- The recorded build is the one the provider last reported in this session. If the model is replaced outside CODER AI after that report, the event can show the earlier build. Requests made before any report record no build.
- Archiving holds the exclusive lock while it verifies the whole journal. If verification takes longer than 5 seconds (a very large journal), other processes' events fail to record during it (normal events warn; protected actions are refused) rather than waiting longer.
- Cross-process coordination relies on OS advisory locks on a local file system; it is not reliable on network file systems.
- Deleting or truncating the journal file is not detectable by the journal itself.

## Consequences

- Every existing model request, tool call, approval, plan decision, deletion, configuration and credential change, security refusal and Git inspection leaves a trace, without content.
- Protected actions (critical events) now depend on the journal being writable: a full disk or locked journal stops them with a clear message instead of running unrecorded.
- Tests never touch the real journal: every test module imports `tests/audit_isolation.py`, which points the journal at a temporary folder.
- Phase 4.1 added `policy.*` and `tool.protected_run` ([ADR-022](ADR-022-policy-engine.md)); the outcome value `deferred` was added for Ask decisions. Phase 6.0 (egress) will add `egress.*`.
