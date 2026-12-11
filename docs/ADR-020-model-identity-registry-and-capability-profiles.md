# ADR-020: Model identity, registry and capability profiles

- **Status:** Accepted and implemented (Phase 3.4), 2026-12-11. Decisions F1–F9 were approved by the project owner on 2026-12-11; this record covers F1–F5 and F8. F6 (TUI switch is session-only), F7 (selection requires a listed, eligible model and confirmation) and F9 (minimal capability set) are recorded under [Consequences](#consequences).
- **Verification:** automated tests (`tests/test_model_registry.py`, `tests/test_model_ui.py`, plus the existing suites) and the available real-Ollama checks (2026-12-11, macOS, Ollama 0.40.18, `qwen2.5-coder:7b`) passed. Not live-tested: actual multi-model switching (only one local model was installed), real cloud-model refusal (covered by tests with recorded metadata), and an interactive check in a real terminal window.
- **Index:** listed in [ARCHITECTURE_DECISIONS.md](ARCHITECTURE_DECISIONS.md#index). Related: [ADR-004](ARCHITECTURE_DECISIONS.md#adr-004-capabilities-are-verified-empirically), [ADR-015](ARCHITECTURE_DECISIONS.md#adr-015-explicit-consent-for-external-data-transfer), [ADR-019](ARCHITECTURE_DECISIONS.md#adr-019-async-streaming-contract-and-cancellation), [D-001](ARCHITECTURE_DECISIONS.md#d-001-non-native-tool-calling-models), [D-002](ARCHITECTURE_DECISIONS.md#d-002-credential-storage).

## Context

Before Phase 3.4 a model existed in four unconnected forms: a plain string (`Settings.model`, `ChatProvider.model`), `ModelEntry(name, build_id)` from `list_models()`, Ollama's rich `ModelInfo` (runtime management), and the tool-call test record keyed by model name only. There was no way to list models with their availability and capabilities through the provider interface, no way to switch models in the terminal UI, and remote Ollama Cloud models set in the configuration or `CODER_AI_MODEL` were used for chat without the consent that ADR-015 requires.

## Decisions

### F1: Ownership

- Provider-neutral model types live in the **provider layer** (`providers/models.py`): `ModelRef`, `ModelDescriptor`, `Availability`, `Support`, `Evidence`, `CapabilityStatus`, `CapabilityProfile` and `resolve_profile`.
- The **model registry** lives in **Core** (`model_registry.py`): discovery, availability, profile resolution, eligibility and the remote-model guard.
- Ollama runtime management (`models/`, `hardware/`, `compatibility/`, `setup/`) is unchanged and stays outside the registry.

*Alternatives:* everything in the provider layer (would put selection policy inside adapters), or in runtime management (would tie the registry to Ollama).

### F2: Model identity

- A model is `ModelRef(provider_id, model_id)`: two fields, never one parsed string.
  - Ollama ids contain `:` and `/` (`hf.co/user/model:tag`, `localhost:5000/m`), and strings such as `llama3` match the provider-id pattern, so a combined `provider:model` string would be ambiguous.
- Model ids are interpreted only within a known provider: in 3.4 always the active one.
- Each adapter normalizes its own ids through `ChatProvider.normalize_model_id`. For Ollama an untagged name means `:latest`; the check looks only at the last path segment, so `localhost:5000/m` becomes `localhost:5000/m:latest`. Core code never normalizes.
- The build identity (`build_id`, the Ollama digest today) is separate from the identity.

### F3: Capability profiles

Each capability is tri-state (`supported`, `unsupported`, `unknown`) and carries its evidence (`provider_api`, `verified_test`, `provider_metadata`, `none`). `resolve_profile` applies one fixed precedence:

1. The provider's API does not support it → `unsupported` (`provider_api`). Nothing else can override this.
2. Native tool calling: only an empirical test of the exact build counts (`verified_test`, ADR-004). Verified → supported; `text_only` or `not_observed` → unsupported; `failed` → unknown.
3. Provider metadata: reported values (`provider_metadata`). Metadata may *restrict*: a model that reports no chat or no tool support is shown as unsupported. It never *enables* behaviour, because `CapabilityStatus.usable` is true only for `provider_api` or `verified_test` evidence.
4. Otherwise → `unknown`. Unknown is never treated as supported.

The profile contains chat, streaming, structured output, native tool calling, vision and thinking, plus the reported maximum context and maximum output tokens (unknown for Ollama). Vision and thinking are informational: nothing in CODER AI depends on them.

The capability gate (`tools/capability.py`) is unchanged and still decides whether project tools run. The profile shows its result; it does not replace it.

### F4: Discovery and caching

- The registry asks only the **active provider** (`describe_models`, `describe_model`). No other provider is created, contacted or given credentials.
- Discovery is live and cached **in memory for the session**; `refresh()` forgets it.
  - A model switch creates a new provider instance, and its registry keeps the cache only if it is the same provider at the same endpoint.
  - Failures are not cached.
- Availability is never written to disk.
- Availability is `available` (listed), `not_installed` (the provider answered without it) or `unknown` (the provider could not be asked, or cannot list models). An unknown result still returns the configured model, with the reason.
- The context window's cached model maximum is keyed by `(provider_id, model_id)`.

### F5: Provider-qualified test results

- `tool-validation.json` moves to **schema version 2**, with records grouped by provider id and then model id: `{"schema_version": 2, "providers": {"ollama": {...}}}`.
- Version 1 files are read as Ollama records, because Ollama was the only provider when they were written. They are rewritten as version 2 on the next save. Nothing is lost.
- `CapabilityGate.known` takes the provider id, and `verify` saves under the provider's own id.
- A result never applies to another provider, model, build or protocol.
- **Downgrade:** an older CODER AI ignores a version 2 file and simply tests the model again.

### F8: Remote models are refused

There is no consent mechanism yet for sending data off this computer (ADR-015, Phase 6.0), so CODER AI refuses remote models:

- **At startup.** `coder` checks the configured model, from the config file or `CODER_AI_MODEL`, before the terminal UI starts, and exits with code 2 if it is remote.
- **Before every model request in the UI.** This covers streaming chat, non-streaming chat, tool turns, planning and the tool-call test, through `ModelRegistry.check_local`. `coder plan` checks the same way.
- **When selecting a model.** `coder models use` and `/model NAME` refuse remote models through `ModelRegistry.eligible`.
- **Remote means the provider positively reports it.**
  - For Ollama, a remote model is one with Ollama's `remote_host` or `remote_model` fields, in `/api/tags` or `/api/show`.
  - A name ending in `cloud` alone proves nothing, so local models with such names are not refused.
  - Ollama versions without these fields predate Ollama Cloud.
- **Locality must be known.**
  - If a provider that can list models cannot be asked, the request is not sent ("Could not confirm …").
  - At startup this is not fatal, because every request checks again.
  - A provider that cannot list models gives no model-level locality and is not refused by this check. Provider-level egress control is Phase 6.0.
- **No metadata requests to remote models.** For a remote model the registry makes no `/api/show` or context-window requests, since even metadata requests might reach the remote service.
- Remote-model consent itself is **not** implemented.

## Consequences

- **F6:** `/model NAME` switches the model for the current terminal session only, and never writes the config file. `coder models use NAME` is the persistent way.
- **F7:** both require a model the active provider lists and does not report as remote, plus confirmation (`--yes` for the CLI; a Yes/No dialog with No focused in the UI). Neither tests the model. `coder setup` remains the full verification workflow.
- **F9:** deferred:
  - multiple, parallel and streamed tool calls;
  - a separate JSON-mode capability;
  - per-model generation options in the config;
  - listing several providers at once;
  - manually configured remote models.
- **Switching models in the UI:**
  - It is refused while chat, streaming, a tool turn, planning or another switch is running, both before and after the dialog.
  - It creates a new provider instance with `create_provider`, so a live instance is never changed.
  - The conversation, saved history and plan are kept. The context window is recomputed.
  - Tools turn off at once and come back only when the new model's exact build passes the existing check. A late result for the previous instance is ignored.
  - Switching provider in the UI is not added.
- **The provider interface gains three optional methods:** `normalize_model_id`, `describe_models` and `describe_model`. Their defaults claim nothing: locality and capabilities stay unknown. `list_models()` still returns `ModelEntry`, and `ModelDescriptor.name` matches it.
- **One extra request per session:** checking locality costs one `/api/tags` request per session (plus after a refresh or a failure).

## Relationship to other decisions

- **ADR-004:** implements the planned key generalization (provider + model + build + protocol). Metadata still never proves a capability.
- **ADR-015:** F8 is a holding position until the consent mechanism exists. It refuses remote models rather than asking.
- **ADR-019:** the streaming contract is unchanged.
  - The guard runs before `context.prepare` inside the streaming worker, so Escape during the check behaves as before the first token, and nothing is saved.
  - A provider without streaming is shown as `streaming: unsupported`, with ADR-019's one-piece path noted; that path is the only fallback.
- **D-001:** unchanged. Text is never parsed into tool calls, and models without native tool calling stay limited to chat and planning.
- **D-002:** unchanged. The registry never reads credentials. Only creating the active provider does, exactly as before. Ollama stays credential-free.
