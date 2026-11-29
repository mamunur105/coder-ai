# Architecture

> Canonical document. Related: [Vision](PROJECT_VISION.md) · [Architecture decisions](ARCHITECTURE_DECISIONS.md) · [Roadmap](ROADMAP.md)
>
> Findings below come from a read-only architecture investigation on 2026-11-29 (after Phase 2.8, commit `4f5c3cd`), verified against source code and Git history. "Target" sections describe the planned design, not existing code.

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
| Anthropic, OpenAI, Gemini adapters | Planned (6.x) | No cloud code exists |
| Routing, escalation | Planned (7.x) | |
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

## Target provider architecture (planned)

```
UI / CLI ── orchestration (router, escalation, roles) ── tools / executor ── workspace, policy
                     │
          provider-neutral interface
   (models, availability, capabilities, context window,
    chat, structured output, streaming, normalized errors)
                     │
   ┌─────────────┬───┴─────────┬──────────────┬──────────┐
 Ollama       Anthropic      OpenAI        Gemini     future
 adapter      adapter        adapter       adapter    adapters
```

Each adapter owns authentication, tool-format translation, structured output, context limits, rate-limit handling, retries with backoff and error normalization. Every adapter must pass a shared conformance test suite. Cloud adapters sit behind a cloud-egress gate (permission + redaction).

## Target orchestration flow (planned)

1. The user submits a request; a plan is created and approved (existing planner).
2. The router selects a provider and model per task: capability filter → constraints (Local Only, cost budget, context fit) → ranking. The decision and its reasons are recorded.
3. The worker acts only through the central executor.
4. Deterministic verification runs (tests, lint, a check that only the task's files changed).
5. The reviewer produces structured findings. It may use a different provider from the worker.
6. The supervisor accepts, or rejects with actionable feedback that becomes a rework task.
7. Failures are classified (provider error, invalid output, verification failure, review rejection, timeout, policy denial) and fingerprinted. Repeated identical failures or exhausted retry limits trigger escalation along a configured fallback chain.
8. A handoff carries the task, plan excerpt, diff so far, failure history and verification output, redacted before leaving the machine.
9. If no eligible provider remains or a budget is exhausted, the run stops safely and reports.
10. A task is complete only after verification passes and the review/supervision accepts it. Any user override is recorded.

Execution is sequential first. Parallel work is optional and only for tasks with disjoint files.

## Known architectural risks and findings

| ID | Finding (verified 2026-11-29) | Consequence | Addressed in |
|---|---|---|---|
| R-01 | `OllamaClient` is imported directly by about 15 modules (CLI, UI, tools, setup, models) | New providers would touch many unrelated files | 3.1 |
| R-02 | Ollama's tool wire format is in core code (`ToolSpec.to_ollama`, `ToolRegistry.ollama_definitions`, `tools/calls.py`) | Tool calling is tied to one provider | 3.1 |
| R-03 | The context window comes from Ollama `/api/ps` / `/api/show`; structured output uses Ollama's `format`; capability identity uses the Ollama digest; errors are Ollama-specific | Needs provider-neutral contracts for context limits, structured output, capability identity and normalized errors | 3.1, 3.4 |
| R-04 | The default model `qwen2.5-coder:7b` tested `text_only` with Ollama 0.40.18, so project tools are disabled on the default setup | Native tool calling cannot be assumed for local workers | D-001, 5.1 |
| R-05 | `get_git_status` runs `git status` in the project without overriding repository-local configuration such as `core.fsmonitor` | **Security:** an untrusted repository's `.git/config` could make git run an arbitrary command when this "read-only" tool is used | 3.0 |
| R-06 | Project excerpts, overview and memory are placed inside the system message (`context/builder.py`, `tools/session.py`) | Prompt injection from project files | 4.2 |
| R-07 | Tool timeouts cannot stop a worker thread | A command tool could hang or run away | 4.5 |
| R-08 | Path checks resolve, then use the path | Check/use race (TOCTOU) once writes exist | 4.3 |
| R-09 | No audit log; the log folder is never written | No trace of AI actions | 3.5 |
| R-10 | No write tools, command execution, rollback, task execution, reviewer, supervisor or routing exist | The vision depends on several missing layers; the roadmap orders them by dependency | 4–8 |
| R-11 | Cloud handoffs will contain project content | Sensitive data must be redacted and egress explicitly permitted | 6.0 |
| R-12 | The test suite could not be run during the investigation (no environment with dependencies) | Test status unverified at that time | 3.0 |

### Known documentation inaccuracies (to fix in Phase 3.0)

- README "Known limitations" says each prompt is sent on its own and the model does not see earlier turns. Since Phase 2.7 this is only true when no project context is available (for example, when started in the home folder); otherwise recent conversation history is included.

## Invariants every change must keep

- All existing tests stay green.
- Model text is never executed.
- Approval rejects by default; no person available means deny.
- No autonomous Git commits or pushes.
- No cloud traffic in Local Only mode.
