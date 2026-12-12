# ADR-041: Multi-task coordination (Phase 8.3)

- **Status:** Implemented (Phase 8.3), 2026-12-12.
- **Verification:** automated tests (`tests/test_coordination.py`). **Not verified:** manual CLI; Windows/Linux.
- **Related:** [ADR-040](ADR-040-ai-supervisor.md), Phase 5.2 execution engine.

## Decision

1. **Sequential coordination only** (`coder plan coordinate`): tasks run in `DependencyGraph.order()` via existing `run_task` (routing, retry, verification, optional review, supervisor).
2. **Skipping:** completed/cancelled tasks skipped; dependencies unmet → blocked; failed prerequisite stops the run and blocks dependents.
3. **No parallel execution** in this phase: `DependencyGraph.levels()` remains informational; parallel work is **deferred** until disjoint-file and changeset isolation guarantees exist.
4. **Audit:** `coordination.started`, `coordination.completed`, `coordination.task_skipped`.
5. **Reporting:** `CoordinationReport` with per-task entries and plan-level summary.

## Deferred

Parallel execution across tasks with overlapping file scopes.