# ADR-039: Configurable AI reviewer role (Phase 8.1)

- **Status:** Implemented (Phase 8.1), 2026-12-12.
- **Verification:** automated tests (`tests/test_task_ai_review.py`, existing reviewer adapter tests). **Not verified:** live CLI subscriptions; Windows/Linux; Gemini read-only `plan` mode on live agent.
- **Related:** [ADR-008](ARCHITECTURE_DECISIONS.md#adr-008-configurable-roles-for-supervisor-and-reviewer), [ADR-016](ARCHITECTURE_DECISIONS.md#adr-016-independent-verification-and-definition-of-done), [ADR-032](ADR-032-claude-code-cli-adapter.md), [ADR-037](ADR-037-task-router.md), [ADR-036](ADR-036-gemini-cli-adapter.md).

## Decision

1. **Ordering:** AI review runs only after **deterministic verification passes** (`verification_record.status == passed`). Verification failure does not trigger AI review.
2. **Configuration:** `[reviewer]` in `config.toml` (`enabled`, `provider`) and `CODER_AI_REVIEWER_*` environment variables. Provider may be `auto` (route via Phase 7.1 rules) or an explicit CLI id. **Gemini is never auto-routed**; explicit config or CLI flag only, with `reviewer_explicit_unverified` semantics preserved.
3. **Workflow:** `coder plan review TASK`, `coder plan run TASK --review`, or `reviewer.enabled` after a successful verified run. Reuses `ReviewProvider` adapters, egress gate, and `review.requested` / `review.completed` from Phase 6.x. Plan integration adds `task.review.completed` (counts only).
4. **Findings schema:** validated JSON with `id`, `severity`, `category`, `title`, `explanation`, optional `file`, `line`, `evidence`, `remediation`, `confidence`. Legacy `claim` maps to `title`. Findings are stored on `Task.ai_review` as proposals; they never auto-apply or override verification.
5. **Separation:** Reviewers never execute plan tools or modify files. Review failures do not mark verification failed.

## Out of scope

Supervisor (8.2), automatic rework loops, applying findings, retries driven by review output.