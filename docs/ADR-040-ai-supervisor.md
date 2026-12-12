# ADR-040: Deterministic AI supervisor (Phase 8.2)

- **Status:** Implemented (Phase 8.2), 2026-12-12.
- **Verification:** automated tests (`tests/test_supervisor.py`). **Not verified:** manual CLI; Windows/Linux.
- **Related:** [ADR-008](ARCHITECTURE_DECISIONS.md#adr-008-configurable-roles-for-supervisor-and-reviewer), [ADR-016](ARCHITECTURE_DECISIONS.md#adr-016-independent-verification-and-definition-of-done), [ADR-039](ADR-039-ai-reviewer-role.md).

## Decision

1. **Structured supervisor** (`coder_ai.supervisor`): evaluates tasks from execution, verification, AI review, and retry records only — **no tool execution**, no LLM subprocess, no egress.
2. **Outcomes:** `accept`, `needs_user`, `halt`, `blocked` with documented reason codes.
3. **Completion gate:** When enabled (`apply_supervisor=True`, default), verification does **not** auto-complete until the supervisor accepts (`may_mark_complete`). Deterministic verification failure never allows completion.
4. **AI review:** Blocking findings (`error`/`critical`) yield `needs_user` without applying proposals.
5. **Audit:** `supervisor.evaluated` (task id, outcome, reason, flags, recommendation count only).

## Out of scope

External/premium supervisor providers, automatic rework task creation, automatic finding application, escalation.