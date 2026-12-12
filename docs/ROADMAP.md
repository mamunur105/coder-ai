# Roadmap

> Canonical roadmap. Related: [Vision](PROJECT_VISION.md) · [Architecture](ARCHITECTURE.md) · [Architecture decisions](ARCHITECTURE_DECISIONS.md)
>
> Direction recorded in [ADR-007](ARCHITECTURE_DECISIONS.md#adr-007-modify-the-roadmap-rather-than-redesign). Completed phases are historical and must not be rewritten. Do not reorder major phases or change their architecture without a new decision record. Every phase must keep the existing test suite green.

**Project status:** pre-alpha (`0.1.0.dev0`). **Phase 3.0 is done (2026-12-10). Security fix S11 (terminal control characters in output, [R-14](ARCHITECTURE.md#known-architectural-risks-and-findings), Medium) is done (2026-12-10). Phase 3.1 is done (2026-12-11). Phase 3.2 is implemented, automated verification is complete, and real macOS Keychain verification passed (2026-12-11); real Windows and Linux verification is pending, so 3.2 is not marked done. Phase 3.3 is done (2026-12-11), verified by automated tests and against a running Ollama server (macOS, Ollama 0.40.18, `qwen2.5-coder:7b`). Phase 3.4 is done (2026-12-11), verified by automated tests and the available real-Ollama checks (macOS, Ollama 0.40.18, `qwen2.5-coder:7b`); see its row for what was not live-tested. Phase 3.5 is done (2026-12-11), verified by automated tests on macOS; three acceptance gaps and the archive race were fixed, and the final acceptance review was completed, on 2026-12-12 (see its row); real Windows and Linux verification is pending. Phase 4.1 is done (2026-12-12), verified by automated tests on macOS; its decisions P1–P12 were approved on 2026-12-12 ([ADR-022](ADR-022-policy-engine.md)); its manual checks and Windows/Linux verification are pending. Phase 4.2 is done (2026-12-12), verified by automated tests on macOS ([ADR-024](ARCHITECTURE_DECISIONS.md#adr-024-untrusted-content-is-data-kept-apart-from-instructions)); its manual checks are pending. Phase 4.3 is done (2026-12-12), verified by automated tests on macOS ([ADR-025](ADR-025-safe-file-writes.md)); its manual checks and Windows/Linux verification are pending. Phase 4.5 is done (2026-12-12), verified by automated tests on macOS ([ADR-026](ADR-026-safe-command-execution.md)); its manual checks and Windows/Linux verification are pending. Next phase in this roadmap: 4.4 (not started), then 4.6 optional. D-005 was decided on 2026-12-12 (option A, [ADR-023](ARCHITECTURE_DECISIONS.md#adr-023-roadmap-placement-of-the-claude-code-cli-adapter)); the phase order is unchanged.**

## Completed phases

| Phase | Title | Commit |
|---|---|---|
| 0 | Stabilize the existing terminal | `2a4e0e3` |
| 1 | Packaging foundation | `49bf1fd` |
| 2.1 | Hardware detection and system profiling | `b8df47c` |
| 2.2 – 2.4 | Model compatibility, recommendation, guided setup, downloads and verification | `335baec` |
| 2.5 | Read-only project tools in a secured workspace, approval UI | `335baec` |
| 2.6 | Tool-calling capability gate | `335baec` |
| 2.7 | Project context, retrieval, budget and conversation memory | `335baec` |
| 2.8 | Planning and task tracking (tasks are tracked, **not executed**) | `4f5c3cd` |

## Planned phases

Status of every phase below: **Planned** (not started), unless marked otherwise.

### Phase 3: Architectural Foundations

| Phase | Scope | Depends on | Done when |
|---|---|---|---|
| 3.0 | **Done (2026-12-10).**<br>• Security hardening (git `core.fsmonitor`, [R-05](ARCHITECTURE.md#known-architectural-risks-and-findings)): task 1, commit `652a56b` ([ADR-018](ARCHITECTURE_DECISIONS.md#adr-018-repository-git-configuration-is-untrusted)).<br>• Documentation accuracy: task 2.<br>• Reproducible test environment: task 3 (README "Test environment", `constraints.txt`; [R-12](ARCHITECTURE.md#known-architectural-risks-and-findings)). | — | A regression test proves the git hardening; documentation matches the code; the full suite runs reproducibly |
| 3.1 | **Done (2026-12-11).** Provider-neutral interface and Ollama adapter. Behaviour-neutral: Ollama wire formats move into the adapter. `providers/` ([Architecture: provider-neutral interface](ARCHITECTURE.md#provider-neutral-interface)); minimal provider selection (`provider`, default `ollama`); explicit `unsupported` tool-calling state; no streaming, credentials or cloud providers | 3.0 | Only the adapter (and local model/setup code) uses `OllamaClient`; all tests pass |
| 3.2 | **Implemented; macOS verified, Windows/Linux pending (2026-12-11); not marked done.** Provider configuration and secure credential management; Local Only by default; legacy `[ollama]` config still works. Implemented: `coder provider` (list, use, key set/remove/status), `/provider`, API keys only in the OS credential store (`providers/credentials.py`), secrets rejected in the config file ([Architecture](ARCHITECTURE.md#provider-configuration-and-credentials)). Automated verification uses a fake credential store. Real macOS Keychain verification, authorized by the project owner, passed on macOS 27.2.1 (build 26B131), Python 3.12.16, keyring 25.7.0, backend `keyring.backends.macOS.Keyring`: availability, missing key, save, read-back, replace, delete, environment fallback and Keychain precedence, the CLI end to end, and a secret-leak audit, using one temporary item that was deleted afterwards ([Architecture](ARCHITECTURE.md#credential-store-verification)). Store-error handling was checked with simulated errors only. Hardening (2026-12-11, automated tests only): a failed key replacement restores the previous key or reports that it could not, and macOS errors −25308 and −128 are classified as locked for read, save and delete ([Architecture](ARCHITECTURE.md#provider-configuration-and-credentials)). Pending: (1) real Windows Credential Manager verification: save, read-back, replace, delete, fallback, CLI, and two providers' keys side by side (keyring's Windows backend stores entries by service name); (2) real Linux Secret Service verification: the same checks, plus a locked collection and no running provider; (3) not tested on macOS: a locked Keychain, a deliberate permission denial, and the new rollback and classification on real failures. D-002 is decided and implemented (OS store first, `CODER_AI_<PROVIDER>_API_KEY` fallback only when no key is stored) | 3.1, [D-002](ARCHITECTURE_DECISIONS.md#d-002-credential-storage) | Old configs load unchanged (tested); secrets are rejected in the config file (tested); cloud needs explicit permission (the provider changes only by explicit user action; no cloud provider exists yet; per-request consent is 6.0) |
| 3.3 | **Done (2026-12-11).** Streaming and cancellation for TUI chat: async `stream_chat` with normalized events, Ollama `/api/chat` streaming over `httpx.AsyncClient`, incremental rendering, Escape and shutdown cancellation, partial answers kept visible but not saved ([Architecture](ARCHITECTURE.md#streaming-and-cancellation), [ADR-019](ARCHITECTURE_DECISIONS.md#adr-019-async-streaming-contract-and-cancellation)). Tool turns, planning and the CLI do not stream. Verified by automated tests and against a running Ollama server (macOS, Ollama 0.40.18, `qwen2.5-coder:7b`): incremental output, Escape before the first token and after partial output, the server stopping generation after a disconnect, `done_reason` and usage mapping, and shutdown. Remaining limits: a mid-stream error event was not triggered on the real server (automated tests only); other operating systems, Ollama versions and models are untested | 3.1 | Responses stream in the UI; cancelling leaves no orphaned work (automated tests with in-memory streams and a real Ollama check) |
| 3.4 | **Done (2026-12-11).** Model registry, capability profiles, model selection and provider status in the UI ([ADR-020](ADR-020-model-identity-registry-and-capability-profiles.md)): `ModelRef` identity, tri-state capabilities with evidence, provider-qualified tool-test store (schema 2), `coder models list/show/use`, session-only `/model NAME` with confirmation, remote models refused.<br>**Verification:** automated tests and the available real-Ollama checks passed (macOS, Ollama 0.40.18, `qwen2.5-coder:7b`: discovery, identity and build, normalization, CLI list/show/use on a temporary config, locality checks, streaming and non-streaming chat, headless TUI `/model` listing and refusals, Esc). **Not live-tested:**<br>• actual multi-model switching, because only one local model was installed;<br>• real cloud-model refusal; tests with recorded Ollama metadata cover it;<br>• an interactive check in a real terminal window (the TUI was driven headlessly) | 3.1, 3.2 | Models can be switched in the UI; verified capabilities are shown per model |
| 3.5 | **Done (2026-12-11).** Append-only, redacted audit journal ([ADR-021](ADR-021-append-only-audit-journal.md)): one SQLite journal per user with a SHA-256 hash chain; allowlisted events for model requests (`AuditedProvider`), tool calls, approvals, plan decisions, deletions, configuration and credential changes, security refusals and Git inspections; critical actions are not performed unless recorded; `coder audit status/verify/list/export/archive`; no way to switch it off; nothing deleted automatically.<br>**Acceptance fixes (2026-12-12):**<br>• a protected action left without an outcome now blocks protected actions in every process and across restarts, until `coder audit resolve` (read from the journal, checked atomically, fail closed);<br>• task-state changes (`task.state_changed`) and `write_default_config` (`config.created`) are audited;<br>• model invocations record the model build when the provider already reported it;<br>• archiving is coordinated with other processes by an OS file lock (the former archive race is fixed).<br>Final acceptance review 2026-12-12: accepted with documented limitations, listed in ADR-021.<br>Verified by automated tests on macOS, including separate processes.<br>**Verification:** automated tests on macOS (storage, chain, tampering, export, archive, privacy canaries, failure policy, provider wrapper and streaming contract, every choke point, CLI and TUI), and the `coder audit` commands run end to end in a temporary home folder. **Not verified:**<br>• real Windows and Linux runs (ownership and permission checks are POSIX-only; locking and renames differ);<br>• an interactive check in a real terminal window.<br>**Limits:** tamper-evident, not tamper-proof (removal of the newest events or a consistent rewrite is not detected) | 3.1 | Every model call and tool action is recorded (tested) |

### Phase 4: Safety and Execution Infrastructure

| Phase | Scope | Depends on | Done when |
|---|---|---|---|
| 4.1 | **Done (2026-12-12), [ADR-022](ADR-022-policy-engine.md).** Permission and policy engine for tool calls, per-call risk classification, deny by default: Allow read-only; Ask for write and command tools (typed confirmation when destructive); Deny external tools until 6.0, protected tools when nobody can approve, and any evaluation failure. One approval = one exact call (single-use, fingerprint-bound). Audit: `policy.allowed`, `policy.decided`, critical `tool.protected_run` intent so a crash mid-run is an unresolved action. Rules are code-defined; future settings may only tighten them (P5).<br>**Verification:** automated tests on macOS (`tests/test_policy.py`, 34 tests, plus the full suite: 907 passed, no network or keyring access). **Not verified:** the manual checks in [MANUAL_VERIFICATION_PLAN.md](MANUAL_VERIFICATION_PLAN.md) §4; Windows and Linux. No shipped tool is protected yet, so the Ask path runs only in tests until 4.3. Specification: [PHASE_4.1_POLICY_ENGINE_SPEC.md](PHASE_4.1_POLICY_ENGINE_SPEC.md) | 3.2 (Windows/Linux verification may finish later, P1), 3.5 | A model cannot widen its own permissions (tested) |
| 4.2 | **Done (2026-12-12), [ADR-024](ARCHITECTURE_DECISIONS.md#adr-024-untrusted-content-is-data-kept-apart-from-instructions).** Prompt-injection hardening: project content and tool output treated as untrusted data. The system message holds only trusted instructions and fixed untrusted-data rules; gathered context (overview, excerpts, notes, tool-result summaries) is a separate data message between per-request random markers, for chat, streaming, planning and tool turns; chat-template control tokens and forged markers are neutralized in untrusted text, earlier replies and tool results; excerpt fences cannot be closed by the file; the planner's retry note left the system message. Fixes [R-06](ARCHITECTURE.md#known-architectural-risks-and-findings).<br>**Verification:** automated tests on macOS (`tests/test_prompt_injection.py`, 19 tests: fixtures in file contents, README, file names, notes, earlier replies and tool output; separation on every prompt path; obeyed injections and text tool calls cause no action), plus the full suite. **Not verified:** how well a real local model resists injection (not measured); the manual checks in [MANUAL_VERIFICATION_PLAN.md](MANUAL_VERIFICATION_PLAN.md) §4; Windows and Linux | 3.1 | Injection fixtures cannot trigger actions (tested) |
| 4.3 | **Done (2026-12-12), [ADR-025](ADR-025-safe-file-writes.md).** Safe file writing and editing inside the workspace: `create_file` (new file, approval), `write_file` and `edit_file` (existing text, approval plus typed confirmation). Paths are opened from the project root with `O_NOFOLLOW`; symlinks are not followed; sensitive and ignored paths are refused; publish is atomic and does not run after the tool timeout. One approval is one call (ADR-022). A diff is shown before replace or edit. No delete, no new folders, no snapshot or rollback (that is 4.4).<br>**Verification:** automated tests on macOS (`tests/test_file_writes.py`: creates, denied writes, traversal, symlinks, overwrite, hard links, approval failure, hash mismatch, audit failure, timeout). **Not verified:** the manual checks in [MANUAL_VERIFICATION_PLAN.md](MANUAL_VERIFICATION_PLAN.md); Windows and Linux. Writes are refused when `O_NOFOLLOW` is unavailable. | 4.1, 4.2 | Writes only inside the boundary, only per policy (tested) |
| 4.4 | Changesets, snapshots and rollback (no Git commits) | 4.3 | Any AI change can be reverted exactly |
| 4.5 | **Done (2026-12-12), [ADR-026](ADR-026-safe-command-execution.md).** Safe command execution: shared `bounded_process` (process-group kill); `run_project_command` with allowlist (`pytest`, `python_version`), scrubbed env, restricted PATH, approval per ADR-022, `ToolTimeout` → audit `timed_out`. No shell.<br>**Verification:** `tests/test_command_execution.py` (hang kill, approval, deny, timeout); git regression via refactored runner. **Not verified:** manual TUI; Windows/Linux. | 4.1, 3.5 | A hanging command is stopped cleanly (tested) |
| 4.6 | Optional process isolation (container or OS sandbox) | 4.5 | Optional enhancement |

### Phase 5: Single-Agent Task Execution

| Phase | Scope | Depends on | Done when |
|---|---|---|---|
| 5.1 | Structured action channel for models without native tool calling. **Blocked by pending decision [D-001](ARCHITECTURE_DECISIONS.md#d-001-non-native-tool-calling-models)** | 3.1, Phase 4, D-001 | Depends on the decision |
| 5.2 | Task execution engine: one approved task, scoped context, actions through the executor, changeset | 4.3 – 4.5 | One plan task runs end to end with approvals |
| 5.3 | Deterministic verification and test execution | 4.5, 5.2 | A task completes only when checks pass, or with a recorded user override |

### Phase 6: External Provider Integration

| Phase | Scope | Depends on | Done when |
|---|---|---|---|
| 6.0 | Provider conformance tests and cloud-egress controls (permission, redaction, cost metering) | Phase 3, 4.1 ([ADR-023](ARCHITECTURE_DECISIONS.md#adr-023-roadmap-placement-of-the-claude-code-cli-adapter)) | No adapter can bypass the egress gate |
| 6.1 | Official Claude Code CLI adapter as a read-only reviewer ([ADR-012](ARCHITECTURE_DECISIONS.md#adr-012-official-claude-code-cli-integration), [ADR-023](ARCHITECTURE_DECISIONS.md#adr-023-roadmap-placement-of-the-claude-code-cli-adapter)); blocked until [D-003](ARCHITECTURE_DECISIONS.md#d-003-tool-and-data-boundary-for-official-cli-agents) is approved. An Anthropic API adapter only if the owner explicitly configures and approves API billing (ADR-014) | 6.0, D-003 | Passes the conformance suite without core changes |
| 6.2 | OpenAI integration | 6.0 | Same |
| 6.3 | Google Gemini integration | 6.0 | Same |
| later | Future providers through the same adapter architecture | 6.0 | Same |

### Phase 7: Intelligent Routing and Escalation

| Phase | Scope | Depends on | Done when |
|---|---|---|---|
| 7.1 | Task analysis and provider/model router; prefers local; explainable decisions | 3.4, 5.2 | Every routing decision is recorded with its reasons |
| 7.2 | Failure classification, retry management and Controlled Escalation (automatic only between configured local models; external escalation only with explicit permission, [ADR-011](ARCHITECTURE_DECISIONS.md#adr-011-optional-premium-escalation-with-explicit-permission)); repeated-failure detection; safe stop and report | 7.1, 5.3, Phase 6 | No endless retry loops (tested) |

### Phase 8: AI Review and Supervision

| Phase | Scope | Depends on | Done when |
|---|---|---|---|
| 8.1 | Configurable AI reviewer with structured findings, after deterministic checks | 5.3, 7.1 | Rejections create actionable rework |
| 8.2 | Configurable AI supervisor (any capable provider) | 8.1, 7.2 | Accept, reject and escalate flows work |
| 8.3 | Multi-task coordination: sequential first, optional parallel later (disjoint files only) | 8.2 | No conflicting file edits (tested) |

### Phase 9: Autonomy Levels and End-to-End Reliability

| Phase | Scope | Depends on | Done when |
|---|---|---|---|
| 9.1 | Suggest-only, approve-each-action, approve-plan and policy-bounded autonomous modes; regression verification; execution reporting; crash recovery and task resumption | Phase 8 | A full request reaches a verified, reported result |

### Phase 10: Distribution

| Phase | Scope | Depends on | Done when |
|---|---|---|---|
| 10.1 | PyPI distribution | Stable earlier phases | Published (needs explicit authorization) |
| 10.2 | Optional Homebrew distribution | 10.1 | Optional enhancement |

## Earlier roadmap mapping

The README's earlier "Planned" list maps to: model selector and provider status → 3.4 · streaming → 3.3 · safety layer → 4.1 – 4.6 · autonomous agents → 5, 7, 8, 9 · external providers → 3.1 and 6 · PyPI and Homebrew → 10.
