# Project Vision

> Canonical document. This file, not any chat history or local AI memory, is the source of truth for what CODER AI is meant to become. Related: [Architecture](ARCHITECTURE.md) · [Architecture decisions](ARCHITECTURE_DECISIONS.md) · [Roadmap](ROADMAP.md)

## Long-term objective

**Build a provider-independent, model-agnostic, autonomous multi-provider AI coding platform.**

CODER AI is meant to become a unified development environment in which local and cloud AI providers work together to carry out software development tasks: investigation, planning, implementation, debugging, testing, review, regression checks and final reporting. The user stays in control throughout.

**Current reality (2026-11-29):** CODER AI is **pre-alpha**. Today it is a local-first coding terminal for Ollama, with read-only project tools, project context and memory, and planning plus task tracking. It does **not** yet execute tasks, edit files, run commands or talk to any cloud provider. See [Architecture: implementation status](ARCHITECTURE.md#implementation-status).

## Fundamental product requirements

These are product requirements, not optional future enhancements. Every design and implementation decision must remain compatible with them.

| # | Requirement | Meaning |
|---|---|---|
| 1 | **Provider independence** | Ollama, Anthropic Claude, OpenAI, Google Gemini and future providers are supported through adapters. Adding a provider means writing an adapter and passing the conformance tests, not rewriting the application. |
| 2 | **Model agnosticism** | No dependency on a particular model or vendor. Changing models never requires changing the core architecture. Capabilities are discovered and verified, never assumed. |
| 3 | **Local-first** | Local models are preferred when they are suitable for the task. The application stays useful in Local Only mode. |
| 4 | **Cloud-optional** | Cloud providers are optional, explicitly configured and explicitly permitted. Cloud escalation never happens silently. |
| 5 | **Intelligent routing** | Provider and model are selected from task requirements and model capabilities: tool calling, structured output, context limits, availability, cost and latency. |
| 6 | **Automatic escalation** | When a local model fails repeatedly, the task escalates to another permitted provider. Retry limits are configurable. Repeated identical failures escalate instead of retrying endlessly. If nothing eligible remains, the system stops safely and reports. |
| 7 | **Configurable supervisor and reviewer roles** | Supervisor and reviewer are roles that can be bound to any sufficiently capable provider. No provider (including Claude) is hard-wired as supervisor. |
| 8 | **Autonomous coding, debugging, testing and review** | Within the limits of the user's chosen autonomy level and safety policy. |
| 9 | **Feedback-driven rework** | A reviewer can reject incomplete or incorrect work and must give actionable feedback that becomes a rework task. |
| 10 | **Independent verification** | Deterministic tests and static analysis come first. AI review is never the only proof of correctness. Reviewers from a different provider are supported. |
| 11 | **Safety, permissions, approval and transparency** | Project-scoped file access, controlled command execution, approval according to configurable policies, change tracking and rollback, audit logs. Enforcement happens at the execution layer, never only through instructions to a model. |
| 12 | **Extensibility** | Future local models, cloud providers and provider-specific capabilities fit in without coupling them to the core. |

## Clarification: "self-improving"

"Self-improving" means the platform benefits over time from better models, providers, adapters and capabilities. It does **not** authorize uncontrolled self-modification: CODER AI must never change its own code, policies, permissions or configuration on its own authority.

## Non-negotiable safety constraints

These hold in every phase and every autonomy level:

- Model output (text) is never executed. Actions only happen through the central, validated executor.
- Project files and tool outputs are untrusted input (prompt injection).
- File access is limited to the project workspace, enforced in code.
- Writes, deletions and risky commands follow the configured approval policy. Where nobody can answer, protected actions are denied.
- Secrets are never written to the config file and are redacted before anything is stored or sent to a cloud provider.
- **Git commits and pushes are never made autonomously.** They require explicit user authorization.
- No model downloads, installs or cloud use without the user's explicit consent.
