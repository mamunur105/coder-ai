# Project Vision

> Canonical document. This file, not any chat history or local AI memory, is the source of truth for what CODER AI is meant to become. Related: [Architecture](ARCHITECTURE.md) · [Architecture decisions](ARCHITECTURE_DECISIONS.md) · [Roadmap](ROADMAP.md)

## Product identity

**CODER AI — A Local-First, Cost-Efficient, Autonomous AI Coding Platform.**

## Mission

CODER AI aims to be an autonomous software development platform that does as much development work as reasonably possible with **local AI models**, so that developers depend less on expensive cloud AI usage.

When a task is beyond what the local models can do, needs advanced reasoning or needs independent verification, CODER AI **may** use an optional premium AI provider. It does so only through an officially supported integration that the user has explicitly authorized (see [ADR-011](ARCHITECTURE_DECISIONS.md#adr-011-optional-premium-escalation-with-explicit-permission) and [ADR-012](ARCHITECTURE_DECISIONS.md#adr-012-official-claude-code-cli-integration)).

The platform must stay fully usable **without any premium subscription**. Its primary objective is to reduce AI development costs while keeping software quality, security, reliability and user control.

**Current reality (2026-12-12):** CODER AI is **pre-alpha** (`0.1.0.dev0`). Today it is a local-first coding terminal for Ollama, with read-only project tools, approved file create/replace/edit inside the project, a hardened read-only Git status, project context and memory, and planning plus task tracking. It does **not** yet execute plan tasks, delete files, roll back a write, run commands of the model's choosing (it starts only fixed commands, such as `git status`, hardware probes and clipboard helpers), route between models or talk to any premium or cloud provider. Everything below that goes beyond this is a goal, not a feature. See [Architecture: implementation status](ARCHITECTURE.md#implementation-status).

## Target users

- Developers who want an AI coding assistant that runs on their own hardware and keeps their code local by default.
- Individuals and teams who want to keep AI costs low and predictable, and use paid AI only where it clearly adds value.
- Developers who already have a premium AI subscription (for example Claude Code) and want to use it, through its official tools and their own account, as an optional reviewer or escalation path, not as the default engine.
- Contributors who want an open, extensible platform that is not tied to one model or vendor.

## Core product principles

| # | Principle | Meaning |
|---|---|---|
| P1 | **Local-first development** | Suitable local models do the work first. The application stays useful in Local Only mode. |
| P2 | **Cost-efficient AI usage** | Premium AI is used only when it is justified, and its usage is reported. No paid usage is ever activated automatically. |
| P3 | **Model and provider independence** | Models and providers are adapters behind a provider-neutral interface; capabilities are verified, never assumed. |
| P4 | **Autonomous but controlled development** | CODER AI can carry out approved work on its own, within the user's chosen autonomy level, permissions and safety policy. |
| P5 | **Secure execution and explicit permissions** | Every action goes through controlled execution services with workspace boundaries, validation, limits and approval where required. |
| P6 | **Independent verification** | The AI that made a change is never the only authority on whether it is correct. Objective test evidence comes first. |
| P7 | **Transparent AI usage and task reporting** | Users can see which model or provider did what, what ran, what was verified and what was used. |
| P8 | **Extensible open-source architecture** | New local models, providers and integrations fit in without rewriting the core. |
| P9 | **User ownership of credentials and subscriptions** | Users authenticate with their own accounts through official tools. CODER AI never extracts, stores or shares another tool's credentials. |
| P10 | **No mandatory premium AI subscription** | Every core workflow works with local models only. |

## Fundamental product requirements

These are product requirements, not optional future enhancements. Every design and implementation decision must remain compatible with them. They implement the principles above.

| # | Requirement | Meaning |
|---|---|---|
| 1 | **Provider independence** | Local chat uses **Ollama**; optional external assistance uses **official CLI agents** (Claude Code, OpenAI Codex, Gemini CLI) via dedicated adapters ([ADR-034](ADR-034-cli-first-external-agents.md), [AGENTS.md](../AGENTS.md)). Direct REST API adapters for those vendors are not part of the approved Phase 6 roadmap. |
| 2 | **Model agnosticism** | No dependency on a particular model or vendor. Changing models never requires changing the core architecture. Capabilities are discovered and verified, never assumed. |
| 3 | **Local-first** | Local models are the primary development engine and are preferred whenever they are suitable for the task. The application stays useful in Local Only mode. |
| 4 | **Premium and cloud are optional** | Premium and cloud providers are optional, explicitly configured and explicitly permitted. Escalation to them never happens silently, and no paid usage (including API billing) is ever activated automatically. |
| 5 | **Cost-aware routing** | Provider and model are selected from task requirements and verified capabilities: complexity, tool calling, structured output, context limits, reliability, latency, hardware, privacy, user permissions and measured usage. See [ADR-017](ARCHITECTURE_DECISIONS.md#adr-017-cost-aware-task-routing). |
| 6 | **Controlled Escalation** | Automatic routing, retries and switches between configured local models are permitted under the user's configured policy. Escalation to Claude Code or any other premium provider requires the user's explicit permission ([ADR-011](ARCHITECTURE_DECISIONS.md#adr-011-optional-premium-escalation-with-explicit-permission)). CODER AI first explains which provider, why, and what information would be transferred. Approving a project or plan is never permission for premium usage. If permission is denied, CODER AI continues locally or reports the limitation. Repeated identical failures never loop endlessly. If nothing eligible and permitted remains, the system stops safely and reports. |
| 7 | **Configurable supervisor and reviewer roles** | Supervisor and reviewer are roles that can be bound to any sufficiently capable provider, local or premium. No provider (including Claude) is hard-wired as supervisor. |
| 8 | **Autonomous coding, debugging, testing and review** | Within the limits of the user's chosen autonomy level and safety policy. |
| 9 | **Feedback-driven rework** | A reviewer can reject incomplete or incorrect work and must give actionable feedback that becomes a rework task. A reviewer does not modify source files unless the user explicitly authorizes it. |
| 10 | **Independent verification** | Deterministic tests and static analysis come first. AI review is never the only proof of correctness. Reviewers from a different provider are supported. See [ADR-016](ARCHITECTURE_DECISIONS.md#adr-016-independent-verification-and-definition-of-done). |
| 11 | **Safety, permissions, approval and transparency** | Project-scoped file access, controlled command execution, approval according to configurable policies, change tracking and rollback, audit logs. Enforcement happens at the execution layer, never only through instructions to a model. |
| 12 | **Extensibility** | Future local models, CLI tools, cloud providers and provider-specific capabilities fit in without coupling them to the core. |
| 13 | **Transparent reporting** | Every task ends with a report of what was requested, what was done, which model or provider did it, files changed, commands and tests run, verification results, reviewer findings, remaining issues and premium usage where it can be measured. Unverified work is never reported as completed. |

## The intended development workflow

This is the target workflow. Most of it is planned; [Architecture](ARCHITECTURE.md#target-development-workflow-planned) maps each step to components and phases.

1. **Project understanding:** inspect structure, languages, frameworks, dependencies, configuration, documentation and conventions, respecting ignored files and secret-handling rules. *(Largely implemented: project context, Phase 2.7.)*
2. **Task planning:** understand the requested outcome, break it into tasks with dependencies, risks and expected file changes, ask for clarification when needed, and present the plan for the user's approval. *(Implemented: Phase 2.8.)*
3. **Local-first development:** a suitable local model writes, edits, explores, debugs, refactors, writes tests, analyses test failures and documents, as far as its **verified** capabilities allow. Tool use is enabled only for models that pass the capability test.
4. **Secure execution:** approved operations run only through controlled execution services, never through unrestricted shell access.
5. **Local verification:** tests, linting, type checking, build checks, relevant security checks and a Git diff review. Successful command execution is not the same as verified task completion.
6. **Optional premium assistance (Controlled Escalation):** when local models cannot solve a problem adequately (complex debugging, difficult architecture decisions, security-sensitive review, repeated local failures, final independent verification), CODER AI may **ask** to use an approved premium provider. It explains what would be sent and why, and it never escalates silently. Each escalation needs its own approval (proposed in [D-004](ARCHITECTURE_DECISIONS.md#d-004-granularity-of-escalation-permission)).
7. **Independent verification:** objective evidence and, where policy requires, an independent reviewer that inspects requirements, changed files, the diff, test evidence, security implications, architectural consistency and regressions.
8. **Final report:** see requirement 13.

## Premium AI and Claude Code

Premium AI is optional. When the user chooses to use Claude, the intended integration is the **official Claude Code CLI**, launched as a subprocess under the user's own login ([ADR-012](ARCHITECTURE_DECISIONS.md#adr-012-official-claude-code-cli-integration)):

- CODER AI owns the CLI integration; **Claude Code owns authentication**. Users log in through Claude Code's own official flow.
- Official CLI agents (Claude Code, OpenAI Codex, future Gemini CLI) act only as **read-only reviewers** unless a future ADR explicitly expands scope ([ADR-034](ADR-034-cli-first-external-agents.md)). Claude Code is governed by [D-003](ARCHITECTURE_DECISIONS.md#d-003-tool-and-data-boundary-for-official-cli-agents) / [ADR-031](ADR-031-claude-code-reviewer-boundary.md); Codex by [ADR-035](ADR-035-openai-codex-cli-adapter.md). If a CLI cannot be reliably restricted, its integration stays disabled.
- CODER AI never asks for a Claude password and never reads, copies, exports or reuses Claude Code tokens, Keychain entries or internal authentication files ([ADR-013](ARCHITECTURE_DECISIONS.md#adr-013-no-credential-extraction-or-unofficial-authentication)).
- CODER AI never turns a subscription login into API usage and never falls back to the Anthropic API automatically ([ADR-014](ARCHITECTURE_DECISIONS.md#adr-014-no-automatic-paid-api-fallback)).
- Subscriptions such as Claude Pro are **not unlimited**. Usage limits (for example per session and per week) are set by the provider, can change, and cannot be bypassed, extended or reset by CODER AI. When Claude Code is unavailable, CODER AI continues with local models.
- Each user authenticates with their own account. CODER AI never shares credentials or proxies one user's subscription to others.
- Which features a subscription includes is decided by the provider's current terms and documentation, not by CODER AI.

## Long-term goals

- Most routine development work done locally, on the user's hardware, at no marginal AI cost.
- Measured, reported premium usage that the user can understand and control.
- Reliable autonomy: approved plans carried out end to end, with verification, review and safe stopping.
- A provider ecosystem that grows through adapters and conformance tests, not core rewrites.

## Clarification: "self-improving"

"Self-improving" means the platform benefits over time from better models, providers, adapters and capabilities. It does **not** authorize uncontrolled self-modification: CODER AI must never change its own code, policies, permissions or configuration on its own authority.

## Non-negotiable safety constraints

These hold in every phase and every autonomy level:

- Model output (text) is never executed. Actions only happen through the central, validated executor.
- Project files, project configuration (including Git and tool configuration) and tool outputs are untrusted input.
- File access is limited to the project workspace, enforced in code.
- Writes, deletions and risky commands follow the configured approval policy. Where nobody can answer, protected actions are denied. No silent destructive operations.
- No unrestricted model-generated shell commands and no hidden execution.
- Secrets are never written to the config file and are redacted before anything is stored or sent to any external provider.
- **No external data transfer without explicit, informed consent** ([ADR-015](ARCHITECTURE_DECISIONS.md#adr-015-explicit-consent-for-external-data-transfer)), and no automatic premium or paid API usage. Approving a project, plan or task never implies permission for premium usage or external transfer.
- **No credential extraction**: CODER AI never reads another tool's tokens, Keychain entries or authentication files.
- **Git commits and pushes are never made autonomously.** They require explicit user authorization.
- No model downloads, installs or cloud use without the user's explicit consent, and user-installed Ollama models are never deleted.
- Security tests are never weakened to make an implementation pass.
