# Architecture

> Canonical document. Related: [Vision](PROJECT_VISION.md) · [Architecture decisions](ARCHITECTURE_DECISIONS.md) · [Roadmap](ROADMAP.md)
>
> Findings below come from a read-only architecture investigation on 2026-11-29 (after Phase 2.8, commit `4f5c3cd`), verified against source code and Git history, and were updated on 2026-12-01 for the product-direction alignment ([ADR-009 to ADR-017](ARCHITECTURE_DECISIONS.md#index)). Sections marked "planned" describe the target design, not existing code.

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
| Tool-calling capability gate (per model build) | Implemented | `tools/capability.py`, keyed by Ollama digest |
| Approval dialog (reject by default) | Implemented, **unused** | `ui/approval.py`. No tool needs approval yet |
| Permission levels for write / command / external | Partial | Defined in `tools/permissions.py`, fixed in code, no tool uses them |
| Project context, retrieval, budget, conversation memory, redaction | Implemented | `context/` |
| Planning and task tracking | Implemented | `agent/`. Tasks are tracked, **not executed** |
| Retries | Partial | One corrective planner retry; per-turn tool limits. No cross-provider retry |
| External supervisor | Partial (placeholder) | Status line shows "Not configured" |
| Logging | Partial | Log folder is created; nothing is written |
| Provider-neutral interface | Planned (3.1) | |
| Provider configuration, credentials | Planned (3.2) | Storage approach: pending decision D-002 |
| Streaming | Planned (3.3) | |
| Model registry, model selector in UI | Planned (3.4) | |
| Audit journal | Planned (3.5) | |
| Policy engine, prompt-injection hardening | Planned (4.1, 4.2) | |
| File write/edit tools, rollback | Planned (4.3, 4.4) | |
| Command execution, isolation | Planned (4.5, 4.6 optional) | |
| Actions for models without native tool calling | Pending decision D-001 (5.1) | |
| Task execution, deterministic verification | Planned (5.2, 5.3) | |
| Secure Git invocation (untrusted repository configuration) | Planned (3.0) | See R-05 |
| Official CLI adapter: Claude Code (read-only reviewer) | Planned ([ADR-012](ARCHITECTURE_DECISIONS.md#adr-012-official-claude-code-cli-integration)) | Phase placement pending D-005; boundary is the proposed resolution of D-003 (not yet approved). No code exists |
| Anthropic, OpenAI, Gemini API adapters | Planned (6.x) | Only when explicitly configured. No cloud code exists |
| Cost-aware routing, escalation, usage reporting | Planned (7.x, [ADR-017](ARCHITECTURE_DECISIONS.md#adr-017-cost-aware-task-routing)) | |
| Reviewer, supervisor, multi-task coordination | Planned (8.x) | |
| Autonomy levels, crash recovery | Planned (9.1) | |
| PyPI / Homebrew | Planned (10.x) | |

## Components to preserve and generalize

| Component | Keep | Generalize |
|---|---|---|
| `ToolSpec`, `ToolRegistry`, `ToolExecutor`, `TurnLimits` | Validation, single execution path, limits | Provider-neutral tool definitions (wire format moves into the adapter); configurable policies |
| `Workspace` | Read boundary, symlink and secret rules | Safe writes (Phase 4.3) |
| `CapabilityGate`, `ValidationStore` | Empirical testing, results per build | Key by provider + model + build/version + protocol |
| `context/` | Scan, retrieval, budget, memory, redaction | Context window from the provider interface; untrusted content separated from system instructions |
| `agent/` | Plan schema, validator, dependency graph, approval, replanning | Execution fields on tasks (attempts, assignee, changeset, verification) |
| Approval UI | Reject by default, typed confirmation for destructive actions | Driven by the policy engine; diff previews |
| `hardware/`, `compatibility/`, `models/` | As is | Become the local-provider part of the model registry |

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

## Cost-aware routing (planned)

Defined by [ADR-017](ARCHITECTURE_DECISIONS.md#adr-017-cost-aware-task-routing).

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
- **Role:** initially a **read-only reviewer only**, never an autonomous developer of the project. This is the proposed resolution of [D-003](ARCHITECTURE_DECISIONS.md#d-003-tool-and-data-boundary-for-official-cli-agents), not yet formally approved and not implemented. The review integration must not intentionally let Claude Code modify project files, run arbitrary project commands or bypass CODER AI's approvals. A write-capable integration would need its own decision record, threat model and owner approval.
- **Invocation:**
  - Non-interactive mode (`claude -p`), argument arrays, an explicit working directory, timeouts, output limits, no session persistence where available.
  - Only officially documented permission controls.
  - Never `--bare` for subscription use, because that mode uses API-key authentication only.
- **Restrictions are tested, not assumed:**
  - The actual behaviour of the chosen permission settings must be verified by tests against the installed CLI version before CODER AI relies on it. `--permission-mode plan`, or any other single option, is not assumed to guarantee read-only behaviour.
  - If review-only behaviour cannot be ensured reliably, the integration stays disabled.
- **Environment:** a controlled environment that does not pass API-key variables (such as `ANTHROPIC_API_KEY`) unless the user explicitly configured API billing, so subscription use can never silently become API billing.
- **Untrusted project configuration:** project-level Claude Code settings, hooks and MCP server definitions in the repository are not loaded for CODER AI's calls.
- **Tool and data boundary:**
  - The recommended first implementation is a prompt-only reviewer: built-in tools disabled, with CODER AI building a redacted review packet that the user sees and approves.
  - Project context, secrets, environment variables and sensitive files are never transferred without informed consent.
- **Limits:** subscription usage limits belong to the provider. When the CLI reports a limit or is unavailable, the router marks it unavailable and continues locally. There is no automatic API fallback.
- **Distribution:** no shared credentials, and no proxying of one user's subscription to other users.

All CLI flags must be re-verified against the official documentation of the installed version when the adapter is built.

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
| R-01 | `OllamaClient` is imported directly by about 15 modules (CLI, UI, tools, setup, models) | New providers would touch many unrelated files | 3.1 |
| R-02 | Ollama's tool wire format is in core code (`ToolSpec.to_ollama`, `ToolRegistry.ollama_definitions`, `tools/calls.py`) | Tool calling is tied to one provider | 3.1 |
| R-03 | The context window comes from Ollama `/api/ps` / `/api/show`; structured output uses Ollama's `format`; capability identity uses the Ollama digest; errors are Ollama-specific | Needs provider-neutral contracts for context limits, structured output, capability identity and normalized errors | 3.1, 3.4 |
| R-04 | The default model `qwen2.5-coder:7b` tested `text_only` with Ollama 0.40.18, so project tools are disabled on the default setup | Native tool calling cannot be assumed for local workers | D-001, 5.1 |
| R-05 | `get_git_status` runs `git status` with the full process environment and without neutralizing repository-local configuration. It is also called by the automatic project-context scan (`context/project.py`), so it runs when CODER AI starts in a repository, whether or not the model may use tools. Verified on 2026-12-01 in isolated temporary repositories: `core.fsmonitor`, Git filter drivers, a submodule's own configuration, included configuration files and inherited `GIT_CONFIG_*` variables can make git run external programs | **Security (High):** starting CODER AI inside an untrusted repository can run a command chosen by that repository. Until this is fixed, do not start CODER AI in repositories you do not trust | 3.0 |
| R-06 | Project excerpts, overview and memory are placed inside the system message (`context/builder.py`, `tools/session.py`) | Prompt injection from project files | 4.2 |
| R-07 | Tool timeouts cannot stop a worker thread | A command tool could hang or run away | 4.5 |
| R-08 | Path checks resolve, then use the path | Check/use race (TOCTOU) once writes exist | 4.3 |
| R-09 | No audit log; the log folder is never written | No trace of AI actions | 3.5 |
| R-10 | No write tools, command execution, rollback, task execution, reviewer, supervisor or routing exist | The vision depends on several missing layers; the roadmap orders them by dependency | 4–8 |
| R-11 | Cloud handoffs will contain project content | Sensitive data must be redacted and egress explicitly permitted | 6.0 |
| R-12 | The test suite could not be run during the 2026-11-29 investigation (no environment with dependencies). It has since been run on the project owner's macOS machine with Python 3.12 (452 tests passed on the committed code) | A documented, reproducible environment for other contributors is still missing | 3.0 |
| R-13 | Official CLI agents such as Claude Code have their own tools and read files themselves; project-level CLI configuration (settings, hooks, MCP servers) in an untrusted repository is untrusted input; CLI tools may switch to API-key billing when such a key is in their environment | Bypassing the executor, the egress gate or the "no automatic paid API" rule if launched carelessly. CLI permission modes are vendor-controlled and can change between versions, so they must be re-tested for every supported version | D-003, ADR-012, ADR-014 |

### Known documentation inaccuracies (to fix in Phase 3.0)

- README "Known limitations" says each prompt is sent on its own and the model does not see earlier turns. Since Phase 2.7 this is only true when no project context is available (for example, when started in the home folder); otherwise recent conversation history is included.

## Invariants every change must keep

- All existing tests stay green.
- Model text is never executed.
- Approval rejects by default; no person available means deny.
- No autonomous Git commits or pushes.
- No cloud traffic in Local Only mode, and no external data transfer without consent.
- No automatic premium or paid API usage; no credential extraction.
- No premium subscription is required for any core workflow.
- Security tests are never weakened to make an implementation pass.
