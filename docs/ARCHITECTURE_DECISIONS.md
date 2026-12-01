# Architecture Decisions

> Canonical decision record. Related: [Vision](PROJECT_VISION.md) · [Architecture](ARCHITECTURE.md) · [Roadmap](ROADMAP.md)
>
> Statuses: **Accepted** = approved by the project owner · **Implemented** = accepted and in code · **PENDING USER APPROVAL** = not decided; do not implement either option. A decision is only approved when the project owner says so; record the date here when that happens. To change an accepted decision, add a new record that supersedes it.

## Index

| ID | Title | Status |
|---|---|---|
| [ADR-001](#adr-001-provider-independence-through-adapters) | Provider independence through adapters | Accepted (product requirement) |
| [ADR-002](#adr-002-local-first-cloud-optional) | Local-first, cloud-optional | Accepted (product requirement) |
| [ADR-003](#adr-003-actions-only-through-the-central-executor) | Actions only through the central executor; text is never executed | Implemented (Phase 2.5) |
| [ADR-004](#adr-004-capabilities-are-verified-empirically) | Capabilities are verified empirically | Implemented (Phase 2.6) |
| [ADR-005](#adr-005-plans-need-user-approval) | Plans need user approval | Implemented (Phase 2.8) |
| [ADR-006](#adr-006-no-autonomous-git-commits-or-pushes) | No autonomous Git commits or pushes | Accepted (product requirement) |
| [ADR-007](#adr-007-modify-the-roadmap-rather-than-redesign) | Modify the roadmap rather than redesign | Accepted as documented direction |
| [ADR-008](#adr-008-configurable-roles-for-supervisor-and-reviewer) | Configurable roles for supervisor and reviewer | Accepted (product requirement) |
| [ADR-009](#adr-009-local-first-cost-efficient-model-strategy) | Local-first, cost-efficient model strategy | Accepted, 2026-12-01 |
| [ADR-010](#adr-010-local-models-are-the-primary-development-engine) | Local models are the primary development engine | Accepted, 2026-12-01 |
| [ADR-011](#adr-011-optional-premium-escalation-with-explicit-permission) | Optional premium escalation with explicit permission | Accepted, 2026-12-01 |
| [ADR-012](#adr-012-official-claude-code-cli-integration) | Official Claude Code CLI integration | Accepted, 2026-12-01 (direction; phase placement pending D-005) |
| [ADR-013](#adr-013-no-credential-extraction-or-unofficial-authentication) | No credential extraction or unofficial authentication | Accepted, 2026-12-01 |
| [ADR-014](#adr-014-no-automatic-paid-api-fallback) | No automatic Anthropic API (or other paid API) fallback | Accepted, 2026-12-01 |
| [ADR-015](#adr-015-explicit-consent-for-external-data-transfer) | Explicit consent for external data transfer | Accepted, 2026-12-01 |
| [ADR-016](#adr-016-independent-verification-and-definition-of-done) | Independent verification and definition of done | Accepted, 2026-12-01 |
| [ADR-017](#adr-017-cost-aware-task-routing) | Cost-aware task routing | Accepted as an architectural goal, 2026-12-01 |
| [D-001](#d-001-non-native-tool-calling-models) | Non-native tool-calling models | **PENDING USER APPROVAL** |
| [D-002](#d-002-credential-storage) | Credential storage | **PENDING USER APPROVAL** |
| [D-003](#d-003-tool-and-data-boundary-for-official-cli-agents) | Tool and data boundary for official CLI agents such as Claude Code | **PENDING USER APPROVAL** |
| [D-004](#d-004-granularity-of-escalation-permission) | Granularity of escalation permission | **PENDING USER APPROVAL** |
| [D-005](#d-005-roadmap-alignment-with-the-cost-aware-priority-sequence) | Roadmap alignment with the cost-aware priority sequence | **PENDING USER APPROVAL** |

ADR-009 to ADR-017 were approved by the project owner in the product-direction alignment of 2026-12-01. None of them is implemented yet. They refine ADR-001, ADR-002 and ADR-008 and do not supersede any earlier decision. Where the new direction conflicts with an existing decision or with the roadmap order, the conflict is recorded as a pending decision (D-003 to D-005) instead of being resolved here.

## Accepted decisions

### ADR-001: Provider independence through adapters

- **Status:** Accepted, 2026-11-29 (stated as a fundamental product requirement). Not yet implemented.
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

- **Status:** Implemented for Ollama tool calling (Phase 2.6). Generalization planned (Phase 3.4).
- **Decision:** A capability counts only after a test for the exact model build. Metadata alone is not proof. Unknown values never improve a rating.
- **Consequences:** The capability record key will become provider + model + build/version + protocol.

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

- **Status:** Accepted, 2026-12-01. Not yet implemented (routing and escalation are Phase 7). The scope of a permission is pending decision D-004.
- **Decision:** Escalation to a premium or cloud provider is optional and never silent. CODER AI may *propose* escalation (for example for complex debugging, difficult architecture decisions, security-sensitive review, repeated local failures or final independent verification), but it requires the user's explicit permission before any external escalation. Retries and switches between local models may happen automatically within configured limits. When premium access is unavailable (not installed, not logged in, usage limit reached, not permitted), CODER AI continues with local models or stops safely and reports.
- **Consequences:** Clarifies requirement 6 of the [vision](PROJECT_VISION.md): "automatic escalation" applies between local models; external escalation needs permission.

### ADR-012: Official Claude Code CLI integration

- **Status:** Accepted as direction, 2026-12-01. Not implemented. Its roadmap placement is pending D-005, and its tool and data boundary is pending D-003.
- **Context:** Users may already have a Claude subscription and the official Claude Code terminal application. Using it through its official CLI avoids any handling of Claude credentials by CODER AI.
- **Decision:**
  - CODER AI supports an **official CLI adapter** category alongside model/API adapters. The first planned CLI adapter is Claude Code.
  - CODER AI detects whether the official `claude` executable is installed and launches it as a subprocess, using its documented non-interactive mode (`claude -p`) where appropriate.
  - The user logs in through Claude Code's own official flow. CODER AI reuses the existing login only by launching the official CLI normally.
  - Invocation uses argument arrays (never a shell), an explicit working directory, timeouts, output limits and the most restrictive documented permission settings that fit the task. Review tasks prefer a read-only workflow (for example `--permission-mode plan` and denied write or execution tools), and higher-risk reviews may use an isolated worktree.
  - Claude Code must never silently modify the working project during a review-only task.
  - CODER AI owns the CLI integration; **Claude Code owns authentication and the subscription**.
  - Each user uses their own installation and account. CODER AI never shares credentials or proxies one user's subscription to others.
  - CODER AI cannot bypass, extend or reset subscription usage limits and does not promise that a given plan includes any particular CLI usage. The provider's current terms and documentation decide.
- **Consequences:**
  - The adapter must follow official CLI documentation and tolerate version changes. Options observed in Claude Code 2.1.332's `claude --help` (for example `-p`, `--permission-mode`, `--tools`, `--allowedTools`/`--disallowedTools`, `--setting-sources`, `--no-session-persistence`, `--output-format`) must be re-verified when the adapter is implemented.
  - According to that help text, `--bare` authenticates only with `ANTHROPIC_API_KEY` or an API key helper and never reads the subscription login, so it must not be used for subscription-based use.
  - Project-level Claude Code configuration in an untrusted repository (settings, hooks, MCP servers) is untrusted input (see [Architecture R-13](ARCHITECTURE.md#known-architectural-risks-and-findings)).

### ADR-013: No credential extraction or unofficial authentication

- **Status:** Accepted, 2026-12-01. Holds today: CODER AI handles no third-party credentials.
- **Decision:** CODER AI never asks for a third-party password (including the user's Claude password) and never reads, extracts, copies, exports or reuses OAuth tokens, Keychain entries or internal authentication files of Claude Code or any other tool. It implements no unofficial authentication workaround and never converts a subscription login into an API key. Credentials that CODER AI itself needs in future (cloud API keys) follow D-002.

### ADR-014: No automatic paid API fallback

- **Status:** Accepted, 2026-12-01. Holds today: no cloud code exists.
- **Decision:** CODER AI never falls back to the Anthropic API, or any other paid API, automatically: not when Claude Code is unavailable, not when a subscription limit is reached, and not when a local model fails. API billing or any other paid usage requires explicit user configuration and authorization for that provider.
- **Consequences:** Claude Code can authenticate with an API key taken from its environment instead of the subscription login. The CLI adapter must therefore launch it with a controlled environment that does not pass API-key variables (such as `ANTHROPIC_API_KEY`) unless the user explicitly configured API billing for that adapter. This behaviour must be verified against current Claude Code documentation when the adapter is implemented.

### ADR-015: Explicit consent for external data transfer

- **Status:** Accepted, 2026-12-01. Refines ADR-002. Today nothing is sent anywhere except to the configured Ollama host.
- **Decision:** Project data (code, diffs, test output, context, conversation) is sent to an external provider, whether a cloud API or an official CLI tool that contacts its vendor, only with the user's explicit consent. The user can see what kind of data will be sent and to which provider. Sensitive content is redacted first. Local Only is the default.
- **Consequences:** The cloud-egress gate (Phase 6.0) must cover CLI adapters as well as API adapters. How this applies to a CLI agent that can read files by itself is pending D-003.

### ADR-016: Independent verification and definition of done

- **Status:** Accepted, 2026-12-01. Refines vision requirement 10 and the orchestration flow. Not yet implemented (Phases 5.3, 8).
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

## Pending decisions

### D-001: Non-native tool-calling models

- **Status:** **PENDING USER APPROVAL.** Do not implement either option. Blocks Phase 5.1.
- **Date approved:** (not approved)
- **Context:** The default local model `qwen2.5-coder:7b` writes tool calls as plain text, so it tests `text_only` and cannot act under ADR-003. The vision makes Ollama the primary local worker where it is suitable. The same model reliably produces schema-constrained JSON for planning through Ollama's structured output.

| Option | Description | Advantages | Disadvantages |
|---|---|---|---|
| **A: Structured action channel** | Models without native tool calling propose actions as schema-constrained structured output. Every action passes through the central validator, permission engine and approval mechanism, exactly like a native tool call. | Weaker local models can do real work; supports local-first; reuses a mechanism already proven in planning | Relaxes the "native tool calls only" stance; needs careful schema design and tests; weaker models may propose poorer actions (mitigated by verification and escalation) |
| **B: Native tool calling only** | Only models that pass the native tool-call test may execute actions. Others stay limited to chat and planning. | Simplest; keeps the current rule unchanged | The default local setup cannot act; more work escalates to cloud or needs a different local model |

- **Investigation recommendation:** Option A. **Not confirmed by the project owner.**

### D-002: Credential storage

- **Status:** **PENDING USER APPROVAL.** Do not implement either option. Affects Phase 3.2.
- **Date approved:** (not approved)
- **Context:** Cloud providers need API keys. The config file must never contain secrets.

| Option | Description | Advantages | Disadvantages |
|---|---|---|---|
| **A: OS keychain + environment variable fallback** | Store keys in the operating system's credential store where available; fall back to environment variables | Keys encrypted at rest; easier for interactive users | Adds a dependency (a new dependency needs approval); platform differences; headless Linux may have no keychain |
| **B: Environment variables only** | Read keys only from environment variables | No new dependency; simple; works in CI and containers | Keys often end up in shell profiles in plain text; less convenient |

- **Investigation recommendation:** Option A. **Not confirmed by the project owner.**
- **Note (2026-12-01):** Official CLI adapters such as Claude Code need no credential storage in CODER AI, because the CLI keeps its own login (ADR-012, ADR-013). D-002 applies only to credentials CODER AI itself would hold, such as cloud API keys.

### D-003: Tool and data boundary for official CLI agents

- **Status:** **PENDING USER APPROVAL.** Do not implement either option. Blocks the Claude Code CLI adapter (ADR-012).
- **Date approved:** (not approved)
- **Context:** Claude Code is itself an agent with its own tools (reading files, editing, running commands). If CODER AI launches it with those tools available, it acts **outside** CODER AI's central executor (ADR-003) and decides for itself which project files to read and send to its vendor. That would bypass CODER AI's redaction and the cloud-egress gate that "no adapter can bypass" (ADR-002, ADR-015). Project-level Claude Code settings in an untrusted repository (hooks, MCP servers) are also untrusted input.

| Option | Description | Advantages | Disadvantages |
|---|---|---|---|
| **A: Prompt-only reviewer** | CODER AI builds a redacted review packet (requirements, diff, selected excerpts, test evidence) and passes it to `claude -p` with all built-in tools disabled, project-level settings and MCP servers excluded, and a neutral working directory | All data leaving the machine passes CODER AI's consent and redaction; Claude Code cannot change anything; fits ADR-002/003/015 unchanged | The reviewer sees only what CODER AI selects; large reviews need careful packet design |
| **B: Read-only agent in an isolated worktree** | Claude Code runs in plan/read-only mode with write and execution tools denied, inside a disposable worktree that excludes secrets | The reviewer can explore the code itself | Claude Code, not CODER AI, chooses what is read and sent; redaction depends on what the worktree excludes; needs a new decision on how ADR-002's egress gate applies |

- **Investigation recommendation:** Option A as the default; Option B only as an explicit, per-review opt-in after the egress gate exists. **Not confirmed by the project owner.**

### D-004: Granularity of escalation permission

- **Status:** **PENDING USER APPROVAL.** Affects Phase 7.2.
- **Date approved:** (not approved)
- **Context:** ADR-011 requires explicit permission before external escalation, while vision requirement 6 describes escalation to a "permitted" provider. The scope of one permission is undecided.

| Option | Description | Advantages | Disadvantages |
|---|---|---|---|
| **A: Ask every time** | Each external escalation is a separate confirmation showing provider, reason and data categories | Maximum control and transparency | Interrupts autonomous runs; nobody available means no escalation |
| **B: Standing permission with limits** | The user grants permission per provider and project, with limits (for example number of escalations or data categories); each use is reported | Allows unattended autonomy within bounds | Less immediate control; needs careful limit design |

- **Investigation recommendation:** Option A by default, with Option B as an explicit opt-in. **Not confirmed by the project owner.**

### D-005: Roadmap alignment with the cost-aware priority sequence

- **Status:** **PENDING USER APPROVAL.** ADR-007 forbids reordering major phases without a new decision record, so [ROADMAP.md](ROADMAP.md) is unchanged until this is decided.
- **Date approved:** (not approved)
- **Context:** The 2026-12-01 product direction proposes this priority order:
  1. Phase 3.0 secure Git execution.
  2. The security and policy foundation.
  3. Secure local autonomous execution.
  4. Cost-aware task routing.
  5. The official Claude Code CLI integration.
  6. Independent verification and controlled premium escalation.
  7. Cost reporting, reliability and extensibility.

  The current roadmap differs in two ways:
  - **Routing comes after providers.** The roadmap places external providers (Phase 6) before routing (Phase 7). Phase 7.1 depends only on 3.4 and 5.2, so routing among local models could come before Phase 6; Phase 7.2 (escalation) depends on Phase 6.
  - **Phase 6.1 is undefined.** "Anthropic integration" does not say whether it means the official Claude Code CLI or the Anthropic API.

| Option | Description |
|---|---|
| **A: Keep the order, clarify scope** | Keep Phases 6 and 7 in their order. Define 6.1 as "official Claude Code CLI adapter; an Anthropic API adapter only when explicitly configured". |
| **B: Bring local routing forward** | A new decision record moves 7.1 (routing among local models) before Phase 6 and defines 6.1 as in option A. 7.2 stays after Phase 6. |

- **Investigation recommendation:** None. This is a product-priority choice for the project owner.
