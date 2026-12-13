# ADR-042: Autonomy levels, regression verification, reporting and recovery (Phase 9.1)

- **Status:** Implemented (Phase 9.1), 2026-12-14.
- **Verification:** automated tests on macOS (`tests/test_phase_9_1.py` and full suite). **Not verified:** manual CLI/TUI flows; Windows/Linux.
- **Related:** [ADR-022](ADR-022-policy-engine.md), [ADR-028](ADR-028-task-execution-engine.md), [ADR-029](ADR-029-deterministic-task-verification.md), [ADR-041](ADR-041-multi-task-coordination.md).

## Context

Phase 8 delivered sequential coordination, supervisor gating and AI review proposals. Phase 9.1 adds configurable autonomy for who approves protected tools during task runs, ties verification results to execution runs, structured execution reports, and safer recovery/resumption—without weakening the policy engine or ADR-022 one-call approvals.

## Decisions

1. **Autonomy is approver-side only.** Levels live in `[autonomy]` / `CODER_AI_AUTONOMY_LEVEL`. Default: `approve_each_action`. `suggest_only` blocks `plan run` and `plan coordinate`. `approve_plan` and `policy_bounded` auto-approve **non-destructive** write/command tools only while a task runs under an **approved** plan (context markers). Destructive tools and external egress always need a human decision. Policy rules in code are unchanged ([ADR-022](ADR-022-policy-engine.md) P5).
2. **Regression verification:** `TaskVerification.for_run_id` must match `TaskExecution.run_id` for completion gating. Prior results are kept in `verification_history`. New runs archive the previous record before starting.
3. **Execution reports:** `coder plan report` emits stable JSON (`schema_version` 1) without prompts, credentials, or file bodies.
4. **Recovery:** Interrupted runs remain `EXEC_INTERRUPTED` until `coder plan run --recover`. Advisory per-task file locks prevent concurrent runs. `--recover` is refused when not applicable.
5. **Audit:** `autonomy.changed`, `autonomy.auto_approved`, `task.regression.recorded` (metadata only).

## Deferred

- Standing per-provider/project autonomy grants (see D-004 discussion in architecture decisions).
- Parallel task execution (ADR-041).
- Process isolation (Phase 4.6).