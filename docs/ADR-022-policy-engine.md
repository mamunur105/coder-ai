# ADR-022: Policy engine for tool calls (Phase 4.1)

- **Status:** Accepted, 2026-12-12. Decisions P1–P12 below were approved by the project owner on 2026-12-12, on the basis of the recommendations in [PHASE_4.1_POLICY_ENGINE_SPEC.md](PHASE_4.1_POLICY_ENGINE_SPEC.md). Implemented (Phase 4.1), 2026-12-12: `src/coder_ai/policy/`, `tools/executor.py`, `audit/events.py`.
- **Verification:** automated tests on macOS (`tests/test_policy.py` and the full suite, 907 passed, network and keyring blocked). **Not verified:** the manual checks in [MANUAL_VERIFICATION_PLAN.md](MANUAL_VERIFICATION_PLAN.md) §4, Windows and Linux.
- **Index:** listed in [ARCHITECTURE_DECISIONS.md](ARCHITECTURE_DECISIONS.md#index). Related: [ADR-003](ARCHITECTURE_DECISIONS.md#adr-003-actions-only-through-the-central-executor), [ADR-011](ARCHITECTURE_DECISIONS.md#adr-011-optional-premium-escalation-with-explicit-permission), [ADR-015](ARCHITECTURE_DECISIONS.md#adr-015-explicit-consent-for-external-data-transfer), [ADR-021](ADR-021-append-only-audit-journal.md), [D-004](ARCHITECTURE_DECISIONS.md#d-004-granularity-of-escalation-permission).

## Context

Before Phase 4.1 the central executor (ADR-003) asked for approval for every tool whose permission level was not read-only, and ran everything else. There was no explicit *deny* outcome, no reason codes, no policy audit events, and three latent gaps (all tools shipped so far are read-only, so none affected real sessions):

- **G1:** an approved protected tool run had no critical intent/outcome pair in the audit journal, so a crash during the run was not detected as an unresolved action (ADR-021).
- **G2:** with no person able to answer (`deny_all`), automatic denials were recorded as *user* decisions.
- **G3:** an approval was tied to its exact arguments only by how the code was written, not by an explicit check.

The roadmap requires "deny by default" and that "a model cannot widen its own permissions (tested)".

## Decisions

| ID | Decision |
|---|---|
| P1 | Phase 4.1 starts although Phase 3.2's Windows and Linux credential-store verification is pending. That verification stays open and is unrelated to the policy engine |
| P2 | Scope: **tool calls through the central executor only.** Provider requests, model selection and downloads, configuration, credentials, Git inspection, plan decisions and journal operations keep their existing, separately tested checks |
| P3 | Outcomes: **Allow, Ask, Deny.** Destructive actions require typed confirmation. Until Phase 6.0 exists, tools that transfer data outside this computer (`EXTERNAL_REQUIRES_APPROVAL`) are **denied** |
| P4 | A fixed, closed set of reason codes (below) |
| P5 | Rules are **defined in code**. Future settings may only make the policy stricter; they may never weaken or bypass the code-defined rules. There is no user-editable policy language |
| P6 | If no approver is available, the request is **denied** without asking, and the automatic denial is never recorded as a human decision |
| P7 | Ask and Deny decisions are recorded as **critical** audit events; read-only Allow decisions as **normal** audit events |
| P8 | **Fail closed:** if policy evaluation fails for any reason, the call is denied; there is no fallback to permissive behaviour |
| P9 | An approval authorizes **exactly one** tool call. No task-wide, session-wide or persistent approvals |
| P10 | An approval is bound to a fingerprint of the exact call and can be used **once**. The fingerprint is **not** stored in the audit journal |
| P11 | Before an approved protected tool runs, a **critical protected-run intent** is recorded, so an interrupted or crashed run is detected as an unresolved action |
| P12 | Read-only tool calls may continue while a protected action is unresolved. New protected actions stay blocked until it is reconciled (`coder audit resolve`) |

The owner also approved, under the heading of D-004, the **one-call** scope for local tool approvals (the same as P9). D-004's separate proposed resolution for premium escalation and external transfer is not changed by this ADR.

### Rules (policy version 1)

Inputs come only from the registered tool definition and from how the executor was built: tool name, permission level, destructive flag, and whether an approver exists. **No input is taken from model output, tool arguments, project files, environment variables or configuration.**

| Permission | Approver | Outcome | Reason |
|---|---|---|---|
| `read_only` | any | Allow | `read_only` |
| `external_requires_approval` | any | Deny | `egress_gate_unavailable` |
| `write_requires_approval` / `command_requires_approval` | none | Deny | `no_approver` |
| `write_requires_approval` | yes | Ask (typed if destructive) | `write_requires_approval` or `destructive_requires_confirmation` |
| `command_requires_approval` | yes | Ask (typed if destructive) | `command_requires_approval` or `destructive_requires_confirmation` |
| anything else | — | Deny | `unknown_permission` |
| evaluation error | — | Deny | `policy_error` |

### Audit events

| Event | Importance | Outcomes | Metadata |
|---|---|---|---|
| `policy.allowed` | normal | `allowed` | `reason`, `permission`, `policy_version` |
| `policy.decided` | critical | `deferred` (Ask: passed to a person), `denied` | `decision` (`ask`/`deny`), `reason`, `permission`, `destructive`, `policy_version` |
| `tool.protected_run` | critical | intent `requested`; then `succeeded`, `failed`, `timed_out`, `cancelled` | `permission`, `destructive` |

- An Ask decision is stored with `require()` before the dialog is shown, so a protected request is refused while any protected action is unresolved, or when the journal cannot record it. A Deny decision is recorded with `record()`: the denial stands even if it cannot be recorded.
- Chain of `causation_id`: `policy.decided` ← `approval.requested` ← `approval.decided` ← `tool.protected_run` intent ← its outcome.
- `deferred` is a new outcome value. It is deliberately not `requested`, so an Ask decision is never itself an unresolved action; only the protected-run intent is.
- Arguments, paths, tool output, prompts and the approval fingerprint are never recorded.

## Consequences

- For every tool shipped today (all read-only) the result of a call is unchanged; each call now also records one normal `policy.allowed` event.
- A protected tool can run only after: an Ask decision recorded with `require()`, a human approval recorded with `require()`, a matching single-use approval, and a protected-run intent recorded with `require()`.
- A process killed during a protected run leaves the intent unresolved and blocks protected actions in every process until `coder audit resolve` (ADR-021, unchanged).
- The roadmap's word "configurable" is only partly delivered: rules are code-defined by decision P5.
- **Limits:**
  - A protected tool that exceeds its timeout is recorded as `timed_out`, but its worker thread cannot be stopped by Python and may still finish its work afterwards (this was already true before 4.1). Phase 4.3 must make write handlers safe against this, and Phase 4.5 runs commands in a separate process group that can be killed.
  - The approval fingerprint protects against a call changing between approval and run inside one process; it does not protect against code running in the same process with the user's rights.
  - Only tool calls are covered (P2). Provider, model, configuration, credential and Git checks are unchanged.
  - No shipped tool was protected when this ADR was accepted, so the Ask path was exercised only by tests. Phase 4.3 ([ADR-025](ADR-025-safe-file-writes.md)) is the first shipped use: `create_file`, `write_file` and `edit_file`.
- Phase 4.3 (file writes) and 4.5 (commands) use this engine. Phase 6.0 replaces the `egress_gate_unavailable` denial with the egress gate's consent.
