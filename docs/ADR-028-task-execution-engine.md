# ADR-028: Task execution engine (Phase 5.2)

- **Status:** Implemented (Phase 5.2), 2026-12-12. Phase 5.1 remains blocked by pending [D-001](ARCHITECTURE_DECISIONS.md#d-001-non-native-tool-calling-models); execution uses **native structured tool calls only** (ADR-003, ADR-004).
- **Verification:** automated tests on macOS (`tests/test_task_execution.py`, full suite). **Not verified:** manual TUI `plan run`; Windows/Linux.
- **Index:** [ARCHITECTURE_DECISIONS.md](ARCHITECTURE_DECISIONS.md#index). Related: [ADR-005](ARCHITECTURE_DECISIONS.md#adr-005-plans-need-user-approval), [ADR-022](ADR-022-policy-engine.md), [ADR-027](ADR-027-changesets-and-rollback.md).

## Context

Phase 2.8 plans and tracks tasks but does not run them. Phase 4 delivered writes, commands, changesets and rollback. Phase 5.2 needs one approved plan task to drive a bounded tool turn through the existing executor, with per-call approvals unchanged.

## Decisions

1. **Scope:** One task runs at a time (`IN_PROGRESS` uniqueness unchanged). Plan must be `approved`. Task must be `ready` or resumed `in_progress` without a stuck `running` execution record.
2. **Capability:** The configured model must pass the native tool-call capability test (`verified`). No structured-action channel (5.1 / D-001).
3. **Prompt:** A fixed execution system prompt plus task fields (objective, acceptance criteria, constraints, verification hint) and context limited primarily to the task's listed files.
4. **Execution path:** `ToolSession` / `ToolExecutor` only; same policy, approvals and protected-run audit as chat tools. When a task run sets an audit correlation, `ToolSession.run_turn` keeps it (chat turns that do not set one still get a fresh correlation id).
5. **Correlation / changeset:** Each run uses audit `correlation_id` `task-{task_id}-{run_id}` (fits audit token limits). All writes in that run share one changeset; manifest stores `plan_id`, `task_id`, `run_id`.
6. **Persistence:** `Task.execution` holds the latest run (`running`, `succeeded`, `failed`, `cancelled`, `interrupted`). A run stuck `running` after restart becomes `interrupted` and blocks further runs until cleared via `coder plan run --recover TASK`.
7. **Task status:** Running sets `in_progress` when starting from `ready`. Auto-completion when verification passes is Phase 5.3 ([ADR-029](ADR-029-deterministic-task-verification.md)).
8. **Audit:** `task.executed` (critical) with task id, tool-call count, changeset id; never paths or model text.
9. **CLI:** `coder plan run TASK` with optional `--recover`. Tool approvals use the same one-call policy with a simple terminal prompt.

## Consequences

- Default `qwen2.5-coder:7b` still cannot run tasks until a tool-capable model is selected.
- Rollback groups AI edits from a task via the shared changeset id.
- Deterministic verification is implemented in Phase 5.3 (ADR-029).