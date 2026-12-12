"""Google Gemini CLI read-only reviewer (Phase 6.3)."""

from __future__ import annotations

import time

from coder_ai import audit
from coder_ai.audit import AuditEvent, Outcome, Resource, ResourceKind
from coder_ai.context.privacy import redact_secrets
from coder_ai.providers.egress_gate import EgressApprover, EgressGate, EgressDenied, packet_from_text
from coder_ai.providers.gemini_cli.constants import EGRESS_DESTINATION, PROVIDER_ID
from coder_ai.providers.gemini_cli.invoke import run_review_cli
from coder_ai.providers.gemini_cli.output import parse_gemini_json
from coder_ai.providers.gemini_cli.probe import GeminiCliProbe, probe_gemini_cli
from coder_ai.review.base import ReviewAvailability, ReviewProvider, ReviewResult, ReviewerError
from coder_ai.review.findings import ReviewFindings, ReviewParseError
from coder_ai.review.packet import ReviewPacket

_COMPONENT = audit.actor("gemini_cli_reviewer")


class GeminiCliReviewer(ReviewProvider):
    """Prompt-only Gemini CLI reviewer with egress gating (ADR-036)."""

    def __init__(self, probe: GeminiCliProbe, gate: EgressGate) -> None:
        self._probe = probe
        self._gate = gate

    @property
    def provider_id(self) -> str:
        return PROVIDER_ID

    def availability(self) -> ReviewAvailability:
        if not self._probe.capabilities_ok or self._probe.executable is None:
            return ReviewAvailability(False, self._probe.reason, self._probe.version)
        if not self._probe.authenticated:
            return ReviewAvailability(False, self._probe.reason, self._probe.version)
        return ReviewAvailability(True, "", self._probe.version)

    def review(self, packet: ReviewPacket) -> ReviewResult:
        available = self.availability()
        if not available.available:
            raise ReviewerError(available.reason or "Gemini CLI reviewer is not available.")
        if self._probe.executable is None:
            raise ReviewerError("Gemini CLI reviewer is not available.")
        prompt = redact_secrets(packet.text())
        egress_packet = packet_from_text(PROVIDER_ID, EGRESS_DESTINATION, prompt)
        intent = AuditEvent(
            "review.requested",
            Outcome.REQUESTED,
            _COMPONENT,
            resource=Resource(ResourceKind.MODEL, audit.identifier(PROVIDER_ID)),
            metadata={
                "provider": PROVIDER_ID,
                "content_hash": egress_packet.body_hash[:32],
                "bytes": egress_packet.byte_estimate,
                "categories": len(egress_packet.categories),
            },
        )
        start = time.monotonic()

        def send() -> ReviewFindings:
            result = run_review_cli(self._probe.executable, prompt)
            if result.timed_out:
                raise ReviewerError("Gemini CLI did not finish within the time limit.")
            if result.returncode not in (0,):
                detail = result.stderr.decode("utf-8", "replace").strip()
                if not detail:
                    detail = result.stdout.decode("utf-8", "replace").strip()
                raise ReviewerError(detail or f"gemini exited with code {result.returncode}")
            if result.truncated:
                raise ReviewerError("Gemini CLI output exceeded the size limit.")
            try:
                return parse_gemini_json(result.stdout.decode("utf-8", "replace"))
            except ReviewParseError as error:
                raise ReviewerError(str(error)) from error

        journal = audit.get_journal()
        journal.record(intent)

        def _completed(outcome: Outcome, findings_count: int = 0) -> None:
            duration = time.monotonic() - start
            journal.record(AuditEvent(
                "review.completed",
                outcome,
                _COMPONENT,
                resource=Resource(ResourceKind.MODEL, audit.identifier(PROVIDER_ID)),
                causation_id=intent.event_id,
                metadata={
                    "provider": PROVIDER_ID,
                    "findings": findings_count,
                    "duration_ms": int(duration * 1000),
                    "cli_version": self._probe.version or "unknown",
                },
            ))

        try:
            findings = self._gate.transfer(egress_packet, send)
        except EgressDenied as error:
            _completed(Outcome.REFUSED)
            raise ReviewerError(str(error)) from error
        except ReviewerError:
            _completed(Outcome.FAILED)
            raise
        except Exception as error:
            _completed(Outcome.FAILED)
            raise ReviewerError(str(error)) from error
        duration = time.monotonic() - start
        _completed(Outcome.SUCCEEDED, len(findings.findings))
        return ReviewResult(findings, duration, self._probe.version)


def create_gemini_cli_reviewer(
    approver: EgressApprover | None = None,
    *,
    probe: GeminiCliProbe | None = None,
    executable: str | None = None,
) -> GeminiCliReviewer:
    """Construct the Gemini CLI reviewer using the registered or given egress approver."""
    from coder_ai.providers import egress_gate

    resolved = probe if probe is not None else probe_gemini_cli(executable)
    gate = EgressGate(approver if approver is not None else egress_gate.egress_approver())
    return GeminiCliReviewer(resolved, gate)