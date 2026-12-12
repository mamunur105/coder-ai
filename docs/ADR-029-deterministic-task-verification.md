# ADR-029: Deterministic task verification (Phase 5.3)

- **Status:** Implemented (Phase 5.3), 2026-12-12. Complements [ADR-016](ARCHITECTURE_DECISIONS.md#adr-016-independent-verification-and-definition-of-done) and [ADR-028](ADR-028-task-execution-engine.md).
- **Verification:** automated tests on macOS (`tests/test_task_verification.py`, `tests/test_task_execution.py`). **Not verified:** manual TUI; Windows/Linux.
- **Index:** [ARCHITECTURE_DECISIONS.md](ARCHITECTURE_DECISIONS.md#index).

## Context

Phase 5.2 runs one task through tools but does not decide correctness. ADR-016 requires that model success or a finished tool loop is never task completion. Phase 5.3 adds deterministic checks using the same allowlisted command runner as `run_project_command` (ADR-026), without shell or model authority.

## Decisions

1. **Checks from the plan text:** Each task's `verification` field is parsed conservatively. Only allowlisted command ids (`pytest`, `python_version`) are recognized, via explicit tokens, `run:pytest [path]` / `command:python_version`, or a narrow natural-language pattern for running unit tests. Unrecognized text yields status `unavailable`; the task cannot be marked completed without an override.
2. **Runner:** Checks call `plan_command` / `run_planned` in `safe_command.py` directly (no tool executor, no extra approval). Exit code zero is pass; non-zero, timeout, missing executable, or parse failure is fail. Output is capped and not stored on the task record (only command id, exit code, timed_out).
3. **When checks run:** After a successful task execution (`plan run`), verification runs automatically unless `--no-verify`. `plan verify TASK` re-runs checks for an in-progress task with a successful execution. Cancellation aborts a running verification pass.
4. **Completion:** A task becomes `completed` only when verification status is `passed` (CODER AI records completion with source `verification`), or when you use `plan task done` with `--override-verification` and confirm. Overrides are audited as `task.verification_overridden`. Manual `plan task done` without override is refused until verification passes.
5. **Execution success ≠ completion:** A succeeded tool run leaves the task `in_progress` when verification fails, is unavailable, or is not run.
6. **Audit:** `task.verified` (critical): task id, check count, passed count, status. `task.verification_overridden`: task id and note length only. No paths, argv, or command output.

## Consequences

- Plans should name `pytest` or `python_version` in verification steps when auto-completion is desired; vague text may require override after manual checking.
- Independent AI review (8.x) remains separate.
- Phase 5.1 / D-001 unchanged.