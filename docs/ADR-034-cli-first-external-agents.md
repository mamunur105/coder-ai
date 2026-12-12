# ADR-034: CLI-first external agent integration

- **Status:** Accepted, 2026-12-12 (project owner directive via Phase 6.2 replan).
- **Index:** [ARCHITECTURE_DECISIONS.md](ARCHITECTURE_DECISIONS.md#index). Supersedes direct-API scope for Phase 6.2 OpenAI and Phase 6.3 Gemini in [ADR-033](ADR-033-openai-provider.md) (OpenAI REST adapter).
- **Related:** [ADR-012](ARCHITECTURE_DECISIONS.md#adr-012-official-claude-code-cli-integration), [ADR-013](ARCHITECTURE_DECISIONS.md#adr-013-no-credential-extraction-or-unofficial-authentication), [ADR-014](ARCHITECTURE_DECISIONS.md#adr-014-no-automatic-paid-api-fallback), [ADR-030](ADR-030-cloud-egress-gate.md), [ADR-031](ADR-031-claude-code-reviewer-boundary.md), [AGENTS.md](../AGENTS.md).

## Context

Phase 6 originally listed OpenAI and Gemini as API integrations. The project now standardizes on **official CLI agents** for external providers when suitable, matching Phase 6.1 (Claude Code). A short-lived OpenAI REST adapter (ADR-033) was implemented and is **withdrawn** by this decision.

## Decision — AI runtime and integration strategy

1. **Local:** Ollama only as the local LLM runtime (`create_provider()` default `ollama`).
2. **External:** Official CLI agents — OpenAI **Codex CLI**, Anthropic **Claude Code CLI**, Google **Gemini CLI** (future), each with a dedicated adapter.
3. **No direct API adapters** for those providers in the approved roadmap (no `openai` / `gemini` ChatProvider using API keys for ChatGPT/Codex/Gemini). D-002 credential storage remains for any future explicitly approved non-CLI provider only.
4. **Optional CLIs:** Local-first always; missing CLI/login fails safely; no automatic paid fallback ([ADR-014](ARCHITECTURE_DECISIONS.md)).
5. **Per-CLI adapters** under `ReviewProvider` / `coder review`, not unified `ChatProvider` writers.
6. **Security:** Audit, egress gate, policy, bounded subprocess, scrubbed environment, per-CLI permission boundary. **D-003 does not transfer** to other CLIs.

## Consequences

- Roadmap Phase 6.2 = **Codex CLI**; Phase 6.3 = **Gemini CLI**; direct API rows removed.
- [ADR-023](ARCHITECTURE_DECISIONS.md#adr-023-roadmap-placement-of-the-claude-code-cli-adapter) Anthropic API option remains a historical ADR-014 escape hatch only if the owner later approves a separate ADR—not part of Phase 6.2/6.3.
- Permanent agent instructions: [AGENTS.md](../AGENTS.md).

## Verification

- Documented and reflected in roadmap/architecture; implementation per-phase ADRs (e.g. [ADR-035](ADR-035-openai-codex-cli-adapter.md), [ADR-036](ADR-036-gemini-cli-adapter.md)).