# ADR-030: Cloud egress gate and provider conformance (Phase 6.0)

- **Status:** Implemented (Phase 6.0), 2026-12-12. Implements [ADR-002](ARCHITECTURE_DECISIONS.md#adr-002-local-only-first-cloud-only-with-consent), [ADR-015](ARCHITECTURE_DECISIONS.md#adr-015-explicit-consent-for-external-data-transfer), and the Phase 6.0 row in [ROADMAP.md](ROADMAP.md).
- **Verification:** automated tests on macOS (`tests/test_egress_gate.py`, `tests/test_provider_conformance.py`, updated policy tests). **Not verified:** manual checks in [MANUAL_VERIFICATION_PLAN.md](MANUAL_VERIFICATION_PLAN.md); Windows/Linux; live cloud or remote-Ollama transfers.
- **Index:** [ARCHITECTURE_DECISIONS.md](ARCHITECTURE_DECISIONS.md#index). Related: [ADR-022](ADR-022-policy-engine.md), [ADR-023](ARCHITECTURE_DECISIONS.md#adr-023-roadmap-placement-of-the-claude-code-cli-adapter).

## Context

Phase 4.1 denied `external_requires_approval` tools until an egress gate existed. Phase 6.0 must ensure no adapter sends project or conversation data off this machine without consent, redaction, audit, and fail-closed behaviour. Decision brief items E1–E9 were not individually approved; this ADR records the implemented choices aligned with approved ADR-015 and the **proposed** D-004 resolution (per-transfer consent), without treating D-004 as formally approved.

## Decisions

1. **Scope (E1):** Every transfer of classified project or conversation data to a non-local destination (non-loopback HTTP host today; CLI adapters in 6.1) passes `EgressGate.transfer()`.
2. **Local vs egress (E2):** Loopback Ollama (`127.0.0.1`, `localhost`) is not egress. Any other configured Ollama host requires the gate before `chat` / `stream_chat`.
3. **Data classes (E3):** Categories are chosen by CODER AI from the transfer kind (`conversation`, `code_excerpt`, `review_packet`, `tool_output`), never inferred from payload content alone.
4. **Redaction (E4):** Payloads are redacted with the existing secret redactor and capped before consent; audit stores a hash and sizes only.
5. **Consent (E5):** One explicit approval per transfer fingerprint (provider, destination, purpose, categories, content hash). Aligns with the proposed D-004 per-transfer model; plan approval is not consent.
6. **Destinations (E6):** Only the configured provider endpoint; no automatic switching (ADR-014).
7. **Audit unavailable (E7):** Critical `egress.requested` must be recorded before send; otherwise the transfer is refused.
8. **Cost metering (E8):** Optional provider-reported token counts may be attached to `egress.transferred`; no invented cost figures.
9. **Conformance (E9):** External providers must be constructed through `egress_wrap()`; tests assert wrapping and gate behaviour.
10. **Policy:** With the gate operational, `external_requires_approval` tools receive Ask (not Deny). Without the gate or an approver, transfers are denied.

## Consequences

- Remote `OLLAMA_HOST` values that worked before now need per-request egress consent.
- **D-003** was approved 2026-12-12 ([ADR-031](ADR-031-claude-code-reviewer-boundary.md)); the gate is required for CLI review transfers in Phase 6.1.
- D-004 escalation wording is still **proposed**; this gate uses the same per-transfer binding shape for when D-004 is approved.