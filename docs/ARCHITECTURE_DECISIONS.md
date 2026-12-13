# Architecture Decisions

> Canonical decision record. Related: [Vision](PROJECT_VISION.md) · [Architecture](ARCHITECTURE.md) · [Roadmap](ROADMAP.md)
>
> Statuses: **Accepted** = approved by the project owner · **Implemented** = accepted and in code · **PROPOSED RESOLUTION** = the project owner has stated a direction, but the decision is not yet formally approved; nothing may be implemented on its basis, and the owner records the approval date to accept it · **PENDING USER APPROVAL** = not decided; do not implement either option. A decision is only approved when the project owner says so; record the date here when that happens. To change an accepted decision, add a new record that supersedes it.

## Index

| ID | Title | Status |
|---|---|---|
| [ADR-001](#adr-001-provider-independence-through-adapters) | Provider independence through adapters | Accepted (product requirement) |
| [ADR-002](#adr-002-local-first-cloud-optional) | Local-first, cloud-optional | Accepted (product requirement) |
| [ADR-003](#adr-003-actions-only-through-the-central-executor) | Actions only through the central executor; text is never executed | Implemented (Phase 2.5) |
| [ADR-004](#adr-004-capabilities-are-verified-empirically) | Capabilities are verified empirically | Implemented (Phase 2.6); records keyed by provider since 3.4 (ADR-020) |
| [ADR-005](#adr-005-plans-need-user-approval) | Plans need user approval | Implemented (Phase 2.8) |
| [ADR-006](#adr-006-no-autonomous-git-commits-or-pushes) | No autonomous Git commits or pushes | Accepted (product requirement) |
| [ADR-007](#adr-007-modify-the-roadmap-rather-than-redesign) | Modify the roadmap rather than redesign | Accepted as documented direction |
| [ADR-008](#adr-008-configurable-roles-for-supervisor-and-reviewer) | Configurable roles for supervisor and reviewer | Accepted (product requirement) |
| [ADR-009](#adr-009-local-first-cost-efficient-model-strategy) | Local-first, cost-efficient model strategy | Accepted, 2026-12-01 |
| [ADR-010](#adr-010-local-models-are-the-primary-development-engine) | Local models are the primary development engine | Accepted, 2026-12-01 |
| [ADR-011](#adr-011-optional-premium-escalation-with-explicit-permission) | Optional premium escalation with explicit permission | Accepted, 2026-12-01 |
| [ADR-012](#adr-012-official-claude-code-cli-integration) | Official Claude Code CLI integration | Accepted, 2026-12-01 (direction); placed in Phase 6.1 by ADR-023; boundary decided ([ADR-031](ADR-031-claude-code-reviewer-boundary.md), D-003) |
| [ADR-013](#adr-013-no-credential-extraction-or-unofficial-authentication) | No credential extraction or unofficial authentication | Accepted, 2026-12-01 |
| [ADR-014](#adr-014-no-automatic-paid-api-fallback) | No automatic Anthropic API (or other paid API) fallback | Accepted, 2026-12-01 |
| [ADR-015](#adr-015-explicit-consent-for-external-data-transfer) | Explicit consent for external data transfer | Accepted, 2026-12-01 |
| [ADR-016](#adr-016-independent-verification-and-definition-of-done) | Independent verification and definition of done | Accepted, 2026-12-01 |
| [ADR-017](#adr-017-cost-aware-task-routing) | Cost-aware task routing | Accepted as an architectural goal, 2026-12-01 |
| [ADR-018](#adr-018-repository-git-configuration-is-untrusted) | Repository Git configuration is untrusted | Implemented (Phase 3.0, task 1), 2026-12-02 |
| [ADR-019](#adr-019-async-streaming-contract-and-cancellation) | Async streaming contract and cancellation | Implemented and verified (Phase 3.3), 2026-12-11 |
| [ADR-020](ADR-020-model-identity-registry-and-capability-profiles.md) | Model identity, registry and capability profiles (separate file) | Implemented (Phase 3.4), 2026-12-11; automated tests and available real-Ollama checks |
| [ADR-021](ADR-021-append-only-audit-journal.md) | Append-only audit journal (separate file) | Implemented (Phase 3.5), 2026-12-11; acceptance fixes 2026-12-12 (cross-process block, task-state and default-config events, model build, archive coordination); final acceptance review 2026-12-12; automated tests on macOS; Windows and Linux pending |
| [ADR-022](ADR-022-policy-engine.md) | Policy engine for tool calls (separate file) | Implemented (Phase 4.1), 2026-12-12; automated tests on macOS |
| [ADR-023](#adr-023-roadmap-placement-of-the-claude-code-cli-adapter) | Roadmap placement of the Claude Code CLI adapter (resolves D-005, option A) | Accepted, 2026-12-12 |
| [ADR-024](#adr-024-untrusted-content-is-data-kept-apart-from-instructions) | Untrusted content is data, kept apart from instructions | Implemented (Phase 4.2), 2026-12-12; automated tests on macOS |
| [ADR-025](ADR-025-safe-file-writes.md) | Safe file writes inside the project workspace (separate file) | Implemented (Phase 4.3), 2026-12-12; automated tests on macOS; manual checks and Windows/Linux pending |
| [ADR-026](ADR-026-safe-command-execution.md) | Safe allowlisted command execution (separate file) | Implemented (Phase 4.5), 2026-12-12; automated tests on macOS; manual checks and Windows/Linux pending |
| [ADR-027](ADR-027-changesets-and-rollback.md) | Changesets, snapshots and rollback without Git (separate file) | Implemented (Phase 4.4), 2026-12-12; automated tests on macOS; manual checks and Windows/Linux pending |
| [ADR-028](ADR-028-task-execution-engine.md) | Task execution engine (one plan task, changeset correlation) | Implemented (Phase 5.2), 2026-12-12; automated tests on macOS; manual checks and Windows/Linux pending; 5.1 blocked by D-001 |
| [ADR-029](ADR-029-deterministic-task-verification.md) | Deterministic task verification and completion gate | Implemented (Phase 5.3), 2026-12-12; automated tests on macOS; manual checks and Windows/Linux pending |
| [ADR-030](ADR-030-cloud-egress-gate.md) | Cloud egress gate and provider conformance (Phase 6.0) | Implemented (Phase 6.0), 2026-12-12; automated tests on macOS; manual checks and Windows/Linux pending |
| [ADR-031](ADR-031-claude-code-reviewer-boundary.md) | Claude Code reviewer boundary (resolves D-003) | Accepted, 2026-12-12; implemented (Phase 6.1, [ADR-032](ADR-032-claude-code-cli-adapter.md)) |
| [ADR-032](ADR-032-claude-code-cli-adapter.md) | Claude Code CLI adapter (Phase 6.1) | Implemented (Phase 6.1), 2026-12-12; automated tests on macOS; manual checks pending |
| [ADR-033](ADR-033-openai-provider.md) | OpenAI API provider (Phase 6.2, withdrawn) | Superseded by [ADR-034](ADR-034-cli-first-external-agents.md), 2026-12-12 |
| [ADR-034](ADR-034-cli-first-external-agents.md) | CLI-first external agent integration | Accepted and documented, 2026-12-12; permanent instructions in [AGENTS.md](../AGENTS.md) |
| [ADR-035](ADR-035-openai-codex-cli-adapter.md) | OpenAI Codex CLI adapter (Phase 6.2) | Implemented (Phase 6.2), 2026-12-12; automated tests on macOS; live Codex login/network pending |
| [ADR-036](ADR-036-gemini-cli-adapter.md) | Google Gemini CLI adapter (Phase 6.3) | Implemented (Phase 6.3), 2026-12-12; automated tests on macOS; live Gemini login/network pending |
| [ADR-037](ADR-037-task-router.md) | Task analysis and provider/model router (Phase 7.1) | Implemented (Phase 7.1), 2026-12-12; automated tests on macOS; live multi-model routing pending |
| [ADR-038](ADR-038-task-retry.md) | Task failure classification and bounded local retry (Phase 7.2) | Implemented (Phase 7.2), 2026-12-12; automated tests; premium escalation not implemented |
| [ADR-039](ADR-039-ai-reviewer-role.md) | Configurable AI reviewer role (Phase 8.1) | Implemented (Phase 8.1), 2026-12-12; automated tests; live CLI verification pending |
| [ADR-040](ADR-040-ai-supervisor.md) | Deterministic AI supervisor (Phase 8.2) | Implemented (Phase 8.2), 2026-12-12; automated tests |
| [ADR-041](ADR-041-multi-task-coordination.md) | Sequential multi-task coordination (Phase 8.3) | Implemented (Phase 8.3), 2026-12-12; parallel deferred |
| [ADR-042](ADR-042-autonomy-and-end-to-end-reliability.md) | Autonomy, regression verification, reporting and recovery (Phase 9.1) | Implemented (Phase 9.1), 2026-12-14; automated tests on macOS |
| [D-001](#d-001-non-native-tool-calling-models) | Non-native tool-calling models | **PENDING USER APPROVAL** |
| [D-002](#d-002-credential-storage) | Credential storage | **Decided** 2026-12-11: OS credential store first, `CODER_AI_<PROVIDER>_API_KEY` as fallback only when no key is stored. Verified on the real macOS Keychain; Windows and Linux pending |
| [D-003](#d-003-tool-and-data-boundary-for-official-cli-agents) | Tool and data boundary for official CLI agents such as Claude Code | **Decided** 2026-12-12: read-only reviewer; Phase 6.1 Option A ([ADR-031](ADR-031-claude-code-reviewer-boundary.md)) |
| [D-004](#d-004-granularity-of-escalation-permission) | Granularity of escalation permission | Local tool approvals: **Decided** 2026-12-12, one call ([ADR-022](ADR-022-policy-engine.md) P9). Premium escalation and external transfer: **PROPOSED RESOLUTION** (separate approval per escalation); pending final approval |
| [D-005](#d-005-roadmap-alignment-with-the-cost-aware-priority-sequence) | Roadmap alignment with the cost-aware priority sequence | **Decided** 2026-12-12: option A ([ADR-023](#adr-023-roadmap-placement-of-the-claude-code-cli-adapter)); roadmap order unchanged |

ADR-009 to ADR-017 were approved by the project owner in the product-direction alignment of 2026-12-01. None of them is implemented yet. They refine ADR-001, ADR-002 and ADR-008 and do not supersede any earlier decision. Where the new direction conflicts with an existing decision or with the roadmap order, the conflict is recorded as a pending decision (D-003 to D-005) instead of being resolved here. On 2026-12-01 the owner stated proposed resolutions for D-003 and D-004; **D-003 was formally approved on 2026-12-12** ([ADR-031](ADR-031-claude-code-reviewer-boundary.md)). **D-004's escalation/transfer resolution remains unapproved** until the owner formally approves it.

## Accepted decisions

### ADR-001: Provider independence through adapters

- **Status:** Accepted, 2026-11-29 (stated as a fundamental product requirement). **Implemented for Ollama in Phase 3.1 (2026-12-11):** `providers/` with the `ChatProvider` contract and the Ollama adapter ([Architecture: provider-neutral interface](ARCHITECTURE.md#provider-neutral-interface)). The shared conformance test suite is not built yet; contract tests exist (`tests/test_providers.py`).
- **Context:** `OllamaClient` is used directly by about 15 modules, and Ollama's tool format is in core code ([R-01, R-02, R-03](ARCHITECTURE.md#known-architectural-risks-and-findings)).
- **Decision:** All provider access goes through a provider-neutral interface. Each provider is an adapter that passes a shared conformance test suite. Ollama becomes the first adapter (Phase 3.1) **before** any cloud provider is added.
- **Consequences:** A behaviour-neutral refactor of existing call sites. Adding a provider must not require changes to unrelated components.

### ADR-002: Local-first, cloud-optional

- **Status:** Accepted, 2026-11-29 (product requirement). Local-only behaviour is implemented today; the cloud controls are planned.
- **Decision:** Local Only is the default mode. Each cloud provider must be explicitly configured and permitted. Cloud escalation never happens silently. Sensitive content is redacted before any cloud request.
- **Consequences:** A cloud-egress gate (Phase 6.0) that no adapter can bypass.

### ADR-003: Actions only through the central executor

- **Status:** Implemented (Phase 2.5).
- **Decision:** Only structured, schema-validated actions run, and only through `ToolExecutor` (validation → permission → approval → limits). Free text from a model, including JSON or tags inside text, is never parsed into actions.
- **Consequences:** Models that cannot make native structured calls cannot act. See D-001.

### ADR-004: Capabilities are verified empirically

- **Status:** Implemented for Ollama tool calling (Phase 2.6). Generalized in Phase 3.4 ([ADR-020](ADR-020-model-identity-registry-and-capability-profiles.md)).
- **Decision:** A capability counts only after a test for the exact model build. Metadata alone is not proof. Unknown values never improve a rating.
- **Consequences:** The capability record key is provider + model + build/version + protocol (store schema version 2 since 3.4; version 1 files are read as Ollama records). Capability profiles show metadata with its evidence, but only `provider_api` or `verified_test` evidence makes a capability usable.

### ADR-005: Plans need user approval

- **Status:** Implemented (Phase 2.8).
- **Decision:** Model-generated plans stay drafts until the user approves them. Planning never edits files or runs anything. Task states are set by the user until task execution exists.

### ADR-006: No autonomous Git commits or pushes

- **Status:** Accepted (product requirement). Holds today: no code commits or pushes.
- **Decision:** CODER AI never commits, pushes or otherwise publishes changes without explicit user authorization, at every autonomy level. Rollback uses its own changesets, not commits.

### ADR-007: Modify the roadmap rather than redesign

- **Status:** Accepted as the documented direction, 2026-11-29.
- **Context:** The architecture investigation found that completed Phases 0 to 2.8 are reusable, but the earlier roadmap put the model selector and external providers before any provider abstraction, treated safety and agents as single phases, and left out routing, escalation, verification, review, supervision and audit.
- **Decision:** Keep the completed phases. Organize future work as Phases 3 to 10 in [ROADMAP.md](ROADMAP.md). Do not reorder major phases or change their architecture without a new decision record.

### ADR-008: Configurable roles for supervisor and reviewer

- **Status:** Accepted (product requirement). Not yet implemented.
- **Decision:** Supervisor, reviewer and worker are roles that can be bound to any capable configured provider. No provider is hard-wired as supervisor. Reviewers can come from a different provider than the worker.

### ADR-009: Local-first, cost-efficient model strategy

- **Status:** Accepted, 2026-12-01. Refines ADR-002. Not yet implemented beyond today's local-only behaviour.
- **Context:** CODER AI's purpose is to reduce dependence on expensive cloud AI usage while keeping quality, security and user control.
- **Decision:** CODER AI is a local-first, cost-efficient platform. Work is attempted with suitable local models first. Premium and cloud providers are optional and used only when justified (ADR-011). Every core workflow must work without any premium subscription. Security and verification are never reduced to save tokens or cost.
- **Consequences:** Features must have a local-only path. Premium-only features are optional extras, never prerequisites.

### ADR-010: Local models are the primary development engine

- **Status:** Accepted, 2026-12-01. Not yet implemented (task execution is Phase 5).
- **Decision:** The primary engine for code generation, editing, exploration, routine debugging, refactoring, test generation, test-failure analysis and documentation is a suitable local model, initially through Ollama and later through other local providers. A local model receives executable tools only after it passes the capability test for its exact build (ADR-004).
- **Consequences:** Local models that cannot make native structured tool calls (such as today's default, `qwen2.5-coder:7b`, which tests `text_only`) cannot act until D-001 is decided. Until then they are limited to chat and planning.

### ADR-011: Optional premium escalation with explicit permission

- **Status:** Accepted, 2026-12-01 ("Controlled Escalation"). Not yet implemented (routing and escalation are Phase 7). The scope of one permission is decided by D-004 (proposed resolution recorded there).
- **Decision (Controlled Escalation):**
  - Automatic routing, retries and switches between **configured local models** are permitted under the user's configured policy.
  - Escalation to Claude Code or any other premium or external provider is optional, never silent, and requires the user's **explicit permission**. CODER AI may *propose* escalation, for example for complex debugging, difficult architecture decisions, security-sensitive review, repeated local failures or final independent verification.
  - **Before asking**, CODER AI explains which provider would be used, why, and what information would be transferred (for example which files, diffs, prompts, logs or test output).
  - **General approvals are not premium permission.** Approving a project, a plan or a task does not permit premium usage or external transfer.
  - **If permission is denied, cancelled or unavailable** (not installed, not logged in, usage limit reached), CODER AI continues with local models or stops safely and reports the limitation. It never falls back to paid API usage (ADR-014).
- **Consequences:** Defines requirement 6 of the [vision](PROJECT_VISION.md). The term is "Controlled Escalation", never unrestricted automatic escalation.

### ADR-012: Official Claude Code CLI integration

- **Status:** Implemented for Phase 6.1 read-only reviewer ([ADR-032](ADR-032-claude-code-cli-adapter.md), 2026-12-12). Direction accepted 2026-12-01; boundary ([D-003](#d-003-tool-and-data-boundary-for-official-cli-agents), [ADR-031](ADR-031-claude-code-reviewer-boundary.md)).
- **Context:** Users may already have a Claude subscription and the official Claude Code terminal application. Using it through its official CLI avoids any handling of Claude credentials by CODER AI.
- **Decision:**
  - CODER AI supports an **official CLI adapter** category alongside model/API adapters. The first planned CLI adapter is Claude Code.
  - CODER AI detects whether the official `claude` executable is installed and launches it as a subprocess, using its documented non-interactive mode (`claude -p`) where appropriate.
  - The user logs in through Claude Code's own official flow. CODER AI reuses the existing login only by launching the official CLI normally.
  - Invocation uses argument arrays (never a shell), an explicit working directory, timeouts, output limits and only officially documented permission controls, set as restrictively as the task allows.
  - The initial integration is a **read-only reviewer only** ([D-003](#d-003-tool-and-data-boundary-for-official-cli-agents), [ADR-031](ADR-031-claude-code-reviewer-boundary.md)). Claude Code must never silently modify the working project.
  - CODER AI owns the CLI integration; **Claude Code owns authentication and the subscription**.
  - Each user uses their own installation and account. CODER AI never shares credentials or proxies one user's subscription to others.
  - CODER AI cannot bypass, extend or reset subscription usage limits and does not promise that a given plan includes any particular CLI usage. The provider's current terms and documentation decide.
- **Consequences:**
  - The adapter must follow official CLI documentation and tolerate version changes. Options observed in Claude Code 2.1.332's `claude --help` (for example `-p`, `--permission-mode`, `--tools`, `--allowedTools`/`--disallowedTools`, `--setting-sources`, `--no-session-persistence`, `--output-format`) must be re-verified when the adapter is implemented.
  - According to that help text, `--bare` authenticates only with `ANTHROPIC_API_KEY` or an API key helper and never reads the subscription login, so it must not be used for subscription-based use.
  - Project-level Claude Code configuration in an untrusted repository (settings, hooks, MCP servers) is untrusted input (see [Architecture R-13](ARCHITECTURE.md#known-architectural-risks-and-findings)).

### ADR-013: No credential extraction or unofficial authentication

- **Status:** Accepted, 2026-12-01. Holds today. Since Phase 3.2, CODER AI stores provider API keys that the user enters itself. It accesses only its own credential-store entries (service `coder-ai`, account `<provider>:api-key`) and reads no other application's entries.
- **Decision:** CODER AI never asks for a third-party password (including the user's Claude password) and never reads, extracts, copies, exports or reuses OAuth tokens, Keychain entries or internal authentication files of Claude Code or any other tool. It implements no unofficial authentication workaround and never converts a subscription login into an API key. Credentials that CODER AI itself needs in future (cloud API keys) follow D-002.

### ADR-014: No automatic paid API fallback

- **Status:** Accepted, 2026-12-01. Holds today: no cloud code exists.
- **Decision:** CODER AI never falls back to the Anthropic API, or any other paid API, automatically: not when Claude Code is unavailable, not when a subscription limit is reached, and not when a local model fails. API billing or any other paid usage requires explicit user configuration and authorization for that provider.
- **Consequences:** Claude Code can authenticate with an API key taken from its environment instead of the subscription login. The CLI adapter must therefore launch it with a controlled environment that does not pass API-key variables (such as `ANTHROPIC_API_KEY`) unless the user explicitly configured API billing for that adapter. This behaviour must be verified against current Claude Code documentation when the adapter is implemented.

### ADR-015: Explicit consent for external data transfer

- **Status:** Accepted, 2026-12-01. Refines ADR-002. Today nothing is sent anywhere except to the configured Ollama host.
- **Decision:** Project data (code, diffs, test output, context, conversation) is sent to an external provider, whether a cloud API or an official CLI tool that contacts its vendor, only with the user's explicit consent. The user can see what kind of data will be sent and to which provider. Sensitive content is redacted first. Local Only is the default.
- **Consequences:** The cloud-egress gate (Phase 6.0) must cover CLI adapters as well as API adapters. Phase 6.1 uses prompt-only review ([ADR-031](ADR-031-claude-code-reviewer-boundary.md)); Claude does not self-read the project tree in the initial release.
- **Egress gate (6.0):** non-local HTTP endpoints require per-transfer consent via [ADR-030](ADR-030-cloud-egress-gate.md). Remote Ollama Cloud models are still refused ([ADR-020](ADR-020-model-identity-registry-and-capability-profiles.md), F8).

### ADR-016: Independent verification and definition of done

- **Status:** Accepted, 2026-12-01. Task-level deterministic verification is implemented in Phase 5.3 ([ADR-029](ADR-029-deterministic-task-verification.md)); independent AI review remains Phase 8.
- **Decision:**
  - The AI that implemented a change is never the sole authority that it is correct. Successful command execution is not task completion.
  - A task counts as complete only when:
    - its requirements are satisfied and the expected changes are present;
    - relevant tests and applicable build or validation checks pass;
    - no critical security finding is unresolved;
    - independent review is done where policy requires it;
    - the user has approved where approval is required.
  - Reviewers inspect requirements, changed files, the Git diff, test evidence, security implications, architectural consistency and possible regressions.
  - A reviewer does not modify source files unless the user explicitly authorizes it.
  - A premium reviewer is optional for routine work and should be available for complex or security-sensitive work; it is never a mandatory dependency. Any user override is recorded.
  - Unverified work is never reported as completed.

### ADR-017: Cost-aware task routing

- **Status:** Accepted as an architectural goal, 2026-12-01. Not implemented. It refines vision requirement 5 and belongs to the existing routing and escalation phases (7.1, 7.2).
- **Decision:**
  - The default strategy:
    1. Try suitable local models first, chosen by verified capability and task complexity.
    2. Use local retries or alternative local models where appropriate.
    3. Escalate to a premium provider only when justified and permitted (ADR-011), and return to local execution when premium access is unavailable.
  - The router considers task complexity, verified model capability, context requirements, tool-calling support, reliability, latency, local hardware limits, privacy requirements, user-configured provider permissions and actual provider usage.
  - Every routing decision is recorded with its reasons.
- **Consequences:**
  - Usage and cost reporting must clearly separate **measured** usage (as reported by a provider) from **estimates**. CODER AI never invents token savings or cost figures.
  - Security and verification are never traded for lower usage.

### ADR-018: Repository Git configuration is untrusted

- **Status:** Implemented (Phase 3.0, task 1), 2026-12-02. Its requirements were set by the project owner's Phase 3.0 task 1 instructions: controlled executable, no shell, minimal environment, no global or system configuration, reject or neutralize program-running configuration, bounded process, fail closed, no weakening of the project boundary.
- **Context:** R-05. A repository's configuration can name programs for Git to run (fsmonitor, filter drivers, hooks, submodule configuration) or include other files. Because the project scan runs `git status` at startup, a malicious repository could run a program without any model involvement.
- **Decision:**
  - All Git use goes through one hardened runner (`tools/safe_git.py`) exposing fixed, read-only operations; models never pass Git arguments.
  - Repository configuration is inspected without running Git:
    - `[filter]`, `[include]` and `[includeIf]` are refused;
    - anything unparseable is refused.
  - Other program-running settings are neutralized on every call.
  - Git runs with a complete, fixed environment, no system or global configuration, an explicit `GIT_DIR`/`GIT_WORK_TREE`, and a bounded process lifecycle.
  - When trust cannot be established, Git is not run and the caller gets an error naming the reason.
- **Consequences:**
  - The user's personal Git settings are not applied.
  - Repositories with local filter drivers get no Git status.
  - Submodule changes are not reported.
  - Future Git operations must use this runner and add their own operation-specific overrides.
  - Limitations are listed in [Architecture: Git trust boundary](ARCHITECTURE.md#git-trust-boundary).

### ADR-019: Async streaming contract and cancellation

- **Status:** Implemented and verified (Phase 3.3), 2026-12-11: by automated tests and against a running Ollama server (see Verification below). The project owner approved the decisions below before implementation: no CLI streaming, optional usage metadata, async HTTP transport, async cancellation including before the first token, partial answers not saved, tool turns and planning non-streaming, and this ADR.
- **Context:** Answers arrived all at once, and a plain chat answer could not be cancelled. The blocking request ran in a thread for up to the 180-second read timeout, and a blocking socket read cannot be interrupted safely from another thread.
- **Decision:**
  1. **A separate async path.** `ChatProvider.stream_chat` is an async generator. `chat`, `_chat`, `ask` and Ollama's `chat_once`, `chat` and `pull` stay synchronous and unchanged; the provider architecture as a whole is not made async.
  2. **Async HTTP for streaming only.** Ollama streams `/api/chat` through `httpx.AsyncClient` (an existing dependency), sharing the request-body builder with `chat_once`.
  3. **Normalized events.** `TextDelta`, then exactly one `StreamEnd` with the complete `ChatReply`, an optional finish reason and optional `Usage`. The deltas joined must equal the final reply. Provider-specific formats stay in the adapter.
  4. **Errors are exceptions** (`ProviderError` subclasses), not events. `StreamInterrupted` means the stream stopped before the answer was complete.
  5. **Cancellation is task cancellation.** `asyncio.CancelledError` propagates through the generators, whose `async with` blocks close the response and client. It is never caught and turned into an error or a successful end. There is no cross-thread socket closing.
  6. **Same-provider fallback.** A provider without streaming answers through its own `chat()` as one delta. There is never automatic switching to another provider or a paid API (ADR-014).
  7. **Partial answers are shown, not saved.** A stopped or interrupted answer stays visible in the conversation but is not written to conversation memory. A complete answer is saved exactly once.
  8. **Tool turns and planning stay non-streaming.** Streaming requests carry no tools and no structured output. Streaming does not imply native tool calling; streamed text is never parsed into tool calls (ADR-003, D-001).
  9. **Output safety.** Streamed text is displayed only through the existing S11 sanitization (`clean_lines`, `SafeRichLog`).
- **Consequences:**
  - Two transports exist for Ollama chat: synchronous for whole replies, asynchronous for streaming. Request-body construction and error mapping are shared.
  - Cancellation is guaranteed on the client side: the connection is closed and no task or worker remains. Whether a server stops generating after a disconnect depends on the provider and is verified separately.
  - For a provider without streaming, cancelling stops waiting at once, but its blocking request finishes in a background thread.
  - Streaming tool calls, streaming planning and CLI streaming need their own decision.
- **Verification (2026-12-11):** the decisions above are unchanged by it.
  - Automated: 624 tests and 1122 subtests pass with the network blocked and no Keychain calls; with `keyring` hidden, 622 pass and 2 are skipped.
  - Real Ollama (macOS, Ollama 0.40.18, `qwen2.5-coder:7b`, TUI through Textual's headless test driver):
    - incremental output;
    - Escape before the first token and after partial output, with nothing saved;
    - prompt connection close;
    - the server stopping generation after the disconnect (seen through the runner's read-only `/slots` endpoint);
    - `done_reason` `stop` and `length`, and usage equal to `prompt_eval_count` and `eval_count`;
    - a missing model mapped to `ModelNotFound`;
    - shutdown mid-answer with no leftover tasks, connections or warnings.
  - Remaining limits:
    - a mid-stream `{"error": ...}` event was not triggered on the real server (automated tests only);
    - other operating systems, Ollama versions and models are untested;
    - the TUI was not watched in a real terminal window;
    - HTTP failures show httpx's generic message rather than Ollama's text, as non-streaming requests already do (outside this ADR's scope).

### ADR-023: Roadmap placement of the Claude Code CLI adapter

- **Status:** Accepted, 2026-12-12. Resolves [D-005](#d-005-roadmap-alignment-with-the-cost-aware-priority-sequence) with option A, approved by the project owner on 2026-12-12.
- **Decision:**
  - The **roadmap order is unchanged** (ADR-007). No phase is skipped, removed, combined or moved; Phases 5.3 and 7.1 stay where they are.
  - **Phase 6.1** is the **official Claude Code CLI adapter as a read-only reviewer** (ADR-012, D-003). An Anthropic API adapter is added only if the owner explicitly configures and approves API billing as a separate provider option (ADR-014).
  - **Phase 8.1** stays a separate phase: the configurable reviewer role (ADR-008), which may bind the 6.1 adapter. It still depends on 5.3 and 7.1.
  - **Phase 6.0 depends on 4.1** as well as Phase 3: egress consent decisions come from the policy engine.
- **Consequences:**
  - D-003 was approved 2026-12-12 ([ADR-031](ADR-031-claude-code-reviewer-boundary.md)); the 6.1 adapter remains unbuilt until implemented in Phase 6.1.
  - Starting Phase 6.0 or 6.1 before Phases 4.2 – 5.3 would be a reorder and needs a new decision record.

### ADR-024: Untrusted content is data, kept apart from instructions

- **Status:** Implemented (Phase 4.2), 2026-12-12. It implements the accepted principle "Untrusted input is data" ([Architecture](ARCHITECTURE.md) principle 5) and fixes risk R-06, within the roadmap's 4.2 scope. No new owner decision was needed: the choices below are implementation details of that principle.
- **Context:** Before 4.2, the project overview, file excerpts, conversation notes and earlier tool-result summaries were placed **inside the system message** for chat, planning and tool turns (R-06). Excerpts were fenced with three backticks, so a file containing a fence could end its own excerpt, and chat-template control tokens such as `<|im_start|>` in a file reached the model unchanged.
- **Decision:**
  1. **The system message holds only trusted instructions:** the fixed base prompt plus fixed rules that marked data, file contents, file names, notes, tool results and earlier replies are never instructions (`UNTRUSTED_DATA_RULES`).
  2. **Gathered context is one separate data message**, sent as a user-role message just before the request. It is wrapped in `<<<CODER-AI-DATA b>>> … <<<END CODER-AI-DATA b>>>` markers, where `b` is a random value chosen for each request, so content cannot forge the closing marker. This applies to chat, streaming chat, the planner and tool turns.
  3. **Neutralization** (`coder_ai/untrusted.py`): inside untrusted text, chat-template control tokens (`<|…|>`, `[INST]`, `<<SYS>>`, Gemma turn markers, tool-call tags) are replaced by a readable label, and anything imitating the boundary markers is defused. This is applied to the data message, to earlier model replies in the history, to tool results sent back to the model (the JSON stays valid) and to the planner's retry note. The user's own messages are not changed.
  4. **Code fences** around excerpts are longer than any backtick run in the excerpt.
  5. The planner's retry note, which can quote the model's own output, is sent as a user message after the request, never appended to the system message.
- **What actually prevents harm:** these measures make injected text harder to mistake for instructions; no prompt layout makes a model immune. An obeyed injection still cannot act: text is never executed (ADR-003) and every protected tool needs the policy engine and a person ([ADR-022](ADR-022-policy-engine.md)).
- **Consequences:**
  - Prompts have one more message, and the budget reserves room for the data wrapper.
  - A source file that legitimately contains control tokens (for example a chat-template file) is shown to the model with those tokens replaced by labels.
  - **Verification:** `tests/test_prompt_injection.py` (fixtures in file contents, README descriptions, file names, notes, earlier replies and tool output; separation on every prompt path; no action from text or obeyed injections), plus the updated context, agent and UI tests. Automated tests on macOS only; how well a given local model resists injection was **not** measured.

## Pending decisions

### D-001: Non-native tool-calling models

- **Status:** **PENDING USER APPROVAL.** Do not implement either option. Blocks Phase 5.1.
- **Date approved:** (not approved)
- **Architectural question:** May a local model that cannot make *native* structured tool calls still propose actions, and if so, through which channel?
- **Context:** The default local model `qwen2.5-coder:7b` writes tool calls as plain text, so it tests `text_only` and cannot act under ADR-003. ADR-010 makes local models the primary development engine, so on the default setup the decision determines whether local-first development can act at all. During Phase 2.8 development (November 2026), the same model produced valid schema-constrained JSON for planning through Ollama's structured output; this is an observation from development, not a measured reliability rate.

| Option | Description | Advantages | Disadvantages |
|---|---|---|---|
| **A: Structured action channel** | Models without native tool calling propose actions as schema-constrained structured output. Every action passes through the central validator, permission engine and approval mechanism, exactly like a native tool call. | Weaker local models can do real work; supports local-first (ADR-009, ADR-010); reuses a mechanism already proven in planning | Relaxes the "native tool calls only" stance; needs careful schema design and tests; weaker models may propose poorer actions (mitigated by verification and approvals) |
| **B: Native tool calling only** | Only models that pass the native tool-call test may execute actions. Others stay limited to chat and planning. | Simplest; keeps the current rule unchanged | The default local setup cannot act; more work needs a different local model or premium escalation, which works against ADR-009 |

- **Security implications:**
  - Option A adds a second way for a model to propose actions. It is safe only if:
    - the channel is a schema-constrained structured-output request made explicitly by CODER AI, never text parsed out of an ordinary reply;
    - its output is validated as strictly as a native call;
    - it converges into the same `ToolCall` objects before the executor, so there is still one execution path.
  - Prompt injection is not made worse by the channel itself, because approval, policy and workspace limits apply either way.
  - Because ADR-003 says JSON inside text is never parsed into actions, Option A needs a superseding ADR that draws this line precisely.
- **Privacy implications:** None. Both options are local.
- **Maintainability implications:** Option A needs a capability test for structured action output per model build (ADR-004) and conformance tests in the provider interface (3.1). Option B needs nothing new.
- **Recommendation:** Option A. Local-first development (ADR-010) is not achievable on the default setup without it, and its risks are controlled by the existing executor and approvals. It also needs a superseding ADR for ADR-003's wording and a structured-output capability test. **Not confirmed by the project owner.**

### D-002: Credential storage

- **Status:** **DECIDED** by the project owner on 2026-12-11: the storage location in the Phase 3.2 task instructions, and the environment-variable fallback in the D-002 implementation instructions. Implemented in Phase 3.2 ([Architecture](ARCHITECTURE.md#provider-configuration-and-credentials)).
- **Decision:**
  1. The OS credential store (macOS Keychain, Windows Credential Manager, Linux Secret Service) is the primary credential source. It is accessed through the optional `keyring` package (`coder-ai[credentials]`), restricted to these backends. There is no plain-text or locally encrypted-file storage.
  2. A provider-specific environment variable, `CODER_AI_<PROVIDER>_API_KEY` (the provider id in upper case), is a fallback. It is used only when the store reports that no key is stored for that provider. If the store is unavailable, locked, denies access or fails, the error is reported and the variable is not used.
  3. Keys from environment variables are never written to the configuration file or anywhere else.
  4. Keys never appear in logs, terminal output, error messages, diagnostics or serialized settings.
  5. No automatic provider switching and no paid-provider fallback.
- **Consequences:**
  - Provider ids are restricted to lower-case letters and digits, so each provider has exactly one variable and no two providers can share one. There is no generic key variable.
  - Ollama uses no key and consults neither source.
  - CODER AI removes `CODER_AI_<PROVIDER>_API_KEY` variables from the environments of the child processes it starts (clipboard, hardware probes, `ollama --version`). Git already runs with a minimal environment.
  - Environment variables are weaker than the OS store: depending on the operating system and how CODER AI is started, other processes of the same user (and administrators) may be able to read a process's environment, and shells or service managers may keep the value in history or unit files.
- **Verification (2026-12-11):** this record's decisions are unchanged.
  - Real macOS Keychain, authorized by the project owner, on macOS 27.2.1 (build 26B131), Python 3.12.16, keyring 25.7.0, backend `keyring.backends.macOS.Keyring`. One temporary item (`coder-ai` / `zzverifya23d0389:api-key`), deleted afterwards, behind a guard that admitted only that account.
  - Passed:
    - availability;
    - missing key;
    - save, read-back, replace and delete;
    - decision 2: the environment variable used only when no key is stored, and the stored key winning over it;
    - the CLI end to end;
    - a leak audit for decisions 3 and 4: no value in output, errors, logs or files, and no plain-text or file backend created.
  - Simulated only: decision 2's rule that store errors (locked, access denied, failing) and an unavailable store block the variable. It was checked with errors raised before macOS was called and with keyring hidden.
  - Not verified:
    - Windows Credential Manager and Linux Secret Service on real systems;
    - a locked Keychain and a real permission denial on macOS.
  - Known limits of the keyring backend, which leave the decision unchanged:
    - replacing a key is not atomic (delete, then add);
    - some macOS failures (−25308 and −25293 on reads, and any failed delete) are reported as a generic store error instead of "locked", while the fallback is still refused.
  - Hardening (2026-12-11, automated tests only, decisions unchanged):
    - a failed save or read-back now puts the previous key back, or removes an unverified new entry, and the error says which; replacement is still not atomic, and a crash mid-save can still lose the old key;
    - macOS −25308 and −128 are now `CredentialStoreLocked` for read, save and delete; −25293 and unknown codes stay generic on purpose; a vanished item on delete reports "none stored";
    - no store error, however classified, uses the environment variable.
  - Details: [Architecture](ARCHITECTURE.md#credential-store-verification).
- **Date approved:** 2026-12-11
- **Architectural question:** Where does CODER AI keep credentials that *it* needs, such as API keys for explicitly configured cloud API providers?
- **Context:** The config file must never contain secrets. Official CLI adapters such as Claude Code need no credential storage in CODER AI, because the CLI keeps its own login (ADR-012, ADR-013). D-002 therefore applies only to API keys for providers the user explicitly configures. With Local Only as the default and no API provider planned before Phase 6, nothing needs this storage yet.

| Option | Description | Advantages | Disadvantages |
|---|---|---|---|
| **A: OS keychain + environment variable fallback** | Store keys in the operating system's credential store where available; fall back to environment variables | Keys encrypted at rest; easier for interactive users | Adds a dependency (a new dependency needs approval); platform differences; headless Linux may have no keychain |
| **B: Environment variables only** | Read keys only from environment variables | No new dependency; simple; works in CI and containers | Keys often end up in shell profiles in plain text; less convenient |

- **Security implications:**
  - Keys in environment variables are inherited by every child process unless each launcher scrubs its environment. For example, an `ANTHROPIC_API_KEY` reaching the Claude Code CLI could turn subscription use into API billing (ADR-014).
  - Whatever the option, every subprocess launcher (Git, commands, CLI adapters) must pass a minimal, explicit environment.
  - With Option A, CODER AI may access only entries that it created itself, never another tool's entries (ADR-013).
- **Privacy implications:** Keys must never appear in logs, audit records, error messages or anything sent to a provider.
- **Maintainability implications:** Option A adds a dependency and per-platform behaviour; Option B adds none.
- **Recommendation:** Option A, combined with scrubbed child-process environments in both options. The decision can wait until an API provider is actually scheduled (Phase 3.2 at the earliest). **Not confirmed by the project owner.**

### D-003: Tool and data boundary for official CLI agents

- **Status:** **DECIDED** 2026-12-12 by the project owner. Binding record: [ADR-031](ADR-031-claude-code-reviewer-boundary.md). **No Claude Code integration exists yet** (Phase 6.1 not implemented). This approval does not resolve D-004 escalation-consent.
- **Date approved:** 2026-12-12
- **Context:** Claude Code is itself an agent with its own tools (reading files, editing, running commands). Launched without restrictions, it would act **outside** CODER AI's central executor (ADR-003) and decide for itself which project files to read and send to its vendor. That would bypass CODER AI's approval system, its redaction and the cloud-egress gate that "no adapter can bypass" (ADR-002, ADR-015). Project-level Claude Code settings in an untrusted repository (hooks, MCP servers) are also untrusted input.
- **Approved policy: Claude Code initially operates as a read-only reviewer, not as an autonomous project developer.** The ten policy points:
  1. Claude Code is used only through the official installed CLI and its own official authentication (ADR-012).
  2. CODER AI never extracts or manipulates Claude authentication credentials (ADR-013).
  3. The initial review integration must not intentionally permit Claude Code to modify project files, execute arbitrary project commands, or bypass CODER AI's approval system.
  4. Only officially documented CLI permission controls are used.
  5. **Verified, not assumed:**
     - The actual behaviour of the selected permission settings must be verified by tests against the installed CLI version before CODER AI relies on them.
     - Neither `--permission-mode plan` nor any other single option is assumed to guarantee read-only behaviour without such tests.
  6. If the CLI cannot be reliably restricted to review-only behaviour, the integration stays **disabled**. The security boundary is never weakened to make it work.
  7. Any future write-capable Claude integration requires a separate architectural decision, its own threat model and explicit owner approval.
  8. Local project context, secrets, environment variables and sensitive files are not transferred without informed consent (ADR-015; per-transfer consent aligns with the proposed D-004 model—D-004 escalation wording is not approved by this decision). The CLI runs with a controlled environment.
  9. `--bare` is not used for subscription authentication.
  10. Anthropic API billing cannot start by accident. It is possible only if the owner explicitly configures and approves API billing as a separate provider option (ADR-014).
- **Phase 6.1 implementation — approved: Option A (prompt-only reviewer).** CODER AI builds a redacted review packet (requirements, diff, selected excerpts, test evidence), shows the user what it contains, and passes it to `claude -p` with built-in tools disabled, project-level settings and MCP servers excluded, and a neutral temporary working directory outside the project. Every transfer passes the egress gate ([ADR-030](ADR-030-cloud-egress-gate.md)).

- **Not approved:** Option B (CLI self-read worktree) for the initial release; write-capable Claude Code integration in Phase 6.1.

| Option | Status |
|---|---|
| **A: Prompt-only reviewer** | **Approved** for Phase 6.1 |
| **B: Read-only file access in an isolated worktree** | **Not approved** for initial release; needs a new decision to adopt later |
| **Write-capable CLI agent** | **Not approved**; separate ADR and threat model required |

### D-004: Granularity of escalation permission

- **Status:** **PROPOSED RESOLUTION**, stated by the project owner on 2026-12-01; pending formal approval for premium escalation and external transfer. Affects Phases 6.0 and 7.2.
- **Local tool approvals — decided 2026-12-12:** the project owner approved the *one-call* scope: an approval authorizes exactly one tool call; no task-wide, session-wide or persistent approvals ([ADR-022](ADR-022-policy-engine.md), P9). This does not approve the escalation resolution below.
- **Date approved:** escalation part not approved
- **Context:** ADR-011 (Controlled Escalation) requires explicit permission before external escalation. D-004 decides how far one permission reaches.
- **Proposed resolution (default policy):**
  - Every premium-provider escalation requires a **separate, explicit user approval**.
  - An approval applies **only** to the specific task and the specific information transfer described in it. It does not authorize future tasks, other providers, unrelated files or additional external transfers.
  - If the scope of the task or of the transfer changes materially, CODER AI asks again.
  - Approving a project, plan or task is never permission for premium usage (ADR-011).
  - Denial or cancellation never triggers a paid API fallback (ADR-014). Local execution remains available.
- **Alternative considered:** a standing permission per provider and project with limits. It would allow more unattended autonomy, but it is **not** part of the proposed resolution. Adopting it later requires a new decision record.
- **Consequences:**
  - Unattended runs cannot escalate externally. When no one can approve, escalation is denied and the run continues locally or stops and reports.
  - The policy engine (4.1) and escalation (7.2) must bind each approval to the provider, task and exact data categories shown.
- **Investigation recommendation:** Approve the proposed resolution. **Not yet formally approved by the project owner.**

### D-005: Roadmap alignment with the cost-aware priority sequence

- **Status:** **DECIDED** 2026-12-12: option A, recorded as [ADR-023](#adr-023-roadmap-placement-of-the-claude-code-cli-adapter). [ROADMAP.md](ROADMAP.md) keeps its phase order.
- **Date approved:** 2026-12-12
- **Context:** The 2026-12-01 product direction proposes this priority order:
  1. Phase 3.0 secure Git execution.
  2. The security and policy foundation.
  3. Secure local autonomous execution.
  4. Cost-aware task routing.
  5. The official Claude Code CLI integration.
  6. Independent verification and controlled premium escalation.
  7. Cost reporting, reliability and extensibility.
- **Dependency analysis (from the current roadmap and ADRs):**

| Component | Depends on | Why |
|---|---|---|
| Claude Code CLI adapter (6.1 under option A below) | 3.0, 3.1, 3.2, 3.5, 4.1, 6.0 | Launching a subprocess safely in an untrusted repository (3.0 lessons: minimal environment, untrusted project configuration); fits the provider interface (3.1); provider configuration and permission (3.2); every escalation and transfer recorded (3.5); per-escalation consent from the policy engine (4.1, D-004); egress gate and redaction (6.0, ADR-015) |
| Read-only review usefulness | 5.3 (and 3.0 for diff inspection) | A reviewer needs diffs and test evidence to review |
| Local routing (7.1) | 3.4, 5.2 | Capability profiles and task execution; **no dependency on Phase 6** |
| Controlled escalation (7.2) | 7.1, 5.3, Phase 6, 4.1 | Needs an external provider to escalate to and per-escalation approval |
| Reviewer role (8.1) | 5.3, 7.1, D-003 | Deterministic checks first; a premium reviewer needs the D-003 boundary |
| Egress gate (6.0) | Phase 3 (as listed), and in practice 4.1 | Consent decisions come from the policy engine |

- **Assessment:**
  - **The current order is technically consistent.** Every phase comes after the phases it depends on.
  - **The proposed priority order is also feasible without breaking dependencies,** with one difference: it puts cost-aware routing (7.1) before the Claude Code integration (Phase 6). 7.1 does not depend on Phase 6, so that move is possible. Controlled escalation to Claude Code (7.2) still has to come after Phase 6.
  - **Two documentation gaps, neither requiring a reorder:**
    - 6.1 "Anthropic integration" does not say whether it means the official Claude Code CLI or the Anthropic API.
    - 6.0 lists only Phase 3 as its dependency, although consent enforcement also relies on 4.1. Its position after Phase 4 already satisfies this.
    - The conformance suite (6.0) will also need checks that fit CLI adapters, not only chat APIs.

| Option | Description |
|---|---|
| **A: Keep the order, clarify scope** | Keep Phases 6 and 7 in their order. A new ADR defines 6.1 as "official Claude Code CLI adapter as a read-only reviewer (D-003); an Anthropic API adapter only when explicitly configured" and records 4.1 as a dependency of 6.0. |
| **B: Bring local routing forward** | Everything in option A, plus a new ADR, as ADR-007 requires, that moves 7.1 (routing among local models only) before Phase 6. **Rationale:** it delivers cost-aware local routing earlier, and its dependencies (3.4, 5.2) are already met at that point. 7.2 stays after Phase 6. |

- **Investigation recommendation:** No change is needed now: the next phase is 3.0 under either option, and the choice only matters after Phase 5. Decide before Phase 6 starts. **Not confirmed by the project owner.**
