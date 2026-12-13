# Architecture

> Canonical document. Related: [Vision](PROJECT_VISION.md) · [Architecture decisions](ARCHITECTURE_DECISIONS.md) · [Roadmap](ROADMAP.md)
>
> Findings below come from a read-only architecture investigation on 2026-11-29 (after Phase 2.8, commit `4f5c3cd`), verified against source code and Git history, and were updated on 2026-12-01 for the product-direction alignment ([ADR-009 to ADR-017](ARCHITECTURE_DECISIONS.md#index)) and on 2026-12-10 at the end of Phase 3.0 (documentation accuracy and the test environment). Sections marked "planned" describe the target design, not existing code.

## Architecture principles

1. **Provider-neutral core.** Application code (UI, CLI, context, planning, tools, future orchestration) depends only on a provider-neutral interface. Everything provider-specific lives in an adapter: wire formats, tool-call formats, structured output, authentication, context windows, rate limits, error mapping, streaming.
2. **Capabilities are verified, not assumed.** A model's ability (tool calling, structured output, context size) is established by tests or reliable metadata, recorded per model build and shown to the user. Missing information never counts in a model's favour.
3. **One execution path.** Every action goes through a single executor: validate arguments → check policy and permissions → approval if required → run with limits → record. Text written by a model is never parsed into actions.
4. **Enforcement at the execution layer.** Instructions to a model ("only edit project files") are never a security boundary.
5. **Untrusted input is data.** Project files, tool results and provider responses are treated as untrusted and kept separate from system instructions.
6. **Roles, not hard-wired agents.** Planner, coder, tester, debugger, reviewer and supervisor are configurations (prompt + allowed tools + permission ceiling + context scope + provider policy + output schema) run by one engine.
7. **Deterministic verification first.** Tests and static analysis decide correctness before any AI review.
8. **Local-first, cloud-optional.** Local Only is the default mode. Cloud use requires explicit configuration and permission per provider.
9. **Evolve, do not rewrite.** Existing working components are generalized rather than replaced, and the existing test suite stays green.
10. **Cost-aware, local-first routing.** Local models are the primary engine. Premium providers are used only when justified and permitted, and usage is reported as measured or estimated, never invented ([ADR-009](ARCHITECTURE_DECISIONS.md#adr-009-local-first-cost-efficient-model-strategy), [ADR-017](ARCHITECTURE_DECISIONS.md#adr-017-cost-aware-task-routing)).
11. **Authentication stays with its owner.** Official CLI tools keep their own logins. CODER AI launches them; it never reads, stores or reuses their credentials ([ADR-013](ARCHITECTURE_DECISIONS.md#adr-013-no-credential-extraction-or-unofficial-authentication)).
12. **Consent at every boundary.** Data leaves the machine, and paid usage starts, only with explicit user consent ([ADR-014](ARCHITECTURE_DECISIONS.md#adr-014-no-automatic-paid-api-fallback), [ADR-015](ARCHITECTURE_DECISIONS.md#adr-015-explicit-consent-for-external-data-transfer)).

## Implementation status

Legend: **Implemented** = in code with tests · **Partial** = foundation exists, not complete or not used · **Planned** = on the [roadmap](ROADMAP.md), no code yet · **Pending decision** = see [decisions](ARCHITECTURE_DECISIONS.md#pending-decisions).

| Capability | Status | Where / note |
|---|---|---|
| Packaging, `coder` CLI, Textual UI | Implemented | `cli.py`, `ui/app.py` |
| Hardware detection (macOS, Linux, Windows) | Implemented | `hardware/`. Only Apple Silicon tested on real hardware |
| Ollama detection, model inventory | Implemented | `models/` |
| Model compatibility and recommendation | Implemented | `compatibility/` (Ollama models only) |
| Guided setup, consented download, verification, activation | Implemented | `setup/` |
| Tool framework: strict schemas, registry, central executor, turn limits | Implemented | `tools/schema.py`, `tools/executor.py` |
| Read-only project tools | Implemented | `tools/builtin/` |
| Workspace boundary (read) | Implemented | `tools/workspace.py` |
| Tool-calling capability gate (per model build) | Implemented | `tools/capability.py`, `tools/validation_store.py`. Build identity comes from the provider (`model_build`; the Ollama digest today); saved records are keyed by provider + model + build + protocol (store schema version 2, 3.4) |
| Approval dialog (reject by default) | Implemented, **unused** | `ui/approval.py`. No tool needs approval yet |
| Permission levels for write / command / external | Partial | Defined in `tools/permissions.py`, fixed in code, no tool uses them |
| Project context, retrieval, budget, conversation memory, redaction | Implemented | `context/` |
| Planning and task tracking | Implemented (2.8); task **execution** done (5.2, [ADR-028](ADR-028-task-execution-engine.md)) | `agent/` plans and states; `coder plan run TASK` runs one tool-capable task through the executor; manual TUI and Windows/Linux pending |
| Retries | Partial (7.2, [ADR-038](ADR-038-task-retry.md)) | Planner retry; bounded local execution retry before tool calls; no cross-provider retry |
| External supervisor | Partial (placeholder) | Status line shows "Not configured" |
| Logging | Partial | Log folder is created; nothing is written. Actions are recorded in the audit journal instead (3.5) |
| Provider-neutral interface | Implemented (3.1) | `providers/`: `ChatProvider` contract, capabilities, normalized errors; Ollama adapter; provider selection. See [Provider-neutral interface](#provider-neutral-interface) |
| Provider configuration, credentials | Implemented (3.2); automated verification complete (fake credential store); real macOS Keychain verified; real Windows and Linux verification pending | `providers/registry.py` (provider descriptions, selection), `providers/credentials.py` (OS credential store only, D-002), `config/editor.py` (`coder provider use`), secrets rejected in the config file. See [Provider configuration and credentials](#provider-configuration-and-credentials) |
| Streaming and chat cancellation | Done (3.3); verified by automated tests (in-memory HTTP streams) and against a running Ollama server (macOS, Ollama 0.40.18, `qwen2.5-coder:7b`) | `providers/base.py` (`stream_chat`, events), `providers/ollama.py`, `core/ollama_client.py` (`chat_stream`), `ui/app.py` (`stream_answer`). TUI chat only; tool turns and planning do not stream. See [Streaming and cancellation](#streaming-and-cancellation) |
| Model registry, capability profiles, model selection | Done (3.4); verified by automated tests and the available real-Ollama checks (macOS, Ollama 0.40.18, `qwen2.5-coder:7b`); not live-tested: actual multi-model switching (only one local model was installed), real cloud-model refusal (covered by tests with recorded metadata), and an interactive check in a real terminal window | `providers/models.py` (`ModelRef`, `ModelDescriptor`, `CapabilityProfile`), `model_registry.py` (Core: discovery, eligibility, remote-model guard), `coder models list/show/use`, `/model` in the UI. See [ADR-020](ADR-020-model-identity-registry-and-capability-profiles.md) |
| Audit journal | Done (3.5); verified by automated tests on macOS and the `coder audit` commands run end to end in a temporary home folder; real Windows and Linux verification pending | `audit/` (`events.py` catalogue and allowlists, `sqlite_store.py` SQLite storage and hash chain, `journal.py` failure policy), `providers/audited.py` (`AuditedProvider`), `coder audit status/verify/list/export/archive/resolve`, status-line warning in the UI. Acceptance fixes of 2026-12-12: cross-process block on protected actions, task-state and default-config events, model build identity, cross-process archive coordination. See [Audit journal](#audit-journal) and [ADR-021](ADR-021-append-only-audit-journal.md) |
| Policy engine | Done (4.1, [ADR-022](ADR-022-policy-engine.md)); automated tests on macOS; manual checks pending | `policy/engine.py` (code-defined rules: Allow read-only, Ask write/command with typed confirmation when destructive, Ask external tools when egress gate operational (6.0); Deny if gate down, Deny when nobody can approve, Deny on any failure; fixed reason codes; single-use approval bound to a fingerprint of the exact call), `tools/executor.py` (`policy.allowed`, `policy.decided`, `tool.protected_run` events) |
| Prompt-injection hardening | Done (4.2, [ADR-024](ARCHITECTURE_DECISIONS.md#adr-024-untrusted-content-is-data-kept-apart-from-instructions)); automated tests on macOS | `untrusted.py` (rules, data markers with a per-request random boundary, control-token neutralization, safe fences); `context/builder.py` (context as a separate data message), `tools/session.py`, `agent/planner.py`, `tools/results.py`; fixtures in `tests/test_prompt_injection.py` |
| File write/edit tools | Done (4.3, [ADR-025](ADR-025-safe-file-writes.md)); automated tests on macOS; manual checks and Windows/Linux pending | `tools/builtin/writes.py` (`create_file`, `write_file`, `edit_file`): workspace-only, `O_NOFOLLOW` open from the project root, no symlink follow, sensitive and ignored paths refused, atomic publish, one approval per call, typed confirmation for replace and edit. Successful writes are recorded as changesets ([ADR-027](ADR-027-changesets-and-rollback.md)) |
| Rollback | Done (4.4, [ADR-027](ADR-027-changesets-and-rollback.md)); manual checks and Windows/Linux pending | `changesets/` storage; `list_changesets`, `rollback_changeset`. No Git. Refuses when a file changed after the AI write |
| Command execution | Done (4.5, [ADR-026](ADR-026-safe-command-execution.md)); manual checks and Windows/Linux pending | `bounded_process.py`, `safe_command.py`, `builtin/commands.py` (`run_project_command`). Process isolation (4.6) is still optional |
| Actions for models without native tool calling | Pending decision D-001 (5.1) | |
| Task execution | Done (5.2, [ADR-028](ADR-028-task-execution-engine.md)); manual checks and Windows/Linux pending | `agent/runner.py` (`run_task`), `context/manager.py` (`prepare_for_task`), `changesets/context.py` (`TaskScope`), CLI `plan run` |
| Deterministic verification | Done (5.3, [ADR-029](ADR-029-deterministic-task-verification.md)); manual checks and Windows/Linux pending | `agent/verification.py`, `plan run` / `plan verify`, completion gate in `progress.transition` |
| Secure Git invocation (untrusted repository configuration) | Implemented (3.0, task 1) | `tools/safe_git.py`, tests in `tests/test_git_security.py`. See [Git trust boundary](#git-trust-boundary) |
| Documented, reproducible test environment | Implemented (3.0, task 3) | README "Test environment" and `constraints.txt`; verified with Python 3.12 on macOS only (R-12) |
| Cloud egress gate | Done (6.0, [ADR-030](ADR-030-cloud-egress-gate.md)); manual checks pending | `providers/egress_gate.py`, `providers/conformance.py`; non-local providers wrapped in `create_provider` |
| Official CLI adapter: Claude Code (read-only reviewer) | Done (6.1, [ADR-032](ADR-032-claude-code-cli-adapter.md)); automated tests on macOS; manual §6.1/§8.1 pending | `coder review`; `ReviewProvider`; not a `ChatProvider`. Option A prompt-only |
| Official CLI adapter: OpenAI Codex (read-only reviewer) | Done (6.2, [ADR-035](ADR-035-openai-codex-cli-adapter.md)); automated tests; live Codex pending | `coder review --provider openai-codex`; not a `ChatProvider` ([ADR-034](ADR-034-cli-first-external-agents.md)) |
| Official CLI adapter: Gemini (read-only reviewer) | Done (6.3, [ADR-036](ADR-036-gemini-cli-adapter.md)); automated tests; live Gemini pending | `coder review --provider gemini-cli`; not a `ChatProvider` |
| Configurable AI reviewer role | Done (8.1, [ADR-039](ADR-039-ai-reviewer-role.md)); live CLI pending | After verification; `coder plan review`; findings on task record |
| Permanent CLI-first strategy | Documented ([ADR-034](ADR-034-cli-first-external-agents.md), [AGENTS.md](../AGENTS.md)) | Ollama-only local runtime; external via official CLIs; no parallel API-key path for Codex/Claude/Gemini |
| Task analysis and execution routing | Done (7.1, [ADR-037](ADR-037-task-router.md)); automated tests; live multi-model pending | `coder_ai/routing/`; `coder plan route`; validates `plan run` |
| Cost-aware escalation and usage reporting | Planned (7.2+, [ADR-017](ARCHITECTURE_DECISIONS.md#adr-017-cost-aware-task-routing)) | Retries and premium escalation are 7.2 |
| AI supervisor (structured) | Done (8.2, [ADR-040](ADR-040-ai-supervisor.md)); manual pending | Deterministic evaluation; gates completion |
| Multi-task coordination | Done (8.3 sequential, [ADR-041](ADR-041-multi-task-coordination.md)); parallel deferred | `coder plan coordinate` |
| Autonomy levels | Done (9.1, [ADR-042](ADR-042-autonomy-and-end-to-end-reliability.md)); automated tests on macOS; manual TUI pending | `autonomy/`; `coder autonomy`; status in CLI/TUI |
| Regression verification (run-linked) | Done (9.1) | `agent/regression.py`; `for_run_id`, `verification_history` |
| Execution reporting | Done (9.1) | `agent/execution_report.py`; `coder plan report` |
| Crash recovery and task resumption | Done (9.1) | `agent/recovery.py`; locks; `--recover` validation |
| PyPI / Homebrew | Planned (10.x) | |

## Components to preserve and generalize

| Component | Keep | Generalize |
|---|---|---|
| `ToolSpec`, `ToolRegistry`, `ToolExecutor`, `TurnLimits` | Validation, single execution path, limits | Provider-neutral tool definitions (wire format moves into the adapter); configurable policies |
| `Workspace` | Read boundary, symlink and secret rules | Safe writes use the same boundary and add an `O_NOFOLLOW` open (4.3, ADR-025) |
| `CapabilityGate`, `ValidationStore` | Empirical testing, results per build | Key by provider + model + build/version + protocol |
| `context/` | Scan, retrieval, budget, memory, redaction | Context window from the provider interface; untrusted content separated from system instructions |
| `agent/` | Plan schema, validator, dependency graph, approval, replanning | Execution fields on tasks (attempts, assignee, changeset, verification) |
| Approval UI | Reject by default, typed confirmation for destructive actions | Driven by the policy engine; diff previews |
| `hardware/`, `compatibility/`, `models/` | As is | Become the local-provider part of the model registry |

## Provider-neutral interface

Implemented in Phase 3.1 ([ADR-001](ARCHITECTURE_DECISIONS.md#adr-001-provider-independence-through-adapters)). Behaviour-neutral: requests sent to Ollama are the same as before.

**Contract (`providers/base.py`, `ChatProvider`).** Application code (UI, `coder plan`, planner, context window, tool session, tool-call test and capability gate) uses only this interface:

| Member | Responsibility |
|---|---|
| `info` | Identity: id, name, endpoint, and whether it runs on this machine. Never contacts the provider |
| `capabilities` | What the provider's API supports (`ProviderCapabilities`): chat, structured output, native tool calling, streaming, model listing, model identity, context-window information |
| `model` | The configured model |
| `chat(messages, tools=, output_schema=, options=, unload_after=, timeout=)` | One non-streaming request. Returns a `ChatReply` (text, structured tool calls, any tool-call format problem, and the assistant message for the history). Tools or a schema the provider does not support raise `UnsupportedCapability` before anything is sent |
| `stream_chat(messages, model=, options=, timeout=)` | Async generator: the answer as `TextDelta` events, then exactly one `StreamEnd`. No tools or structured output. Providers without streaming answer through their own `chat()` as one piece. See [Streaming and cancellation](#streaming-and-cancellation) |
| `ask(prompt)` | One prompt without history |
| `tool_definitions`, `list_models`, `model_build`, `runtime_context`, `max_context` | Optional. The defaults report "unsupported" or "unknown"; they never pretend a capability exists |

**Normalized errors.** Every failure is a `ProviderError`: `ProviderUnavailable`, `ProviderTimeout`, `ModelNotFound`, `InvalidResponse`, `UnsupportedCapability`, `StreamInterrupted` (a stream stopped before the answer was complete), or the base class for other request failures. Messages keep the original text and never contain credentials. Unrelated programming errors are not converted, so they still surface.

**Three separate layers of capability:**
1. **Provider capabilities:** reported by the adapter (`ProviderCapabilities`).
2. **Model capabilities:** verified by test for the exact model build (`tools/validation.py`, `tools/capability.py`, ADR-004). A provider with native tool calling does not make every model able to use it. States: `verified` (native structured calls), `text_only` (the model writes calls as text), `not_observed`, `failed`, and `unsupported` (the provider has no native tool calling, so nothing is tested or saved).
3. **Application policy:** decided by CODER AI, never by a provider. Tools run only for `verified` models through the central executor (ADR-003). Text is never parsed into tool calls. There is no automatic fallback to another provider (ADR-014).

**Ollama adapter (`providers/ollama.py`).** Owns everything Ollama-specific about model communication:
- the `/api/chat` wire format: tool definitions, `tool_calls` parsing, `format` for structured output, `options` (`temperature`, `num_predict`), `keep_alive`;
- context lengths from `/api/ps` and `/api/show`, and model digests from `/api/tags`;
- the mapping of HTTP errors to provider errors.

It wraps the low-level `core/ollama_client.py`. It streams `/api/chat` (`"stream": true`, NDJSON) and reports `streaming` as supported.

**Deliberately outside the interface:**
- Local model management stays Ollama-specific: detection, inventory, compatibility, consented downloads, setup, `coder doctor` and `coder tools test` (`models/`, `setup/`, `compatibility/`, `hardware/`).
- It uses `OllamaClient` directly. The model registry (3.4, `model_registry.py`) does not replace it: the registry asks the active provider through `describe_models` / `describe_model`, and the Ollama adapter reuses the inventory's parsing for that.

### Streaming and cancellation

Phase 3.3, decided in [ADR-019](ARCHITECTURE_DECISIONS.md#adr-019-async-streaming-contract-and-cancellation). Done: verified by automated tests against in-memory HTTP streams and against a running Ollama server (see [Verification](#streaming-verification)).

**Two paths.** Every existing request stays synchronous: `chat`, `ask`, `OllamaClient.chat_once`, `chat` and `pull`, the tool loop, the tool-call test, planning and setup. Only `ChatProvider.stream_chat` is asynchronous. It is an async generator running on the UI's event loop, with `httpx.AsyncClient` as its transport, so cancelling the task stops it at once, even while waiting for the first token.

**Events (`providers/base.py`).**
- `TextDelta(text)`: the next non-empty piece of the answer.
- `StreamEnd(reply, finish_reason, usage)`: the complete `ChatReply`, the provider's finish reason (Ollama's `done_reason`), and `Usage(prompt_tokens, output_tokens)` when the provider reports counts.
- Rules, enforced by `stream_chat`:
  - zero or more deltas, then exactly one `StreamEnd`, and nothing after it;
  - the deltas joined equal `StreamEnd.reply.content` (otherwise `InvalidResponse`);
  - errors are raised as `ProviderError`s, not sent as events, and a stream that stops early raises `StreamInterrupted`;
  - cancellation is `asyncio.CancelledError`, never turned into an error or a `StreamEnd`.
- There are no tool-call events. Streaming carries no tools and no structured output, and **streaming does not imply native tool calling**: the two are separate capabilities.

**Providers without streaming.** When `capabilities.streaming` is false, `stream_chat` calls the same provider's `chat()` in a worker thread and yields the answer as one delta. No other provider is ever used and there is no paid fallback (ADR-014). Cancelling such a request stops waiting at once, but the worker thread finishes its blocking request in the background; this applies to no current provider, since Ollama streams.

**Ollama (`core/ollama_client.py`, `providers/ollama.py`).**
- `OllamaClient.chat_stream` builds its request body with `_chat_payload`, the same builder `chat_once` uses, plus `"stream": true`.
  - The timeout limits connecting (at most 10 s) and each wait for the next line, not the whole answer.
  - Lines are decoded incrementally, so UTF-8 characters and lines split across network chunks are handled; blank lines are skipped.
  - An HTTP error body is read before the error is raised. Lines that are not JSON objects raise an error that does not include their content.
  - The `AsyncClient` and the response are closed by `async with` when the stream ends, fails, is closed or is cancelled.
- `OllamaProvider._stream_chat` turns each event's `message.content` into a delta. `message.thinking` and `message.tool_calls` are ignored, and text is never parsed into tool calls.
  - An `{"error": ...}` event raises `ProviderError` with the text cleaned of control characters and shortened.
  - A connection or read failure before any text uses the normal error mapping (`ProviderUnavailable`, `ProviderTimeout`). After text has arrived, it raises `StreamInterrupted`, as does a stream that ends without `done: true`.

**TUI (`ui/app.py`).**
- Normal chat with project context runs in `stream_answer`, an async Textual worker (`exclusive=True`, group `chat`). Tool turns (`run_tool_turn`) and `/plan` are unchanged and do not stream.
- Rendering. The conversation log only appends, so `_StreamView` handles the answer in progress:
  - finished lines go to `#conversation`;
  - the unfinished line is shown in a hidden-when-empty `#live-answer` widget, redrawn at most every 50 ms;
  - the model's name and the "generating..." status appear with the first text.
- Sanitization. All streamed text passes `clean_lines` (S11). It removes control characters one by one, so an escape sequence split across chunks is removed too.
- Completion. On `StreamEnd`:
  - the last line is moved into the log;
  - the exchange is saved once with `record_exchange`, with no `await` in between, so it cannot be cut in half;
  - `last_answer` is set, and the prompt is re-enabled.
- Escape (`action_stop_tools`) cancels the worker:
  1. the `CancelledError` propagates through `stream_chat` and `chat_stream`, closing the HTTP response and client;
  2. the partial text stays visible, with a "Stopped" note;
  3. nothing is saved and `last_answer` is unchanged;
  4. the prompt is re-enabled.

  Once `StreamEnd` arrives, Escape no longer stops that answer. Escape still stops tool turns and planning as before.
- Closing the app. `on_unmount` cancels the worker, and Textual cancels all workers on shutdown, so quitting does not wait for a read timeout.
- Errors. `StreamInterrupted` keeps the partial text and shows an "Interrupted" note; nothing is saved. Other errors use the existing "Connection Error" display.

**Partial answers are not persisted.** Text from a stopped or interrupted answer is only displayed. It is never passed to `record_exchange`, so it is not in conversation memory, `last_answer` or later requests. Only an answer that reached `StreamEnd` is saved, and exactly once.

**Client cancellation and server cancellation are separate.** CODER AI controls only the client side: cancelling the task closes the HTTP response and the `AsyncClient`, and no task or worker remains. Whether generation then stops is up to the server. For Ollama this was checked on the real server: after a disconnect its model process stopped generating (see below). Other providers must be checked separately.

<a id="streaming-verification"></a>**Verification.** Automated tests (`tests/test_streaming.py`) use in-memory HTTP streams. The real check ran on macOS with Ollama 0.40.18 and `qwen2.5-coder:7b`, driving the real application code through Textual's headless test driver (not watched in a terminal window):
- Text arrived incrementally; with the model already loaded, the first piece came after about 0.12–0.13 s. The pieces joined always equalled the final reply.
- Escape before the first token and after partial output stopped the answer, and nothing was saved. CODER AI's connection closed at once.
- Ollama's model process stopped generating within about 0.1 s of the disconnect, both before the first token and after partial output. This was read from the runner's read-only `/slots` status endpoint.
- `done_reason` values `stop` and `length` were passed through; `Usage` matched Ollama's `prompt_eval_count` and `eval_count`.
- A missing model returned HTTP 404 with a JSON `{"error": ...}` body before streaming started, mapped to `ModelNotFound`.
- Closing the app mid-answer cancelled the request, with no leftover tasks, open connections or warnings.

Not verified on a real server: an `{"error": ...}` event in the middle of a stream (automated tests only), other operating systems, Ollama versions and models. HTTP failures show httpx's generic message rather than Ollama's error text; non-streaming requests already behave this way.

**Not streamed:** the CLI (no command shows a free-form answer), tool turns, planning, the tool-call test and setup's inference check. The UI without project context (used only in tests) also keeps the non-streaming `ask()` path.

**Selection (`providers/registry.py`).**
- `create_provider(settings)` builds the configured provider without any network access.
- The optional top-level `provider` setting (or `CODER_AI_PROVIDER`) defaults to `ollama`, which is the only provider available.
- Unknown names are configuration errors. Configuration files without the setting keep working.
- A provider that needs an API key gets it from the credential store when it is created; if none is stored, creation fails with `MissingCredential`. See [Provider configuration and credentials](#provider-configuration-and-credentials).

**Adding a provider later:**
1. Implement `ChatProvider` in a new adapter module.
2. Report its capabilities honestly.
3. Map its errors.
4. Add a `ProviderSpec` to the registry, with `requires_api_key` set if it needs a key.

No application module needs to change. Cloud providers additionally need explicit configuration, permission and the egress gate (ADR-002, ADR-015, 6.0), and a shared conformance test suite (6.0). Today there are contract tests (`tests/test_providers.py`) but no reusable conformance suite.

**Transitional detail.**
- `providers.as_provider()` wraps an object with Ollama's client interface (`chat_once`) in the Ollama adapter.
- This keeps existing call sites and test doubles working.
- Application code still only calls `ChatProvider` methods.

**Known remaining couplings:**
- The chat system prompt says the assistant runs "through Ollama".
- The assumed default context window (4096) is Ollama's default.
- Saved tool-test records are keyed by Ollama digest and version.
- User-facing setup hints name `ollama.model`.

## Provider configuration and credentials

Implemented in Phase 3.2 (2026-12-11), following [D-002](ARCHITECTURE_DECISIONS.md#d-002-credential-storage) as decided for this phase.

**Provider descriptions (`providers/registry.py`).**
- Each provider has a `ProviderSpec`: id, display name, local or cloud, whether it needs an API key, and a factory. Specs hold no credentials.
- Ollama: local, no API key, the default. It is the only registered provider.

**Selection.**
- Order: default `ollama`, then the config file's top-level `provider`, then `CODER_AI_PROVIDER`.
- `coder provider use NAME` writes the setting through `config/editor.py`: validated, round-tripped and written atomically, with other lines kept.
- Unknown names are configuration errors. Old config files without `provider` select Ollama.
- The provider changes only through these explicit user actions. There is no automatic switching or fallback (ADR-014).

**Credential store (`providers/credentials.py`).**
- `CredentialStore` saves, reads, replaces and deletes a provider's API key. It uses service `coder-ai`, account `<provider>:api-key`, and only providers whose spec needs a key, so CODER AI never reads another application's entries (ADR-013).
- Backends:
  - Access goes through the optional `keyring` package (`coder-ai[credentials]`).
  - Only an allow-list of OS backends is used: macOS Keychain, Windows Credential Manager, Linux Secret Service (or its libsecret variant).
  - keyring's own backend selection and configuration files are bypassed, so plain-text, encrypted-file, chained or null backends are never used.
  - If no allowed backend is viable, or keyring is not installed, `CredentialStoreUnavailable` explains what to install or unlock. There is no fallback.
- Errors:
  - Store failures are `CredentialStoreError` subclasses (`CredentialStoreUnavailable`, `CredentialStoreLocked`), which are `ProviderConfigurationError`s, so they fit the normalized provider errors.
  - Backend messages are dropped, and the original exception is not kept as the cause or context of the new error. Only the store name and the exception type are reported, so a key cannot leak through an error.
- `Secret` wraps a key value:
  - `repr`, `str` and formatting are redacted;
  - pickling and JSON serialization fail;
  - it is immutable, comparison is constant-time, and `reveal()` is the only way to the value.
- After saving, the key is read back and compared; a mismatch is an error.

**Resolution order (D-002, `CredentialStore.resolve`, used by `create_provider`, `coder provider` and the TUI launch).**
1. Ask the OS credential store. A stored key is always used, even if a variable is also set.
2. Only if the store reports that no key is stored, read the provider's own variable `CODER_AI_<PROVIDER>_API_KEY`. Provider ids are lower-case letters and digits, so every provider has exactly one, distinct variable; there is no generic variable.
3. An unset or empty variable counts as missing. Any other value must pass the same checks as typed keys (no whitespace or control characters, at most 4096 characters) without being trimmed; otherwise a `ProviderConfigurationError` names the variable, never its value.
4. If neither source has a key: `MissingCredential`, naming both ways to provide one.

If the store is unavailable, locked, denies access or fails, that error is raised and the variable is **not** used. Keys from the environment are never written anywhere, and CODER AI removes credential variables from the environments of child processes it starts (`child_environment`: clipboard, hardware probes, `ollama --version`; Git already gets a minimal environment). Ollama consults neither source. `coder provider list` and `key status` show the source (`API key stored` or `API key from CODER_AI_X_API_KEY`), never the value.

**Configuration hygiene.** `config/settings.py` rejects any config key named like a credential (`api_key`, `token`, `secret`, `password`, `credentials`, `access_key`, `private_key`, `bearer`, in any table). It names the key, never the value. `Settings` holds no credential fields.

**User interface.**
- `coder provider [list | use NAME | key set NAME [--stdin] | key remove NAME [--yes] | key status]`.
- Key input:
  - Interactive input uses `getpass` (hidden).
  - Without a terminal, a key is accepted only with `--stdin`.
  - Keys are checked (no spaces or control characters, at most 4096 characters) and never printed.
- The TUI's `/provider` shows the active provider and never reads a key. `coder` (TUI) and `coder plan` stop with exit code 2 if the active provider's key is missing.

**Limitations:**
- No implemented provider uses a key yet; key-using providers are exercised only by test doubles.
- The automated tests use an in-memory fake store. The real macOS Keychain was verified once (see below). Windows Credential Manager and Linux Secret Service have not been tested on real systems.
- Replacing a key is not atomic, and CODER AI does not claim it is. keyring 25.7.0's macOS backend replaces an item by deleting it and then adding the new one (`SecItemDelete`, then `SecItemAdd`); keyring offers no update-in-place call. `save()` therefore works as a recoverable sequence:
  1. Read the current key first. If that fails, nothing is written.
  2. Write the new key and read it back; the read-back must compare equal (constant time).
  3. If writing or reading back fails, read the store again and put the earlier state back: re-save and verify the previous key, or delete an unverified new entry when there was none. If the state is already as before, nothing is written.
  4. Raise the original error class (for example `CredentialStoreLocked`) with one more sentence: unchanged, restored, removed, could not be checked, or could not be restored and may be lost.

  Remaining limits: a crash or kill between the delete and the add still loses the old key, and if the restore itself fails the old key may be lost (the error says so). A true in-place update would need a direct `SecItemUpdate` call, which means bypassing keyring with a custom backend; that changes the D-002 architecture and has not been authorized. Windows (`CredWrite`) and Secret Service (`create_item(..., replace=True)`) overwrite in place according to keyring's code, but neither has been tested on a real system.
- Error classification on macOS. keyring 25.7.0 raises its own errors `from` an internal `api.Error` whose first argument is the macOS result code (OSStatus, Apple's `SecBase.h`). `_translate` reads only that integer, only from errors of keyring's macOS API module, and never their text:
  - −128 (`errSecUserCanceled`, a denied or cancelled prompt) → `CredentialStoreLocked`, now also on delete (keyring wraps every failed delete as `PasswordDeleteError`).
  - −25308 (`errSecInteractionNotAllowed`, a locked Keychain where no prompt can be shown, such as over SSH) → `CredentialStoreLocked`, for read, save and delete.
  - −25300 (`errSecItemNotFound`) → no key: `get()` returns `None` (keyring already does this), and a `delete()` that finds the item already gone returns `False`.
  - −25293 (`errSecAuthFailed`) → stays a generic `CredentialStoreError`. It can mean a wrong password, an access-control or code-signing problem, or a damaged keychain, so calling it "locked" would be a guess.
  - Any other code → generic `CredentialStoreError`. `PermissionError` → `CredentialStoreLocked`, as before.

  Messages name the error class and OSStatus, never the backend text. The environment-variable fallback is refused for every store error. These mappings are tested with simulated errors, including keyring's real macOS backend class with its Security calls replaced; they have not been reproduced on a real locked Keychain or denial. They depend on keyring's `raise ... from` chain; if a later keyring version drops it, the errors fall back to the previous, coarser classification, never to the environment.
- Environment variables are weaker than the OS store: depending on the operating system and how CODER AI is started, other processes of the same user (and administrators) may be able to read them.
- A key revealed to a provider is an ordinary Python string in memory while it is used.
- Per-request consent for sending data to a cloud provider is not part of 3.2 (ADR-015, 6.0).

<a id="credential-store-verification"></a>**Verification against the real macOS Keychain (2026-12-11).** Authorized by the project owner and run on macOS 27.2.1 (build 26B131), Python 3.12.16, keyring 25.7.0, backend `keyring.backends.macOS.Keyring`, from the logged-in desktop session.

Method:
- No shipped provider uses a key, so a temporary test-only provider (`zzverifya23d0389`) was registered in memory only.
- Exactly one item was used: service `coder-ai`, account `zzverifya23d0389:api-key`, with random test values.
- A two-layer guard, around the backend and around keyring's macOS API functions, refused any other service or account before macOS was called.
- The run was set to stop if the item already existed, and it did not exist.

Real Keychain results (23 reads, 5 deletes, 3 saves, all on that one account; no permission prompts):
- `system_backend()` selected `keyring.backends.macOS.Keyring`, and `status()` reported the store available without reading an item.
- A missing key: `get()` returned `None` and `has()` returned `False`.
- `save()` reported a new item, and its read-back passed. Reading back compared equal, and `Secret`'s `repr`, `str` and formatting stayed redacted.
- A second `save()` reported a replacement and returned the new value.
- The item's metadata (`security find-generic-password` for that exact service and account, without showing the value) was one generic password in the login keychain, not iCloud-synced.
- Environment fallback: with no item stored, `resolve()` used `CODER_AI_ZZVERIFYA23D0389_API_KEY`. With an item stored, the Keychain value won and the variable was ignored.
- `delete()` returned `True`, then `get()` returned `None`, then a second `delete()` returned `False`, and `security` found no item.
- CLI: `coder provider key status`, `key set --stdin`, `provider list` and `key remove --yes` gave the expected exit codes and messages, and wrote no config.
- Cleanup: the item was confirmed absent afterwards. No other Keychain item was read, listed or changed.
- Secret-leak audit: the test values and their SHA-256 hashes appeared nowhere in captured output, exception messages or chains, the guard log, the temporary config, `~/Library/Application Support/coder-ai`, `~/Library/Logs/coder-ai`, the scratch files or the repository. No keyring file backend was created.

Simulated, not real macOS failures:
- Store errors were raised by the guard before macOS was called. `KeyringLocked` and `PermissionError` became `CredentialStoreLocked`, and `KeyringError` and `PasswordSetError` became `CredentialStoreError`, each with no cause chain. The set variable was not used.
- With keyring hidden, `CredentialStoreUnavailable` was raised and the variable was not used; no Keychain call was made.

Not verified: a locked Keychain, a real permission denial (the deliberate-Deny test was excluded), Windows Credential Manager, and Linux Secret Service. The later replacement rollback and OSStatus classification (see Limitations above) were added after this run and are covered by automated tests only; the real run was not repeated.

## Audit journal

Implemented in Phase 3.5; the full record is [ADR-021](ADR-021-append-only-audit-journal.md).

- **Where:** one journal per user, `user_data_dir()/audit/journal.sqlite3` (SQLite, standard library), owner-only, with archived journals in `audit/archive/`. Every event carries the `project_id` it belongs to.
- **What:** an allowlisted event per model request (through `AuditedProvider`, which `create_provider` and `as_provider` return; with the model build when the provider already reported it), tool call, approval, plan decision, task-state change you make, context or plan deletion, creation of the default config file, configuration and credential change, security refusal, Git inspection, CLI command and UI start/stop. Never prompts, answers, code, tool input or output, credentials or absolute paths.
- **Layering:** `audit/` depends on nothing in the provider layer; the provider wrapper lives in `providers/audited.py`. Choke points call `audit.get_journal()`; tests replace it with a temporary journal (`tests/audit_isolation.py`).
- **Failure policy:** *critical* events (approvals, plan decisions, deletions, configuration, credentials, downloads, refusals) are recorded before the action, and the action does not run if that fails; a protected action left without an outcome (lost write or killed process) blocks critical actions in **every** process, across restarts, until `coder audit resolve` records its outcome as unknown. The check is read from the journal in the same transaction as the write, and fails closed if the journal cannot be read. *Normal* events warn and continue; *diagnostic* events are best effort but counted.
- **Integrity:** a SHA-256 hash chain from a per-journal genesis value; triggers refuse updates and deletes. This is tamper-*evident* (edits, gaps, reordering and duplicates are found by `coder audit verify`), not tamper-*proof*: truncating the newest events, rewriting the whole file consistently, or deleting it is not detected by the journal itself.
- **Archive coordination:** every journal connection is opened under a shared OS lock on `audit/journal.lock`; archiving, and finishing an interrupted archive, holds it exclusive. So no process has the journal open while it is verified and moved, and writers arriving meanwhile go to the new journal. Waits are bounded (5 s, then fail closed), and the OS releases the lock of a process that dies.
- **Commands:** `coder audit status|verify|list|export|archive|resolve`. No command or option switches auditing off, and nothing is deleted automatically.
- **Policy (4.1, [ADR-022](ADR-022-policy-engine.md)):** `policy.allowed` (normal), `policy.decided` (critical; outcomes `deferred` for Ask and `denied`), and the critical intent `tool.protected_run` around every approved protected tool run.
- **Egress and review (6.0 / 6.1):** `egress.*`, `review.requested`, `review.completed` (metadata only; no packet or findings text).

## Target system architecture (planned)

The system is built from separate layers. Each layer has one job and may only talk to the layers next to it.

| Layer | Responsibility | Must never |
|---|---|---|
| 1. Model/API adapters | Talk to a model runtime or cloud API (Ollama first): wire format, tool-call format, structured output, context limits, errors | Execute actions, or send data without passing the egress gate |
| 2. Official CLI adapters | Launch an official CLI tool (Claude Code first) as a subprocess with safe arguments, limits and restricted permissions; parse its output | Read, store or reuse the tool's credentials; change the project during a review-only task |
| 3. Agent orchestration | Planning, roles (worker, reviewer, supervisor), task state, rework | Bypass the executor or the policy layer |
| 4. Task routing | Pick provider and model per task, cost-aware and local-first; record reasons | Escalate externally without permission |
| 5. Policy and permissions | Decide what is allowed, what needs approval, and what is denied; consent for egress and paid usage | Be widened by a model |
| 6. Execution services | Run approved actions: file changes, commands, Git inspection, each with validation, limits and audit | Run model text or an unrestricted shell |
| 7. Verification and reporting | Tests and checks, independent review, the definition of done, final reports and usage | Report unverified work as complete |

```
UI / CLI (Textual terminal, `coder` commands)
   │
agent orchestration ── task routing (cost-aware, local-first)
   │                          │
policy & permissions ── execution services (files, commands, Git) ── workspace boundary, audit
   │
verification & reporting
   │
provider-neutral interface (models, capabilities, context window, chat,
   structured output, streaming, normalized errors, measured usage)
   │
   ├── model/API adapters:   Ollama · other local runtimes · cloud APIs (only when explicitly configured)
   └── official CLI adapters: Claude Code (user's own login) · future official CLIs
            ▲
   cloud-egress gate (consent + redaction) in front of everything that leaves the machine
```

Each adapter owns authentication (or, for CLI adapters, delegates it entirely to the official tool), format translation, context limits, rate-limit and usage-limit handling, retries with backoff and error normalization. Every adapter must pass a shared conformance test suite, and capabilities are detected per adapter, because providers do not all support the same things.

## Target development workflow (planned)

| Step | What happens | Components | Status / phase |
|---|---|---|---|
| 1. Project understanding | Scan structure, languages, frameworks, dependencies, docs, conventions; respect ignore and secret rules | `context/` | Implemented (2.7) |
| 2. Task planning | Plan with tasks, dependencies, risks, expected files; clarifying questions; user approval | `agent/` | Implemented (2.8) |
| 3. Local-first development | A suitable local model works through verified tools only | Worker role, local adapters, executor | Planned (5.x; D-001 for models without native tool calling) |
| 4. Secure execution | Approved file changes, commands and Git inspection with boundaries, validation, timeouts, cancellation, output limits, approval | Execution services, policy | Planned (3.0, 4.1–4.6) |
| 5. Local verification | Tests, lint, type checks, builds, security checks, Git diff review | Verification | Planned (5.3) |
| 6. Optional premium assistance | Proposed only when justified; needs explicit permission | Routing, CLI/API adapters, egress gate | Planned (6.x, 7.x; D-003, D-004, D-005) |
| 7. Independent verification | Objective evidence plus independent review where policy requires | Reviewer/supervisor roles | Planned (8.x) |
| 8. Final report | Request, work, model/provider, files, commands, tests, verification, findings, remaining issues, measured premium usage | Reporting | Planned (5.3, 8.x, 9.1) |

## Cost-aware routing

Phase **7.1** (implemented, [ADR-037](ADR-037-task-router.md)): deterministic task analysis and validation of the **explicit** local executor model before `plan run`; separate review routing; audit `routing.decided`. No automatic provider or model switching.

Phase **7.2** (implemented, [ADR-038](ADR-038-task-retry.md)): structured failure classification and bounded local execution retries; premium Controlled Escalation remains deferred (D-004).

Phase **7.2+** (planned): full cost-aware ranking and cross-model escalation per [ADR-017](ARCHITECTURE_DECISIONS.md#adr-017-cost-aware-task-routing).

1. **Filter:** keep only providers and models whose verified capabilities fit the task (tool calling, structured output, context size) and that the user permits (Local Only by default).
2. **Prefer local:** rank local models by verified capability, task complexity, reliability, latency and hardware fit.
3. **Retry locally:** use local retries or another configured local model within the user's policy and configured limits; repeated identical failures stop the loop.
4. **Controlled Escalation:**
   - If local work is not adequate, propose a premium provider, explaining which provider, why, and exactly what information (files, diffs, prompts, logs, test output) would be transferred.
   - It runs only with explicit permission ([ADR-011](ARCHITECTURE_DECISIONS.md#adr-011-optional-premium-escalation-with-explicit-permission)). The proposed scope is one approval per escalation, covering only the described task and transfer ([D-004](ARCHITECTURE_DECISIONS.md#d-004-granularity-of-escalation-permission)).
   - Approving a project, plan or task is never premium permission.
5. **Fall back safely:** if premium access is denied, cancelled or unavailable (including usage limits), continue locally or stop and report the limitation, never falling back to paid API usage.
6. **Record:** every decision and its reasons, plus usage, marked as measured (reported by the provider) or estimated.

## Official CLI adapters and the Claude Code boundary (planned)

Defined by [ADR-012](ARCHITECTURE_DECISIONS.md#adr-012-official-claude-code-cli-integration), [ADR-013](ARCHITECTURE_DECISIONS.md#adr-013-no-credential-extraction-or-unofficial-authentication) and [ADR-014](ARCHITECTURE_DECISIONS.md#adr-014-no-automatic-paid-api-fallback).

- **Detection:** CODER AI looks for the official `claude` executable and reports whether it is available. Login status is learned only from the CLI's own behaviour and output, never by reading its files or Keychain.
- **Authentication boundary:** the user logs in with Claude Code's official flow. CODER AI launches the CLI normally so the existing login is used. CODER AI never sees a password, token or Keychain entry.
- **Role:** a **read-only reviewer only**, never an autonomous developer of the project ([D-003](ARCHITECTURE_DECISIONS.md#d-003-tool-and-data-boundary-for-official-cli-agents), [ADR-031](ADR-031-claude-code-reviewer-boundary.md), approved 2026-12-12). Not implemented yet. The review integration must not intentionally let Claude Code modify project files, run arbitrary project commands or bypass CODER AI's approvals. A write-capable integration would need its own decision record, threat model and owner approval.
- **Invocation:**
  - Non-interactive mode (`claude -p`), argument arrays, an explicit working directory, timeouts, output limits, no session persistence where available.
  - Only officially documented permission controls.
  - Never `--bare` for subscription use, because that mode uses API-key authentication only.
- **Restrictions are tested, not assumed:**
  - The actual behaviour of the chosen permission settings must be verified by tests against the installed CLI version before CODER AI relies on it. `--permission-mode plan`, or any other single option, is not assumed to guarantee read-only behaviour.
  - If review-only behaviour cannot be ensured reliably, the integration stays disabled.
- **Environment:** a controlled environment that does not pass API-key variables (such as `ANTHROPIC_API_KEY`) unless the user explicitly configured API billing, so subscription use can never silently become API billing.
- **Untrusted project configuration:** project-level Claude Code settings, hooks and MCP server definitions in the repository are not loaded for CODER AI's calls.
- **Tool and data boundary (approved Option A):**
  - Prompt-only reviewer: built-in tools disabled, neutral temp working directory, with CODER AI building a redacted review packet that the user sees and approves through the egress gate.
  - Project context, secrets, environment variables and sensitive files are never transferred without informed consent.
- **Limits:** subscription usage limits belong to the provider. When the CLI reports a limit or is unavailable, the router marks it unavailable and continues locally. There is no automatic API fallback.
- **Distribution:** no shared credentials, and no proxying of one user's subscription to other users.

All CLI flags must be re-verified against the official documentation of the installed version when the adapter is built.

## Git trust boundary

Implemented in Phase 3.0, task 1 ([ADR-018](ARCHITECTURE_DECISIONS.md#adr-018-repository-git-configuration-is-untrusted)). All Git use goes through `tools/safe_git.py`, which is provider-independent and does not depend on any model, adapter or credentials. Today it offers one fixed, read-only operation (`status`); models can never pass Git arguments.

1. **Discovery without Git:** `.git` folder or file in the project folder or a parent, stopping at a filesystem boundary. Symlinked `.git`, malformed `.git` files and repositories owned by another user are refused. Bare-looking folders are not used.
2. **Configuration check without Git:** `config` and `config.worktree` are parsed strictly. `[filter]`, `[include]` and `[includeIf]` are refused. Anything unparseable is refused (fail closed).
3. **Neutralization on every call:**
   - command-line overrides: `core.fsmonitor=false`, `core.hooksPath` set to the null device, `core.pager=cat`, `submodule.recurse=false`, `protocol.allow=never` (plus `color.ui=false`, which only keeps the output plain);
   - options: `--no-optional-locks`, `--ignore-submodules=all`;
   - explicit `GIT_DIR`/`GIT_WORK_TREE`.
4. **Isolation:**
   - a complete, fixed environment, with no inherited `GIT_*` variables;
   - a throwaway `HOME`;
   - `GIT_CONFIG_NOSYSTEM=1` and `GIT_CONFIG_GLOBAL` set to the null device, so system and global configuration are not read.
5. **Bounded process:**
   - no shell, its own process group, a 10-second deadline, at most 4 MiB of stdout (64 KiB of stderr);
   - the group is killed before the leader is reaped, so a reused process ID cannot be signalled;
   - a detached child cannot hold the call open: it returns at most about 2 seconds (the kill wait) after the deadline.

Known limits:
- The check-then-run gap: a concurrent local process could rewrite `.git/config` between the check and the Git run.
- New Git versions may add configuration that runs programs; the command-line overrides cover only known keys.
- The user's global Git settings are not applied.
- Windows is untested; ownership checks and process groups are POSIX only.
- Future Git operations (diff, log) must add their own overrides, for example `--no-ext-diff`, `--no-textconv` and `--no-show-signature`.

## Data-flow and approval boundaries

| Boundary | Rule | Enforced by |
|---|---|---|
| Project files → local model | Allowed inside the workspace; secrets redacted; project content is untrusted data | `context/`, `Workspace` (implemented); prompt-injection hardening (4.2) |
| Model output → action | Only structured, validated calls through the executor; text is never executed | `ToolExecutor`, capability gate (implemented) |
| Action → file system / processes / Git | Workspace boundary, policy, approval bound to the exact operation, limits, audit | Execution services (3.0, 4.x) |
| Project data → external provider | Explicit consent per [ADR-015](ARCHITECTURE_DECISIONS.md#adr-015-explicit-consent-for-external-data-transfer), redaction, egress gate | Egress gate (6.0) |
| Subscription use → paid usage | Never automatic ([ADR-014](ARCHITECTURE_DECISIONS.md#adr-014-no-automatic-paid-api-fallback)) | CLI adapter environment, provider configuration |
| Result → "done" | Definition of done ([ADR-016](ARCHITECTURE_DECISIONS.md#adr-016-independent-verification-and-definition-of-done)) | Verification and reporting (5.3, 8.x) |
| Changes → Git history | Never committed or pushed autonomously (ADR-006) | Policy; no commit/push capability exists |

## Target orchestration flow (planned)

1. The user submits a request; a plan is created and approved (existing planner).
2. The router selects a provider and model per task, local-first and cost-aware: capability filter → constraints (Local Only, permissions, cost budget, context fit) → ranking. The decision and its reasons are recorded.
3. The worker acts only through the central executor.
4. Deterministic verification runs (tests, lint, a check that only the task's files changed).
5. The reviewer produces structured findings. It may use a different provider from the worker.
6. The supervisor accepts, or rejects with actionable feedback that becomes a rework task.
7. Failures are classified (provider error, invalid output, verification failure, review rejection, timeout, policy denial, usage limit) and fingerprinted. Repeated identical failures or exhausted retry limits trigger escalation along a configured fallback chain: automatically between local models, and to an external provider only with the user's explicit permission ([ADR-011](ARCHITECTURE_DECISIONS.md#adr-011-optional-premium-escalation-with-explicit-permission)).
8. A handoff carries the task, plan excerpt, diff so far, failure history and verification output, redacted before leaving the machine and sent only with consent.
9. If no eligible, permitted provider remains or a budget is exhausted, the run stops safely and reports.
10. A task is complete only when the definition of done in [ADR-016](ARCHITECTURE_DECISIONS.md#adr-016-independent-verification-and-definition-of-done) is met. Any user override is recorded.

Execution is sequential first. Parallel work is optional and only for tasks with disjoint files.

## Known architectural risks and findings

| ID | Finding (verified 2026-11-29) | Consequence | Addressed in |
|---|---|---|---|
| R-01 | `OllamaClient` is imported directly by about 15 modules (CLI, UI, tools, setup, models). **Addressed in 3.1 (2026-12-11):** UI, CLI planning, planner, context and tools use the provider interface; only the Ollama adapter and local model management (`models/`, `setup/`, `coder tools test`) use `OllamaClient` | New providers would touch many unrelated files | 3.1 |
| R-02 | Ollama's tool wire format was in core code (`ToolSpec.to_ollama`, `ToolRegistry.ollama_definitions`, `tools/calls.py`). **Addressed in 3.1 (2026-12-11):** tools are neutral (`ToolSpec.parameters_schema`, `ToolRegistry.specs`); the Ollama format and `tool_calls` parsing are in `providers/ollama.py` | Tool calling is tied to one provider | 3.1 |
| R-03 | The context window comes from Ollama `/api/ps` / `/api/show`; structured output uses Ollama's `format`; capability identity uses the Ollama digest; errors are Ollama-specific. **Partly addressed in 3.1 (2026-12-11):** context lengths, structured output, model identity and normalized errors are part of the provider interface. **Further addressed in 3.4:** saved capability records are keyed by provider (ADR-020). Remaining: the assumed default window is Ollama's | Needs provider-neutral contracts for context limits, structured output, capability identity and normalized errors | 3.1, 3.4 |
| R-04 | The default model `qwen2.5-coder:7b` tested `text_only` with Ollama 0.40.18, so project tools are disabled on the default setup | Native tool calling cannot be assumed for local workers | D-001, 5.1 |
| R-05 | `get_git_status` runs `git status` with the full process environment and without neutralizing repository-local configuration. It is also called by the automatic project-context scan (`context/project.py`), so it runs when CODER AI starts in a repository, whether or not the model may use tools. Verified on 2026-12-01 in isolated temporary repositories: `core.fsmonitor`, Git filter drivers, a submodule's own configuration, included configuration files and inherited `GIT_CONFIG_*` variables can make git run external programs | **Security (High):** starting CODER AI inside an untrusted repository could run a command chosen by that repository. **Addressed in Phase 3.0, task 1 (2026-12-02):** Git now runs only through `tools/safe_git.py`. Regression tests in `tests/test_git_security.py` show that plain git runs each marker and CODER AI does not | 3.0 |
| R-06 | Project excerpts, overview and memory are placed inside the system message (`context/builder.py`, `tools/session.py`) | Prompt injection from project files | **Fixed in 4.2** ([ADR-024](ARCHITECTURE_DECISIONS.md#adr-024-untrusted-content-is-data-kept-apart-from-instructions)): context is a separate, marked data message |
| R-07 | Tool timeouts cannot stop a worker thread. **Addressed for commands in 4.5:** command tools run a subprocess in a new process group and `bounded_process` kills the group on deadline. Writes still use the 4.3 commit gate; the executor thread may finish after a timeout but the subprocess is stopped | Residual: executor pool thread waits until the handler returns | 4.5 |
| R-08 | Path checks resolve, then use the path. **Addressed for writes in 4.3 ([ADR-025](ADR-025-safe-file-writes.md)):** create, replace and edit open each path component from the workspace root with `O_NOFOLLOW` and publish with `os.link` or `os.replace` on that directory fd. A symlink is never followed. Residual: if the publish lock cannot be taken within 2 seconds and the handler does not finish within another 2 seconds, the run is recorded as timed out and a replace already inside that lock may still finish; Windows has no `O_NOFOLLOW` here, so writes are refused there until that platform is verified | Check/use race (TOCTOU) once writes exist | 4.3 |
| R-09 | No audit log; the log folder is never written. **Addressed in 3.5 (2026-12-11):** an append-only, hash-chained audit journal records model calls, tool actions, approvals and protected changes ([ADR-021](ADR-021-append-only-audit-journal.md)). Remaining: tamper-evident, not tamper-proof; Windows and Linux not verified | No trace of AI actions | 3.5 |
| R-10 | **Task execution (5.2) and deterministic verification (5.3)** exist for approved plans; reviewer, supervisor and routing do not yet. **File writes (4.3) and rollback (4.4)** exist; rollback deletes only AI-created files during revert, not arbitrary user files | Remaining vision layers are ordered in the roadmap | 5.3–8 |
| R-11 | Cloud handoffs will contain project content | Sensitive data must be redacted and egress explicitly permitted | 6.0 |
| R-12 | The test suite could not be run during the 2026-11-29 investigation (no environment with dependencies). **Addressed in Phase 3.0, task 3 (2026-12-10):** the README documents the test environment, and `constraints.txt` records the verified dependency versions. The documented steps were followed in a fresh copy with a new virtual environment and an isolated home folder: 474 tests passed (979 subtests) with Python 3.12.16. | Remaining limit: only Python 3.12 on macOS (Apple Silicon) was verified; Python 3.11 and 3.13, Linux and Windows were not. There is no CI | 3.0 |
| R-13 | Official CLI agents such as Claude Code have their own tools and read files themselves; project-level CLI configuration (settings, hooks, MCP servers) in an untrusted repository is untrusted input; CLI tools may switch to API-key billing when such a key is in their environment | Bypassing the executor, the egress gate or the "no automatic paid API" rule if launched carelessly. CLI permission modes are vendor-controlled and can change between versions, so they must be re-tested for every supported version | D-003, ADR-012, ADR-014 |
| R-14 | CLI reports and the Textual UI printed untrusted text without removing terminal control characters: project file names, manifest dependency and script names, README descriptions and session notes (`context/report.py`), model-written plans (`agent/report.py`), and chat replies, tool events and status lines in the terminal UI. Plan JSON (`ensure_ascii=False`) passed C1 controls through. Rich and Textual remove only a few control codes and pass ESC and C1 through. Verified 2026-12-01 (CLI) and 2026-12-10 (terminal UI) | **Security (Medium):** a malicious repository or model reply could inject terminal escape sequences into CLI and terminal UI output. Possible effects depend on the terminal: clearing or recolouring the screen, changing the window title, spoofing output, or writing to the clipboard (OSC 52) where the terminal allows it. **Addressed in S11 (2026-12-10):** text output passes through `models/report.clean_lines()` (removes C0 except newline and tab, DEL and C1) at the CLI and terminal UI boundaries (`cli.py`, `ui/app.py` `SafeRichLog` and status lines, `ui/approval.py`); plan JSON uses `models/report.json_text()`, which escapes these characters as `\u00XX` and keeps the values unchanged. Regression tests: `tests/test_terminal_output.py`; streamed chat text (3.3), including sequences split across chunks: `tests/test_streaming.py`. Not covered: Unicode bidirectional and invisible characters (display spoofing, not terminal control) | S11 (before 3.1) |

### Known documentation inaccuracies

- Fixed in Phase 3.0, task 2: README "Known limitations" said each prompt is sent on its own. In fact, recent conversation history is sent with every request launched through `coder`, saved per project, and in refused folders kept in memory only (tests: `test_requests_carry_context_and_history`, `test_persistence_and_resume`, `test_refused_folder_keeps_unsaved_memory`).

## Invariants every change must keep

- All existing tests stay green.
- Model text is never executed.
- Approval rejects by default; no person available means deny.
- No autonomous Git commits or pushes.
- No cloud traffic in Local Only mode, and no external data transfer without consent.
- No automatic premium or paid API usage; no credential extraction.
- No premium subscription is required for any core workflow.
- Security tests are never weakened to make an implementation pass.
