# ADR-038: Task failure classification and bounded local retry (Phase 7.2)

- **Status:** Implemented (Phase 7.2), 2026-12-12.
- **Verification:** automated tests (`tests/test_retry.py`). **Not verified:** manual CLI; Windows/Linux.
- **Related:** [ADR-037](ADR-037-task-router.md), [ADR-029](ADR-029-deterministic-task-verification.md), [ADR-011](ARCHITECTURE_DECISIONS.md#adr-011-optional-premium-escalation-with-explicit-permission).

## Decision

1. **Structured failure classification** (`coder_ai.agent.failure`): categories include provider errors, tool errors, timeouts, cancellation, verification failure, policy denial, interrupted execution, invalid plan state, and unknown. Classification uses execution status, tool result statuses, and stop reasons—not brittle message parsing alone.
2. **Bounded automatic retry** (`coder_ai.agent.retry_policy`): up to **`MAX_AUTOMATIC_RETRIES = 2`** additional attempts (documented constant) for **local Ollama execution only**, and only when the failure is marked retryable and **no tool calls ran** in the failed attempt (non-idempotent protection).
3. **No provider or model switching**, no external escalation, no silent fallback (deferred until D-004 premium escalation is approved).
4. **Audit:** `task.failure.classified` and `task.retry.decided` with task id, category, retryable flag, action, attempt, and reason code only.
5. **Integration:** `coder plan run` retries automatically unless `--no-retry`; failure history and retry counters persist on the task record.

## Out of scope

Cross-model escalation (roadmap 7.2 “Controlled Escalation” premium path), supervisor behaviour (8.2), retry triggered by AI review findings.