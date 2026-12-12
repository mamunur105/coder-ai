# ADR-037: Task analysis and provider/model router (Phase 7.1)

- **Status:** Implemented (Phase 7.1), 2026-12-12.
- **Verification:** automated tests (`tests/test_routing.py`). **Not verified:** live multi-model switching; Windows/Linux.
- **Related:** [ADR-017](ARCHITECTURE_DECISIONS.md#adr-017-cost-aware-task-routing), [ADR-020](ADR-020-model-identity-registry-and-capability-profiles.md), [ADR-034](ADR-034-cli-first-external-agents.md), [ADR-036](ADR-036-gemini-cli-adapter.md).

## Decision

1. **Deterministic task analysis** (`coder_ai.routing.analysis`): category, complexity (from plan fields), role (`executor` | `reviewer`), required capability tokens. No LLM classification.
2. **Execution routing** uses the **active** `ChatProvider` and model only (today: Ollama). Validates eligibility via `ModelRegistry` and tool-call capability; **never** picks another provider or model silently.
3. **Review routing** is separate (`ReviewProvider` / CLI ids). Automatic reviewer selection: `claude-code`, then `openai-codex`. **Gemini (`gemini-cli`) is never auto-selected** until live read-only verification is recorded; explicit `coder review --provider gemini-cli` remains allowed with `reviewer_explicit_unverified`.
4. **Audit:** `routing.decided` with task id, category, complexity, role, outcome, reason code, capability count, provider/model/reviewer ids (no task body).
5. **Integration:** `plan run` validates execution routing before tools; `coder plan route TASK` shows analysis plus execution/review decisions.

## Out of scope (Phase 7.2+)

Retries, escalation, automatic model switching, premium routing, UI model picker changes.