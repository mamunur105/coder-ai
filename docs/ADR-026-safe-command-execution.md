# ADR-026: Safe allowlisted command execution (Phase 4.5)

- **Status:** Implemented (Phase 4.5), 2026-12-12. Scope matches the roadmap: no shell, allowlist plus approval, scrubbed environment, process-group kill, output limits. Done when: a hanging command is stopped cleanly.
- **Verification:** automated tests on macOS (`tests/test_command_execution.py`, `tests/test_git_security.py` via shared `bounded_process`, plus the full suite). **Not verified:** manual TUI checks; Windows and Linux.
- **Index:** [ARCHITECTURE_DECISIONS.md](ARCHITECTURE_DECISIONS.md#index). Related: [ADR-022](ADR-022-policy-engine.md), [ADR-025](ADR-025-safe-file-writes.md), `tools/bounded_process.py`, `tools/safe_git.py`.

## Context

Phase 4.1 already classified command tools as `command_requires_approval` and recorded `tool.protected_run`. Before 4.5 no shipped command tool existed, and the generic executor timeout could not kill a worker thread (R-07). Git (Phase 3.0) already ran a fixed argv in a new session with process-group kill; model-chosen commands needed the same properties behind the policy engine.

## Decision

1. **`tools/bounded_process.py`** holds the shared bounded runner (moved out of `safe_git.py`): no shell, new session / process group, stdout/stderr caps, deadline, `SIGKILL` on the group when time is up. `timed_out` and `truncated` are separate.
2. **`tools/safe_command.py`** plans and runs allowlisted commands. The model chooses a **command id** (`pytest`, `python_version`) and optional validated arguments. CODER AI builds argv, resolves executables only under a fixed PATH (`/opt/homebrew/bin`, `/usr/local/bin`, `/usr/bin`, `/bin`), refuses programs inside the project, runs in `workspace.root` with a scrubbed environment and a temporary `HOME`, and never inherits the parent environment.
3. **`run_project_command`** (`tools/builtin/commands.py`) is the shipped tool: `COMMAND_REQUIRES_APPROVAL`, `prepare()` resolves argv before the dialog, `describe()` shows the exact argv and timeout, one approval per call (ADR-022). `ToolTimeout` maps to `STATUS_TIMEOUT` and `tool.protected_run` outcome `timed_out`.
4. **Not in scope:** arbitrary shell lines, `npm`/`make` until explicitly allowlisted, deleting files, Phase 4.4 rollback, containers (4.6).

## Consequences

- A hanging allowlisted command is killed with its process group; the executor still uses a thread, but the heavy work is a subprocess that can be stopped.
- File writes still use the Phase 4.3 commit gate; commands do not need it.
- Expanding automation means adding a new id to the allowlist in code, not a user-editable list.
- **Limits:** only `pytest` and `python_version` today; pytest must exist on the restricted PATH (not a project `.venv` binary). Windows behaviour for process groups is not verified on real hardware.