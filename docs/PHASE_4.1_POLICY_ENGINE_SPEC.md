# Phase 4.1 — Policy engine: proposed specification

> **Status: APPROVED and IMPLEMENTED 2026-12-12** (automated tests on macOS; manual checks pending). The project owner approved decisions P1–P12 on 2026-12-12 as recommended in [§10](#10-decisions-awaiting-user-approval), with P7 = critical events for Ask/Deny and normal events for read-only Allow. The binding record is [ADR-022](ADR-022-policy-engine.md); where this document and ADR-022 differ, ADR-022 wins. Sections 2–9 were written as a proposal and are kept for their analysis.
>
> Related: [Decision brief](DECISION_BRIEF_4.1_6.0_8.1.md) · [Roadmap](ROADMAP.md) · [Architecture](ARCHITECTURE.md) · [Architecture decisions](ARCHITECTURE_DECISIONS.md) · [ADR-021](ADR-021-append-only-audit-journal.md)
>
> Prepared 2026-12-12 against `dev` at `46688dd`. Every statement about current behaviour below was checked against the code at that commit, not taken from documentation.

Labels used throughout:

- **Approved:** recorded as accepted or decided in `ARCHITECTURE_DECISIONS.md` or the roadmap.
- **Proposed:** a recommendation in this document or a "proposed resolution" in the decision records; not approved.
- **Unresolved:** no recommendation is adopted; the owner must choose.

---

## 1. What is already fixed (approved inputs)

| Source | Requirement for 4.1 |
|---|---|
| ROADMAP 4.1 | "Configurable permission and policy engine, per-call risk classification, deny by default". Depends on 3.2 and 3.5. Done when "a model cannot widen its own permissions (tested)" |
| ARCHITECTURE principle 3 | One execution path: validate → **check policy and permissions** → approval if required → run with limits → record |
| ARCHITECTURE layer 5 | Policy decides what is allowed, what needs approval, what is denied; must not "be widened by a model" |
| ARCHITECTURE "Approval UI" | Reject by default, typed confirmation for destructive actions, "driven by the policy engine" |
| ARCHITECTURE trust boundaries | "approval bound to the exact operation" for file system, process and Git actions |
| ADR-003 | Actions only through the central executor; text is never parsed into actions |
| ADR-005 | Plans need user approval |
| ADR-006 | No autonomous Git commits or pushes |
| ADR-011 | Approving a project, plan or task is never permission for external or premium use |
| ADR-021 | Critical intent recorded (`require()`) before the action; action not performed if that fails; unresolved actions block protected actions in every process until `coder audit resolve`; `policy.*` reserved for 4.1 |
| VISION | "Where nobody can answer, protected actions are denied." |

Everything else in this document is **proposed**.

---

## 2. Current implementation (verified in code)

### 2.1 Permission levels and tool definitions

- `src/coder_ai/tools/permissions.py`
  - `PermissionLevel`: `READ_ONLY`, `WRITE_REQUIRES_APPROVAL`, `COMMAND_REQUIRES_APPROVAL`, `EXTERNAL_REQUIRES_APPROVAL`. `needs_approval` is `True` for every level except `READ_ONLY` (line 18).
  - `ApprovalRequest` (frozen): `tool`, `permission`, `action`, `target`, `arguments`, `impact`, `destructive`.
  - `Approver = Callable[[ApprovalRequest], bool]`; `deny_all` returns `False` for everything (line 40).
- `src/coder_ai/tools/schema.py`
  - `ToolSpec` (frozen): `name`, `description`, `permission`, `handler`, `params`, `destructive`, `timeout_seconds`, `max_output_chars`, `describe`.
  - `check_definition` (line 103) rejects an invalid permission and a destructive `READ_ONLY` tool (line 111).
  - `validate_arguments` (line 121) rejects unknown, missing and wrongly typed arguments; parameter types are only `string`, `integer`, `boolean`.
- **The permission level is fixed by the tool's definition.** Nothing in a model's tool call can change it.
- **Every shipped tool is `READ_ONLY`**: `tools/builtin/files.py:157`, `tools/builtin/project.py:76`. No write, command or external tool exists, so the approval path is built and tested but unused in real sessions.

### 2.2 Execution flow (`src/coder_ai/tools/executor.py`)

`ToolExecutor.execute` (line 122):

1. Records `tool.call` / `requested` (normal importance, actor `model`, resource = tool name only).
2. Calls `_execute` (line 155):
   1. turn cancelled → `cancelled`; turn already stopped → `limit`;
   2. unknown tool → `invalid` ("Unknown tool");
   3. `spec.validate_arguments` → `invalid` on error;
   4. identical-call limit (`TurnLimits.max_identical_calls = 1`) → `limit`;
   5. **if `spec.permission.needs_approval`** → `_approved(spec, arguments)` (line 191):
      - records `approval.requested` with **`record()`** (normal importance; failure is reported, not fatal);
      - calls the approver with `_default_request(spec, arguments)` (line 80), which carries a shallow copy of the validated arguments;
      - on denial: records `approval.decided` / `denied` with `record()` and returns `False` → `rejected`;
      - on approval: records `approval.decided` / `allowed` with **`require()`** (critical, guarded). `AuditUnavailable` (journal unavailable, or another protected action unresolved) → `rejected`, "Not run: …";
      - turn cancelled during approval → `cancelled`;
   6. `_run` (line 218): handler in a worker thread with a timeout; errors mapped to `error`/`timeout`; output truncated to `max_output_chars`.
3. Records `tool.call` with the outcome (`succeeded`, `failed`, `denied`, `refused`, `timed_out`, `cancelled`), `causation_id` = the request event, metadata `status`, `truncated`, `permission`.
4. Updates the turn counters (`max_tool_calls = 10`, `max_consecutive_failures = 3`).

### 2.3 Who calls the executor, and who approves

- `ToolRuntime.session` (`tools/runtime.py:37`) builds a `ToolExecutor` per turn; its default approver is `deny_all`.
- The TUI passes `CoderApp._approve_from_thread` (`ui/app.py:1001`, `:1027`), which shows `ApprovalScreen` and waits; a cancelled turn closes the dialog and counts as rejection.
- `ApprovalScreen` (`ui/approval.py`): Reject is focused; Escape rejects; for `destructive` tools the user must type `approve` before Approve is enabled; text is passed through `clean_lines` (no terminal control characters, S11).
- `ToolSession._run_turn` (`tools/session.py:78`) loops: provider `chat(messages, tools=...)` → for each structured tool call → `executor.execute`. One audit correlation ID per turn. Text is never parsed into calls.
- Tools are reachable **only from the TUI**; the CLI (`cli.py:1304`) launches the TUI. No CLI command executes tools.

### 2.4 Session and task boundaries that exist today

| Boundary | Exists? | Where |
|---|---|---|
| Tool call | Yes | `ToolCall`, one `execute()` |
| Turn | Yes | `TurnState`; one audit `correlation_id` per turn |
| Conversation/context session | Yes | `context/` (history), TUI lifetime |
| Process run | Yes | audit `run_id` |
| **Executable task** | **No** | Plans and tasks are tracked, **not executed** (2.8). Task execution arrives in 5.2 |
| Provider/data-category binding | No | No external provider exists |

### 2.5 Policy-like checks outside the executor (not in 4.1's proposed scope)

- Tool-calling capability gate (`tools/capability.py`, `tools/readiness.py`): only `verified` models get tools.
- Remote-model refusal (`model_registry.ModelRegistry.check_local`, line 243): records `security.refused` and raises `ModelRefused`.
- Non-loopback `OLLAMA_HOST`: only a doctor warning (`setup/doctor.py:226`); `ProviderInfo.local` from `config/settings.is_loopback_host`.
- Untrusted Git configuration (`tools/safe_git.py`, ADR-018).
- Plan approval (ADR-005), deletions, configuration and credential changes: each guarded by its own confirmation and a critical audit event.

### 2.6 Gaps found during inspection (relevant to 4.1)

| # | Gap | Effect today | Why it matters for 4.1 |
|---|---|---|---|
| G1 | **An approved protected tool run has no critical intent/outcome pair.** `approval.decided` is critical but its outcome is `allowed`, and the unresolved-action check only considers critical events with outcome `requested` (`audit/sqlite_store.py:759`). The surrounding `tool.call` events are *normal* importance. | A process killed while an approved write runs leaves **no** unresolved action, so the ADR-021 cross-process block does not trigger. Latent: no protected tool exists. | 4.3/4.5 add writes and commands. The policy engine is the place to close this before they land. |
| G2 | **Automatic denials are recorded as user decisions.** With `deny_all`, `_approved` still records `approval.requested` and `approval.decided` with actor `user` and `Approval(approver="user")`. | The journal would say a person denied an action nobody saw. Latent: no protected tool exists. | Proposed P6: deny before asking, with reason `no_approver`, and no user decision recorded. |
| G3 | **The approval is bound to the arguments only in memory.** The approver sees a shallow copy; the handler receives the validated dict. Values are immutable JSON scalars, so they cannot change between approval and run, but nothing checks it explicitly and the journal records no link to the approved arguments. | Correct today by construction, not by an explicit check. | Proposed P10: explicit single-use approval bound to a digest of the exact action. |
| G4 | **The approval channel is `unknown`** (ADR-021 limitation). | Journal cannot tell TUI from other approvers. | Optional; can be fixed when the approver is passed with its channel. |
| G5 | **`approval.requested` is recorded with `record()`** (best effort). | If the journal fails only for that write, the approval can still proceed; the critical `approval.decided` is still required. | Acceptable; noted so the spec does not claim more. |

---

## 3. Proposed scope

**Proposed (P2): Phase 4.1 evaluates executor tool calls only.**

In scope:
- Every `ToolCall` that reaches `ToolExecutor._execute` with a registered `ToolSpec` and validated arguments.

Explicitly **out of scope** for 4.1 (existing checks stay where they are, unchanged and still tested):
- provider requests and streaming (`AuditedProvider`, `check_local`);
- model selection, model downloads, provider switching;
- configuration and credential changes;
- Git inspection (`safe_git.py`) — it is internal, not a model-callable tool;
- plan approval and task-state changes;
- journal operations (`coder audit …`);
- external transfer and consent (6.0), escalation (7.2), reviewer invocation (6.1/8.1).

Routing those through the engine later is possible, but each move changes tested behaviour and should be its own decision.

---

## 4. Proposed evaluation flow

```
execute(call)
 ├─ record tool.call/requested                       (unchanged)
 ├─ cancelled / stopped?               → cancelled / limit   (unchanged)
 ├─ unknown tool?                      → invalid             (unchanged; never reaches policy)
 ├─ validate arguments                 → invalid             (unchanged)
 ├─ identical-call limit               → limit               (unchanged)
 ├─ decision = policy.decide(PolicyRequest)                  ◄── NEW
 │     on exception / malformed result → DENY policy_error   (fail closed)
 ├─ record policy.decided (per P7)                           ◄── NEW
 ├─ DENY  → rejected, user-visible reason                    ◄── NEW
 ├─ ALLOW → run                                              (read-only path, unchanged behaviour)
 └─ ASK   → approval
       ├─ record approval.requested                          (unchanged)
       ├─ approver(ApprovalRequest + action digest)
       ├─ denied  → record approval.decided/denied → rejected   (unchanged)
       ├─ allowed → require approval.decided/allowed            (unchanged; guarded)
       ├─ cancelled during approval → cancelled                 (unchanged)
       ├─ verify approval token: single use, digest matches  ◄── NEW (P10)
       └─ with journal.critical(protected-run intent):       ◄── NEW (P11, closes G1)
              run → outcome recorded by CriticalAction
 └─ record tool.call/<outcome>                               (unchanged)
```

### 4.1 `PolicyRequest` — trusted inputs only

| Field | Source | Model-controlled? |
|---|---|---|
| `tool` | `ToolSpec.name` from the registry | No (the model names a tool, but only registered names reach policy) |
| `permission` | `ToolSpec.permission` | No |
| `destructive` | `ToolSpec.destructive` | No |
| `approver_available` | executor construction (`approver is not None` and not `deny_all`) | No |
| `policy_version` | constant in code | No |
| `arguments` | **not an input in 4.1** | — |

Rules:
- **No field is read from model output, project files, environment variables or user configuration in 4.1.**
- If a future rule uses validated arguments (for example a path in 4.3), it may only make the outcome **stricter** (ALLOW → ASK → DENY), never looser. A test must enforce this ordering.

### 4.2 `Decision`

```
Decision(outcome: ALLOW | ASK | DENY, reason: ReasonCode, confirm: NONE | TYPED)
```

- `confirm = TYPED` when `destructive` is true (the existing typed-`approve` confirmation; behaviour unchanged).
- The decision is a frozen value; the executor never edits it.

### 4.3 Proposed rule table (code-defined, `policy_version = 1`)

| Permission | Destructive | Approver available | Outcome | Reason |
|---|---|---|---|---|
| `READ_ONLY` | (cannot be) | any | ALLOW | `read_only` |
| `WRITE_REQUIRES_APPROVAL` | no / yes | yes | ASK (typed if destructive) | `write_requires_approval` / `destructive_requires_confirmation` |
| `COMMAND_REQUIRES_APPROVAL` | no / yes | yes | ASK (typed if destructive) | `command_requires_approval` / `destructive_requires_confirmation` |
| `EXTERNAL_REQUIRES_APPROVAL` | any | any | **DENY** | `egress_gate_unavailable` (P3/P4: until 6.0 provides consent and redaction; per ADR-011 a tool approval is not external-transfer consent) |
| any non-read level | any | **no** | DENY | `no_approver` |
| anything not matched above | — | — | DENY | `unknown_permission` |

**Compatibility:** for every tool shipped today (all `READ_ONLY`) the outcome is ALLOW, exactly as now. The `EXTERNAL` row changes behaviour only for a tool that does not exist. The `no_approver` row changes what is *recorded* for `deny_all` (G2), not the result (rejected either way).

---

## 5. Outcomes and reason codes (proposed catalogue, P3/P4)

### 5.1 Policy reason codes (closed enum, recorded and shown)

| Code | Outcome | Plain-language message (shown to the user and returned to the model) |
|---|---|---|
| `read_only` | ALLOW | (not shown) |
| `write_requires_approval` | ASK | "This tool changes files and needs your approval." |
| `command_requires_approval` | ASK | "This tool runs a command and needs your approval." |
| `destructive_requires_confirmation` | ASK + typed | "This action is destructive. Type 'approve' to confirm." |
| `no_approver` | DENY | "Not run: this action needs approval and nobody can approve it here." |
| `egress_gate_unavailable` | DENY | "Not run: sending data outside this computer is not supported yet." |
| `unknown_permission` | DENY | "Not run: this tool's permission is not recognised." |
| `policy_error` | DENY | "Not run: the permission check failed." |

### 5.2 Enforcement results (not policy reasons; produced after the decision)

These already exist and keep their current statuses and messages:

| Situation | Status | Source |
|---|---|---|
| User rejected / Escape / turn cancelled in dialog | `rejected` / `cancelled` | `_approved`, TUI |
| Approval not recordable (journal unavailable) | `rejected` "Not run: …" | `journal.require` → `AuditUnavailable` |
| Another protected action unresolved | `rejected` "Not run: This action was not performed. N earlier protected action(s) …" | `JournalBlocked` → `AuditUnavailable` |

The model receives the same message as the user; it never receives internal detail or stack traces.

---

## 6. Permission scope (D-004 and local tool approvals)

**Important distinction found in review:** D-004 is titled "Granularity of *escalation* permission" and its proposed resolution speaks of premium-provider escalation and information transfer. It does **not** by its wording decide how far an approval of a *local* write or command reaches. Two questions therefore exist:

- **P9 — local tool approval reach** (new for 4.1, unresolved).
- **D-004 — escalation/transfer approval reach** (proposed resolution, not approved; consumed by 6.0 and 7.2, not exercised by 4.1).

### 6.1 Alternatives

| Scope | What one "Approve" authorizes | Reuse / replay risk | Escalation risk | Confused-deputy risk | Implementable in 4.1? |
|---|---|---|---|---|---|
| **One invocation** | Exactly one call: this tool, these validated arguments, this turn | None: token is single use and digest-bound | None: a different tool or argument needs a new approval | Lowest: the user sees every action | **Yes** (this is today's behaviour) |
| **One task** | Calls within one executable task, possibly limited by tool/path | Medium: later calls in the task run without a human seeing them; injected content (4.2 not done) can steer them | Medium unless bound to tool + argument pattern | Medium: the approval was given for a described task, not the actual calls | **No**: executable tasks do not exist until 5.2 |
| **One session** | Calls until the TUI closes | High: approval outlives the context in which it was given | High | High: prompt injection later in the session acts with earlier consent | Yes, but contrary to "deny by default" |
| **Persistent** | Calls in future sessions (per project/tool) | Highest: survives restarts; becomes a standing allow-list | Highest | Highest | Needs a configuration format and a new decision record (D-004 already says a standing permission needs one) |

Risk definitions used above:
- **Reuse:** an approval given for action A is applied to action B.
- **Replay:** the same approval is used twice (for example the model repeats the call).
- **Escalation:** an approval for a weaker action is applied to a stronger one (read → write, write → delete).
- **Confused deputy:** CODER AI, acting with the user's authority, is steered by model or project content into an action the user did not intend; the risk grows with every action that runs without a fresh, specific human decision.

### 6.2 Recommendation (proposed, not approved)

- **P9: one invocation** for local protected tools in 4.1. It is the narrowest scope, matches current behaviour, and is the only scope implementable before 5.2.
- Design the approval object so it *can* later carry `task_id`, `provider_id` and `data_categories` (needed by D-004 for 6.0/7.2), **without** implementing broader scopes now.
- **D-004:** approve the proposed resolution (per escalation, bound to provider + task + exact data categories). This approval does not change anything implemented in 4.1.

---

## 7. Approval binding and audit integration

### 7.1 Approval binding (P10, proposed)

- Before asking, the executor computes `action_digest = SHA-256(canonical JSON of {policy_version, tool, permission, destructive, validated arguments})`.
- The approver receives the `ApprovalRequest` (unchanged fields) plus the digest; the TUI need not display it.
- An approval produces a **single-use, in-memory token** `{action_digest, approval_event_id}`.
- Immediately before running, the executor recomputes the digest from the arguments it will pass to the handler and requires equality and an unused token. Mismatch → DENY `policy_error`, nothing runs.
- Arguments are passed to the handler as a read-only mapping.
- **The digest is not written to the journal** (arguments can be low-entropy, such as a short path, so an unkeyed hash could be reversed by guessing). The journal links decision → approval → run with `causation_id`, which needs no argument-derived value. *Alternative (unresolved):* record an HMAC with a per-run random key that is never stored; it adds no verifiable value after the run ends, so it is not recommended.
- **Model-generated content cannot grant permission:** no model output is an input to `decide()`; only the approver callback, which is wired by the UI and never by the model, can produce an approval; the token is created only from the approver's `True`.

### 7.2 Proposed audit events (P7, P11)

New event types require extending the allowlisted catalogue in `audit/events.py` (ADR-021 reserves `policy.*`).

| Event | Importance | When | Outcomes | Metadata (allowlisted) | Never recorded |
|---|---|---|---|---|---|
| `policy.allowed` | normal (P7) | After `decide()` returns ALLOW | `allowed` | `reason`, `permission`, `policy_version` | arguments, paths, prompts, tool output, model text |
| `policy.decided` | **critical** (P7) | After `decide()` returns ASK or DENY, before any approval or run | `deferred` (ASK), `denied` | `decision` (ask/deny), `reason` (enum §5.1), `permission`, `destructive`, `policy_version` | same |
| `tool.protected_run` | **critical** intent, via `journal.critical()` (P11) | After the guarded `approval.decided`, immediately before `_run` | intent `requested`; outcome `succeeded`, `failed`, `timed_out`, `cancelled` | `permission`, `destructive` | same |

Notes:
- **Resolved at approval (ADR-022):** an ASK decision uses the new outcome `deferred`, not `requested`, so it is never itself an unresolved action; only the `tool.protected_run` intent is. It is stored with `require()`, so a protected request is refused before the dialog appears while another protected action is unresolved. Chain: `policy.decided` ← `approval.requested` ← `approval.decided` ← `tool.protected_run` intent ← outcome. A user denial leaves no unresolved action.
- A `policy.decided` DENY is a decision, not an action. Recording it as critical means a journal failure makes the denial unrecordable; the denial **still stands** (fail closed), as `approval.decided/denied` already does today.

### 7.3 Ordering guarantees (proposed acceptance rules)

1. A protected tool never runs unless `approval.decided/allowed` **and** the `tool.protected_run` intent were both stored with `require()`.
2. If either `require()` raises `AuditUnavailable`, the tool does not run (status `rejected`, "Not run: …").
3. The outcome is recorded after the run by `CriticalAction.__exit__`; if it cannot be stored, the intent stays unresolved and blocks protected actions in every process until `coder audit resolve` (ADR-021, unchanged).
4. A process killed during a protected run leaves the intent unresolved (closes G1).
5. ADR-021 reconciliation (`coder audit resolve`, `journal.reconciled`) works unchanged for the new intent type.
6. `READ_ONLY` tools keep today's behaviour: no approval, no critical events, not blocked by unresolved actions. (**Owner's choice, P12:** whether read-only tools should also be blocked while an action is unresolved. Recommendation: no — reading cannot make an unknown state worse, and blocking would make the TUI unusable until resolve.)

---

## 8. Fail-closed behaviour (P8, proposed)

| Failure | Result |
|---|---|
| `decide()` raises any exception | DENY `policy_error`; tool not run; error type only (no message text from arguments) recorded |
| `decide()` returns something that is not a valid `Decision` | DENY `policy_error` |
| Unknown permission level reaches policy | DENY `unknown_permission` (should be impossible: `check_definition`) |
| Journal unavailable when a critical policy/approval/intent event is required | Not run (existing `AuditUnavailable` path) |
| Unresolved protected action exists | Not run (existing `JournalBlocked` path) |
| Approval token missing, reused or digest mismatch | DENY `policy_error`; not run |
| Approver raises | Treated as rejection (proposed; today an exception would propagate out of `_approved`) — needs a test |

There is **no fallback** to the old fixed rule if the engine fails (option P8(b) rejected in recommendation).

---

## 9. Configuration (P5, proposed)

- **4.1 uses code-defined rules only.** No configuration file, environment variable, project file or CLI flag changes policy.
- No user-editable policy language is introduced.
- If a future phase adds settings, they live only in the **user** configuration (never in the project, R-13) and may only **tighten** (for example turn ASK into DENY for a permission level). A loosening setting requires a new decision record.
- `policy_version` is recorded so later rule changes are distinguishable in the journal.
- The roadmap's word "configurable" is therefore **only partly** delivered by 4.1. This is an explicit owner decision (P5), not an omission.

---

## 10. Decisions awaiting user approval

**All approved by the project owner on 2026-12-12** (ADR-022). P7 was approved as: critical for Ask and Deny, normal for read-only Allow. D-005 was approved as option A (ADR-023). For D-004 the owner approved the one-call scope for local tool approvals; D-004's escalation resolution remains proposed.

| # | Question | Recommended |
|---|---|---|
| P1 | May 4.1 start while 3.2 is "macOS verified, Windows/Linux pending"? | Yes; treat 3.2's pending items as platform verification only (4.1 does not use the credential store) |
| P2 | Scope | Executor tool calls only (§3) |
| P3 | Outcomes | ALLOW / ASK / DENY plus a typed-confirmation flag for destructive actions; `EXTERNAL` → DENY until 6.0 |
| P4 | Reason codes | The closed catalogue in §5.1 |
| P5 | Configurability | Code-defined only in 4.1; tighten-only user settings later |
| P6 | No approver available | DENY `no_approver` without calling the approver and without recording a user decision (fixes G2) |
| P7 | Audit of decisions | `policy.decided` critical for ASK/DENY; for read-only ALLOW: normal event **or** not recorded (owner's choice) |
| P8 | Engine failure | Fail closed (DENY `policy_error`), no fallback |
| P9 | Reach of a local tool approval | One invocation |
| P10 | Approval binding | Single-use in-memory token bound to an action digest; digest not journaled |
| P11 | Protected-run intent (closes G1) | New critical intent `tool.protected_run` via `journal.critical()`; and whether `policy.decided` ASK is a critical intent (§7.2) |
| P12 | Read-only tools while an action is unresolved | Keep allowed (unchanged) |
| D-004 | Escalation/transfer approval reach | Approve the proposed resolution; not exercised by 4.1 |
| Q0/D-005 | Roadmap placement of later phases | Not required to start 4.1; see the decision brief |

Implementation started on 2026-12-12.

---

## 11. Tests and acceptance criteria (for the future implementation)

Automated (no network, no keyring, no real journal — existing `tests/audit_isolation.py` pattern):

1. **Model cannot widen permissions (roadmap "done when"):** for every permission level, every combination of model-supplied arguments (including keys such as `permission`, `approved`, `destructive`, `policy`) yields the same decision as with no arguments; unknown arguments are still rejected by validation.
2. Rule table §4.3: one test per row, including `EXTERNAL` → DENY and `no_approver`.
3. Tighten-only property: a test harness applying any future argument-based rule can only move ALLOW → ASK → DENY.
4. `decide()` raising, or returning a wrong type → DENY `policy_error`, handler never called.
5. Approver never called when `approver_available` is false; no `approval.decided` with actor `user` recorded (G2).
6. Approval token: reuse refused; digest mismatch refused; handler never called.
7. Ordering: with a journal whose `require()` fails at each step (`policy.decided`, `approval.decided`, `tool.protected_run`), the handler is never called and the status is `rejected`.
8. Unresolved: kill-simulation (intent stored, outcome lost) blocks the next protected run in the same and another process; `coder audit resolve` lifts it; a user denial leaves **no** unresolved action.
9. Privacy canaries: argument values, paths and secrets planted in arguments never appear in any stored event, error message or export.
10. Behaviour-neutral: the full existing suite passes unchanged; all existing read-only tool tests produce identical results and the same `tool.call` events.
11. TUI: destructive ASK still requires typed `approve`; Escape and cancel still reject; reason messages pass through `clean_lines`.
12. Warnings-as-errors and the unittest runner pass, as for earlier phases.

Manual (to be added to [MANUAL_VERIFICATION_PLAN.md](MANUAL_VERIFICATION_PLAN.md) once approved): a test-only write tool registered in a disposable workspace to exercise ASK/DENY in a real terminal; `coder audit list` shows the decision chain without arguments.

**Done when (proposed):** roadmap criterion tested (item 1); items 2–12 pass; no behaviour change for shipped tools; ADR for 4.1 written and the `policy.*` catalogue documented in ADR-021/ARCHITECTURE.

---

## 12. Files the implementation would touch (for planning only)

- New: `src/coder_ai/policy/__init__.py`, `src/coder_ai/policy/engine.py` (`PolicyRequest`, `Decision`, `ReasonCode`, `decide`).
- Changed: `tools/executor.py` (call `decide`, token, `journal.critical` around protected runs), `tools/permissions.py` (approver availability; possibly `Approver | None`), `audit/events.py` (new types and allowlists), `ui/app.py` / `ui/approval.py` (reason text only), docs (new ADR, ADR-021 catalogue, ARCHITECTURE, ROADMAP status).
- New tests: `tests/test_policy.py`, additions to `tests/test_tools.py`, `tests/test_audit_integration.py`.
- No new dependencies.
