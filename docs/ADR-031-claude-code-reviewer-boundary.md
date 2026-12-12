# ADR-031: Claude Code reviewer boundary (resolves D-003)

- **Status:** Accepted, 2026-12-12. Formal approval by the project owner on 2026-12-12. Not yet implemented (Phase 6.1).
- **Index:** [ARCHITECTURE_DECISIONS.md](ARCHITECTURE_DECISIONS.md#index). Resolves [D-003](ARCHITECTURE_DECISIONS.md#d-003-tool-and-data-boundary-for-official-cli-agents). Related: [ADR-012](ARCHITECTURE_DECISIONS.md#adr-012-official-claude-code-cli-integration), [ADR-013](ARCHITECTURE_DECISIONS.md#adr-013-no-credential-extraction-or-unofficial-authentication), [ADR-014](ARCHITECTURE_DECISIONS.md#adr-014-no-automatic-paid-api-fallback), [ADR-015](ARCHITECTURE_DECISIONS.md#adr-015-explicit-consent-for-external-data-transfer), [ADR-023](ARCHITECTURE_DECISIONS.md#adr-023-roadmap-placement-of-the-claude-code-cli-adapter), [ADR-030](ADR-030-cloud-egress-gate.md).

## Context

[ADR-012](ARCHITECTURE_DECISIONS.md#adr-012-official-claude-code-cli-integration) accepts an official Claude Code CLI adapter in Phase 6.1 as a read-only reviewer. Claude Code is a separate agent with its own tools; without an approved boundary it would bypass CODER AI's executor, policy engine, and egress gate ([ADR-003](ARCHITECTURE_DECISIONS.md#adr-003-actions-only-through-the-central-executor), [ADR-015](ARCHITECTURE_DECISIONS.md#adr-015-explicit-consent-for-external-data-transfer)). D-003 records the owner's decision. This approval does **not** resolve [D-004](ARCHITECTURE_DECISIONS.md#d-004-granularity-of-escalation-permission) escalation-consent granularity.

## Decision

1. **Role:** Claude Code and future official CLI agents integrated by CODER AI operate only as **read-only independent reviewers**, under the ten policy points in [D-003](ARCHITECTURE_DECISIONS.md#d-003-tool-and-data-boundary-for-official-cli-agents) § Approved policy (2026-12-12).

2. **Phase 6.1 mechanism — Option A (prompt-only reviewer), approved:**
   - Built-in CLI tools **disabled**.
   - No project-level Claude settings, hooks, or MCP servers for CODER AI–initiated reviews.
   - **Neutral temporary working directory**, outside the project.
   - Claude receives only a **CODER AI-generated review packet** (requirements, diff, excerpts, test evidence), redacted and shown to the user before consent.
   - Every external review transfer passes **[ADR-030](ADR-030-cloud-egress-gate.md)** (`EgressGate.transfer()`): redaction, informed user consent, audit recording.

3. **Explicitly not approved for the initial 6.1 release:**
   - **Option B** (CLI self-read worktree).
   - **Write-capable** Claude Code integration (requires a new ADR and threat model).

4. **Credentials and billing:** No credential extraction ([ADR-013](ARCHITECTURE_DECISIONS.md#adr-013-no-credential-extraction-or-unofficial-authentication)); no accidental Anthropic API billing ([ADR-014](ARCHITECTURE_DECISIONS.md#adr-014-no-automatic-paid-api-fallback)); no `--bare` for subscription use.

5. **Enforcement:** No project file modifications, arbitrary shell commands, Git writes, or bypass of CODER AI policy and executor via this adapter. Version-specific tests must prove the required CLI restrictions; if they cannot, the integration **stays disabled**.

6. **Adapter shape (from decision brief, binding for 6.1 unless superseded):** A separate review/CLI adapter category—not a `ChatProvider` writer; findings are proposals checked deterministically first ([ADR-016](ARCHITECTURE_DECISIONS.md#adr-016-independent-verification-and-definition-of-done)). See [DECISION_BRIEF_4.1_6.0_8.1.md](DECISION_BRIEF_4.1_6.0_8.1.md) §4 (A2–A8) for implementation recommendations; A1 is satisfied by this ADR.

## Consequences

- Phase **6.1** is unblocked for implementation; no adapter code ships until 6.1 is built and tested.
- [ADR-012](ARCHITECTURE_DECISIONS.md#adr-012-official-claude-code-cli-integration) boundary is decided; CLI flags must be re-verified per installed version at implementation time.
- Option B or write-capable CLI integration requires a new owner decision.
- Controlled escalation product flows ([ADR-011](ARCHITECTURE_DECISIONS.md#adr-011-optional-premium-escalation-with-explicit-permission)) still depend on **D-004** when escalation consent is finalized.

## Verification (when implemented)

- Automated: conformance, egress gate on review packets, subprocess environment scrubbing, mocked CLI.
- Manual: [MANUAL_VERIFICATION_PLAN.md](MANUAL_VERIFICATION_PLAN.md) §8.1 (owner authorization for live subscription use).