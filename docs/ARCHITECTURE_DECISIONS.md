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
| [D-001](#d-001-non-native-tool-calling-models) | Non-native tool-calling models | **PENDING USER APPROVAL** |
| [D-002](#d-002-credential-storage) | Credential storage | **PENDING USER APPROVAL** |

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
