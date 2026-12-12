# ADR-033: OpenAI API provider (Phase 6.2)

> **Superseded (2026-12-12):** Withdrawn by [ADR-034](ADR-034-cli-first-external-agents.md). Phase 6.2 is implemented as the **OpenAI Codex CLI** reviewer ([ADR-035](ADR-035-openai-codex-cli-adapter.md)); the REST `openai` ChatProvider was removed from the codebase. This record is kept for history.

- **Status:** ~~Implemented~~ **Superseded** — do not implement.
- **Verification:** automated tests on macOS (`tests/test_openai_provider.py`). **Not verified:** live API calls; Windows/Linux.
- **Related:** [ADR-002](ARCHITECTURE_DECISIONS.md#adr-002-local-only-first-cloud-only-with-consent), [ADR-015](ARCHITECTURE_DECISIONS.md#adr-015-explicit-consent-for-external-data-transfer), [ADR-030](ADR-030-cloud-egress-gate.md), [ADR-020](ADR-020-model-identity-registry-and-capability-profiles.md).

## Decision

1. **Provider id:** `openai` in `create_provider()` / `coder provider use openai`.
2. **Credentials:** `CODER_AI_OPENAI_API_KEY` or `coder provider key set openai` (D-002). Never stored in the config file.
3. **Transport:** Official REST API at `https://api.openai.com/v1` (`chat/completions`, `models`).
4. **Non-local:** `ProviderInfo.local is False`; requests use `egress_wrap()` and `AuditedProvider`.
5. **Remote-model guard (ADR-020 F8):** Still applies to **Ollama** remote/cloud models. When the **active provider** is a cloud API, `ModelRegistry.check_local` / `eligible` skip the remote-model refusal; egress consent applies per request.
6. **No automatic switching:** Default provider remains `ollama`. OpenAI is used only when explicitly selected and configured.
7. **No paid fallback:** Unavailability of OpenAI does not route to another paid API (ADR-014).

## Consequences

- Users must set a model id appropriate for OpenAI (`coder models use …`) after switching provider.
- Streaming chat uses the OpenAI SSE stream; tool calls in streams are not supported (same constraint as other providers for streaming).