# Decision brief: Phases 4.1, 6.0, 6.1 and 8.1

> **Status: PARTLY DECIDED (updated 2026-12-12).** The project owner approved P1–P12 ([ADR-022](ADR-022-policy-engine.md)), the one-call scope for local tool approvals (under D-004), D-005 option A ([ADR-023](ARCHITECTURE_DECISIONS.md#adr-023-roadmap-placement-of-the-claude-code-cli-adapter)), and **D-003 / A1** (read-only reviewer, Option A, [ADR-031](ADR-031-claude-code-reviewer-boundary.md)). Still unresolved: D-004's escalation resolution, E1–E9, A2–A8, R1–R6. The tables below keep the analysis as written before approval. Related: [Phase 4.1 specification](PHASE_4.1_POLICY_ENGINE_SPEC.md) · [Roadmap](ROADMAP.md) · [Architecture decisions](ARCHITECTURE_DECISIONS.md) · [Architecture](ARCHITECTURE.md) · [ADR-021](ADR-021-append-only-audit-journal.md) · [Manual verification plan](MANUAL_VERIFICATION_PLAN.md)
>
> First prepared 2026-12-12 against `dev` at `46688dd` (Phase 3.5). **Revised 2026-12-12** after a code inspection: corrections are listed in [§5](#5-corrections-to-the-first-version-of-this-brief). No code was changed.

**Status labels.** *Approved* = accepted or decided in `ARCHITECTURE_DECISIONS.md`. *Proposed* = a proposed resolution in the decision records, or a recommendation here; **not approved**. *Unresolved* = no recommendation adopted; the owner must choose. Recommendations in earlier conversations are proposals, not approvals.

## 0. Status of every decision involved

| Decision | Status | Source |
|---|---|---|
| ADR-003, ADR-005, ADR-006, ADR-011 – ADR-016, ADR-021 | **Approved** (principles; most not implemented) | ARCHITECTURE_DECISIONS.md |
| ADR-007 (no reorder of major phases without a new record) | **Approved** | ARCHITECTURE_DECISIONS.md |
| D-002 credential storage | **Approved / decided** | ARCHITECTURE_DECISIONS.md |
| D-001 non-native tool calling | **Unresolved** (pending) | not touched here |
| D-003 CLI agent boundary (read-only reviewer, Option A) | **Approved** 2026-12-12 | [ADR-031](ADR-031-claude-code-reviewer-boundary.md) |
| D-004 escalation permission granularity | Local tool approvals: **Approved** 2026-12-12 (one call). Escalation/transfer: **Proposed**, not approved | ARCHITECTURE_DECISIONS.md, ADR-022 |
| D-005 roadmap alignment | **Approved** 2026-12-12: option A | ADR-023 |
| Q0 order conflict | **Resolved** 2026-12-12: option A, roadmap order kept | ADR-023 |
| P1 – P12 (Phase 4.1) | **Approved** 2026-12-12 as recommended (P7: critical Ask/Deny, normal read-only Allow) | [Spec §10](PHASE_4.1_POLICY_ENGINE_SPEC.md#10-decisions-awaiting-user-approval) |
| E1 – E9 (Phase 6.0) | **Unresolved** | §3 |
| A1 – A8 (Phase 6.1 adapter) | **Unresolved** | §4 |
| R1 – R6 (Phase 8.1 reviewer) | **Unresolved** | §4 |

| Phase | State | Blocked by |
|---|---|---|
| 4.1 Policy engine | Done 2026-12-12 ([ADR-022](ADR-022-policy-engine.md)) | — |
| 6.0 Cloud egress gate | Not started | E1 – E9, D-004 (escalation part), 4.1; roadmap order (after 5.3) |
| 6.1 Claude Code reviewer adapter | Not started; defined as Phase 6.1 by ADR-023; D-003/A1 approved | A2 – A8, 6.0 |
| 8.1 Reviewer role | Not started | 5.3, 7.1 (roadmap prerequisites, not started), D-003, R1 – R6, 6.1 |

## 1. Roadmap consistency (Q0 and D-005)

**What the records say (verified):**

- ROADMAP: 6.0 depends on "Phase 3"; 6.1 is "Anthropic integration" depending on 6.0; 8.1 is "Configurable AI reviewer …" depending on 5.3 and 7.1.
- ADR-012: the Claude Code direction is accepted, "phase placement pending D-005"; the adapter "stays unbuilt until [D-003] is approved and its phase arrives" (D-003 status line).
- D-005 option A: **keep the order**; a new ADR defines 6.1 as "official Claude Code CLI adapter as a read-only reviewer (D-003); an Anthropic API adapter only when explicitly configured" and records 4.1 as a dependency of 6.0. D-005 option B additionally moves 7.1 before Phase 6.
- ADR-007: "Do not reorder major phases or change their architecture without a new decision record."

**The previously discussed direction** (adapter in 6.1; 8.1 stays where it is; 5.3 and 7.1 not skipped; any reorder recorded in an ADR) **is consistent with the records**: it is exactly D-005 option A. Option A is a *scope clarification*, not a reorder, but D-005 itself asks for it to be recorded in a new ADR. That direction was a recommendation in conversation; **D-005 is still pending and must be approved by the owner**.

**Remaining conflicts:**

1. **Executing 6.0 directly after 4.1 is a reorder.** The roadmap places Phases 4.2 – 4.6 and 5 before Phase 6. Starting 6.0 before them moves a major phase and needs its own decision record under ADR-007, even though 6.0's listed dependency ("Phase 3") would be met. D-005 option A does not authorize this. *Options:* (a) keep the roadmap order (4.1 → 4.2 → … → 5.3 → 6.0); (b) a new ADR moving 6.0 (and possibly 6.1) ahead of 4.2 – 5.3. *Recommendation:* (a). 6.0 has no consumer until an external provider exists, and 4.2 (prompt-injection hardening) and 4.3/4.5 matter more for safe local execution.
2. **8.1 is a role, 6.1 is an adapter.** Under D-005 option A, 8.1 binds the configurable reviewer *role* (ADR-008) to any capable provider, including the 6.1 Claude Code adapter. 8.1 still needs 5.3 (evidence to review) and 7.1. No conflict once D-005 option A is approved.
3. **6.1's title** ("Anthropic integration") stays ambiguous until the D-005 ADR is written. Not a factual error in the roadmap, so ROADMAP.md is left unchanged.
4. **6.0's "Depends on: Phase 3"** understates the 4.1 dependency. D-005 already notes this and says the position after Phase 4 satisfies it; changing the row would implement part of D-005, so ROADMAP.md is left unchanged.

**Q0 (unresolved):** Approve D-005 option A (new ADR: 6.1 = Claude Code read-only reviewer adapter; API adapter only when explicitly configured; 4.1 recorded as a dependency of 6.0), and keep the roadmap order for 6.0 (conflict 1, option a)? *Recommended: yes to both.*

## 2. Phase 4.1 — Policy engine

The full proposal is in **[PHASE_4.1_POLICY_ENGINE_SPEC.md](PHASE_4.1_POLICY_ENGINE_SPEC.md)**: verified current flow (§2), gaps G1 – G5 (§2.6), scope (§3), evaluation flow (§4), reason codes (§5), permission-scope analysis including D-004 (§6), approval binding and audit (§7), fail-closed table (§8), configuration (§9), decisions (§10), tests (§11).

### Decision matrix P1 – P12 (all unresolved)

| # | Exact question | Existing behaviour | Options | Security consequences | Compatibility consequences | Recommended |
|---|---|---|---|---|---|---|
| P1 | May 4.1 start while 3.2 is "macOS verified, Windows/Linux pending"? | 3.2 not marked done | (a) yes, pending items are platform verification only; (b) finish 3.2 first | None either way: the engine does not use the credential store | (b) delays 4.1 until Windows/Linux hardware is available | (a) |
| P2 | Which operations does 4.1 evaluate? | Only the executor's `needs_approval` check; other checks are separate code paths | (a) executor tool calls only; (b) also provider calls, model selection/download, config, credentials, Git, plans | (a) leaves existing, tested checks where they are; (b) centralizes but risks regressions in five tested paths | (a) is behaviour-neutral; (b) changes CLI/TUI behaviour and audit events | (a) |
| P3 | Which outcomes exist? | Binary: run, or ask (every non-read level) | (a) ALLOW / ASK / DENY + typed-confirm flag; (b) add separate `require_typed_confirmation` outcome; (c) ALLOW / DENY only | (a) adds an explicit DENY, needed for "deny by default"; `EXTERNAL` → DENY until 6.0 prevents a tool approval from standing in for egress consent | (a) unchanged for shipped (read-only) tools | (a) |
| P4 | Which reason codes? | None; free-text messages | (a) closed enum (spec §5.1); (b) free text | Enum keeps audit metadata allowlisted and free of argument text | New audit metadata only | (a) |
| P5 | Is policy configurable in 4.1? | Fixed in code | (A) code only; (B) A + tighten-only user settings; (C) rule language that can loosen | (C) lets configuration auto-approve; (B) needs a format and project-file exclusion | (A) none; (B)/(C) new config surface | (A) now; (B) later, by new decision |
| P6 | What happens when nobody can approve? | `deny_all` is asked; the denial is recorded as a **user** decision (gap G2) | (a) DENY `no_approver` before asking, no user decision recorded; (b) keep asking `deny_all` | (a) makes the journal truthful; both deny | Result identical (rejected); audit records differ | (a) |
| P7 | How are decisions audited? | `policy.*` reserved, none exist | (a) `policy.decided` critical for ASK/DENY, normal for read-only ALLOW; (b) as (a) but read-only ALLOW not recorded; (c) normal for all | Critical recording makes a journal failure block protected actions (fail closed) | (a) adds one event per read-only tool call; (b) keeps the journal size as today | (a) or (b): **owner's choice** |
| P8 | What if the engine fails? | n/a | (a) DENY `policy_error`; (b) fall back to `needs_approval` | (b) silently weakens policy on a bug | none | (a) |
| P9 | How far does one *local* tool approval reach? | One invocation (each call asks; identical calls limited) | invocation / task / session / persistent (spec §6) | Broader scopes add reuse, replay, escalation and confused-deputy risk | Task scope is not implementable before 5.2 | One invocation |
| P10 | How is an approval bound to the exact action? | In memory only, by construction (gap G3) | (a) single-use token bound to an action digest, digest not journaled; (b) also journal an HMAC; (c) leave as is | (a) makes the binding explicit and testable; unkeyed hashes of low-entropy arguments could be reversed, so none are journaled | Internal only | (a) |
| P11 | How is a protected run recorded so a crash is detected? | Not detected (gap G1): no critical `requested` intent around the run | (a) new critical intent `tool.protected_run` via `journal.critical()`; (b) change the unresolved query to treat `approval.decided/allowed` as an intent | (a) restores ADR-021's guarantee for protected tools; (b) changes 3.5 semantics for existing events | (a) adds an event type; (b) alters Phase 3.5 behaviour (rule 6 forbids) | (a); also decide whether `policy.decided` ASK is itself a critical intent (spec §7.2) |
| P12 | Are read-only tools blocked while a protected action is unresolved? | No (they record no critical event) | (a) keep allowed; (b) block | Reading cannot worsen an unknown state | (b) would block the TUI's tools until `coder audit resolve` | (a) |

### D-004 (proposed, not approved)

D-004's wording covers **premium escalation and external transfer**, not local tool approvals; the first version of this brief conflated the two (see §5). Analysis of invocation / task / session / persistent scope is in [spec §6](PHASE_4.1_POLICY_ENGINE_SPEC.md#6-permission-scope-d-004-and-local-tool-approvals). Recommendation: approve D-004's proposed resolution (separate approval per escalation, bound to provider + task + exact data categories; ask again when scope changes). It is consumed by 6.0 and 7.2; 4.1 only needs to shape its approval object so those fields can be added later. **Not a prerequisite for implementing 4.1.**

## 3. Phase 6.0 — Cloud egress gate (later; unresolved)

### Existing behaviour (verified)

- Outbound HTTP only to the configured Ollama host (`core/ollama_client.py`); default `http://localhost:11434`.
- **A non-loopback `OLLAMA_HOST` is allowed with only a warning** (`setup/doctor.py:226`; `ProviderInfo.local` from `config/settings.is_loopback_host`). Prompts then leave the machine without consent.
- Remote Ollama Cloud models are refused before each request (`model_registry.ModelRegistry.check_local`, line 243; records `security.refused`).
- `PermissionLevel.EXTERNAL_REQUIRES_APPROVAL` exists; no tool uses it. The 4.1 proposal denies it until 6.0.

### Decisions (all unresolved)

| # | Question | Recommended |
|---|---|---|
| E1 | Which operations are in scope? | Every request carrying project or conversation data to a non-loopback destination, including CLI adapters |
| E2 | Is a non-loopback Ollama host egress? | Yes — **this changes current behaviour** (a remote host that works today would need consent); owner's explicit choice |
| E3 | Data classes | Classified by source (CODER AI knows where each part came from), never guessed from content |
| E4 | Redaction rules | Secret patterns plus never-send files; paths sent project-relative. Redaction is defence in depth, not a guarantee |
| E5 | Consent scope | Per task and transfer, as D-004 proposes |
| E6 | Permitted destinations | Only the explicitly configured and selected provider; no automatic switching (ADR-014) |
| E7 | Audit unavailable | Refuse the transfer (critical intent first, ADR-021) |
| E8 | "Cost metering" | Provider-reported usage only; no estimates presented as measurements |
| E9 | Conformance suite | Gate wrapping, no unwrapped construction, cancellation, error mapping, no secrets in errors; CLI-adapter variants |

Recommended architecture (proposed): gate at the provider boundary (an `EgressGate` wrapper in the style of `AuditedProvider`), with a transport-level destination allow-list as a later backstop.

## 4. Phase 6.1 adapter and Phase 8.1 reviewer (later; unresolved)

Under D-005 option A the earlier R0 – R12 list splits into adapter decisions (6.1) and role decisions (8.1).

**Existing state (verified):** no Claude Code code exists. `claude` is installed at `/opt/homebrew/bin/claude`; it was **not** run, and its version and flags were not checked. Approved direction: ADR-012 (official CLI, `claude -p`, argument arrays, no `--bare` for subscription use), ADR-013 (no credential access), ADR-014 (no paid fallback; scrub `ANTHROPIC_API_KEY`), ADR-015 (consent), ADR-016 (reviewer never the sole authority).

**6.1 — Claude Code reviewer adapter**

| # | Question | Recommended |
|---|---|---|
| A0 | D-005 / Q0 | Option A (see §1) |
| A1 | D-003 | Approve the proposed resolution with Option A (prompt-only reviewer, built-in tools disabled, project settings and MCP excluded, neutral working directory) |
| A2 | Interface | A separate `ReviewProvider` contract (`review(packet) -> Findings`) in a new CLI-adapter category; not a `ChatProvider`, never listed in `/model` or routing as a writer |
| A3 | Environment forwarding | Minimal allow-list; no `ANTHROPIC_*`, no `CODER_AI_*_API_KEY`; `HOME` only so the official CLI finds its own login (launching it normally, ADR-013) |
| A4 | Invocation and isolation | Empty temporary working directory, tools disabled, setting sources limited, no MCP, no session persistence, JSON output, timeout and output cap. **Every flag re-verified against the installed version's official documentation and proven by tests; otherwise the integration stays disabled** |
| A5 | Version policy | Minimum version plus capability probe; refuse to run when a required flag is missing |
| A6 | Subscription wording | State only that usage limits and terms are governed by Anthropic's current plan terms; promise nothing about unlimited or automated CLI use |
| A7 | Egress integration | Every invocation passes the 6.0 gate (consent per review, bound to the packet hash) |
| A8 | Real-CLI verification | Required before enabling (tools really disabled, no writes, no MCP, API key not forwarded); only with the owner's authorization, because each run uses the owner's subscription |

**8.1 — Configurable reviewer role**

| # | Question | Recommended |
|---|---|---|
| R1 | Review packet contents and selection | CODER AI selects requirements, diff, excerpts, test evidence; the user sees the exact packet (or a faithful summary with "view full") before consenting |
| R2 | Redaction | Reuse 6.0 (E3/E4); no second redactor |
| R3 | Consent lifecycle | Per review; a changed packet asks again (D-004) |
| R4 | Findings | Strict schema (severity, file, line, claim, evidence); invalid output is rejected, never "passed"; findings are proposals checked deterministically first (ADR-016) and turned into rework for the local writer |
| R5 | Audit | `review.requested` (critical; packet hash, size, data categories) and `review.completed` (counts, CLI version, duration), linked by `causation_id`; never packet or findings text |
| R6 | Order | After 5.3 and 7.1 as the roadmap states |

**Write authority (approved direction, ADR-012/D-003 proposed):** Claude Code receives text and returns text. Ollama, through the executor and policy, stays the only writer. A write-capable integration needs its own decision record.

## 5. Corrections to the first version of this brief

| First version said | Verified fact |
|---|---|
| `_approved` records `approval.requested` and `approval.decided` "as critical events" | `approval.requested` is **normal** importance, recorded with `record()`; only `approval.decided/allowed` is critical and recorded with `require()`. A denial is recorded with `record()` |
| (omitted) | An approved protected tool run has **no critical intent/outcome pair**, so a crash mid-run is not detected as an unresolved action (G1) |
| (omitted) | With `deny_all`, automatic denials are recorded as **user** decisions (G2) |
| P9 "Approve D-004 … 4.1 then needs an approval object that binds those three" | D-004 concerns external escalation and transfer, not local tool approvals. Local approval reach is a separate question (P9 in the new numbering); D-004 is not a prerequisite for 4.1 code |
| Q0 treated as one question | Split: D-005 option A is a scope clarification (no reorder); running 6.0 directly after 4.1 **is** a reorder needing its own ADR |
| R0 – R12 all under 8.1 | Split into 6.1 adapter decisions (A0 – A8) and 8.1 role decisions (R1 – R6) |
| Executor order listed from "unknown tool" | The executor first records `tool.call/requested`, then checks cancellation and stop state, before the unknown-tool check |

## 6. Smallest next step

Answer **P1 – P12** (and preferably Q0 and D-004). With those, Phase 4.1 can be implemented as specified, behaviour-neutral for today's read-only tools, and tested against the acceptance list in [spec §11](PHASE_4.1_POLICY_ENGINE_SPEC.md#11-tests-and-acceptance-criteria-for-the-future-implementation).
