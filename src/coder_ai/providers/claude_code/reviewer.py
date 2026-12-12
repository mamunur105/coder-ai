"""Claude Code read-only reviewer (Phase 6.1)."""

from __future__ import annotations

import time

from coder_ai import audit
from coder_ai.audit import AuditEvent, Outcome, Resource, ResourceKind
from coder_ai.context.privacy import redact_secrets
from coder_ai.providers.claude_code.constants import EGRESS_DESTINATION, PROVIDER_ID
from coder_ai.providers.claude_code.invoke import run_review_cli
from coder_ai.providers.claude_code.probe import ClaudeCliProbe, probe_claude_cli
from coder_ai.providers.egress_gate import EgressApprover, EgressGate, EgressDenied, packet_from_text
from coder_ai.review.base import ReviewAvailability, ReviewProvider, ReviewResult
from coder_ai.review.findings import ReviewFindings, ReviewParseError, parse_findings_payload
from coder_ai.review.packet import ReviewPacket

_COMPONENT = audit.actor("claude_code_reviewer")


class ReviewerError(Exception):
    """The reviewer could not complete."""


class ClaudeCodeReviewer(ReviewProvider):
    """Prompt-only Claude Code reviewer with egress gating."""

    def __init__(self, probe: ClaudeCliProbe, gate: EgressGate) -> None:
        self._probe = probe
        self._gate = gate

    @property
    def provider_id(self) -> str:
        return PROVIDER_ID

    def availability(self) -> ReviewAvailability:
        if not self._probe.enabled:
            return ReviewAvailability(False, self._probe.reason, self._probe.version)
        return ReviewAvailability(True, "", self._probe.version)

    def review(self, packet: ReviewPacket) -> ReviewResult:
        available = self.availability()
        if not available.available:
            raise ReviewerError(available.reason or "Claude Code reviewer is not available.")
        if self._probe.executable is None:
            raise ReviewerError("Claude Code reviewer is not available.")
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
                raise ReviewerError("Claude Code did not finish within the time limit.")
            if result.returncode not in (0,):
                detail = result.stderr.decode("utf-8", "replace").strip()
                raise ReviewerError(detail or f"claude exited with code {result.returncode}")
            if result.truncated:
                raise ReviewerError("Claude Code output exceeded the size limit.")
            try:
                return parse_findings_payload(result.stdout.decode("utf-8", "replace"))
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


def create_claude_code_reviewer(
    approver: EgressApprover | None = None,
    *,
    probe: ClaudeCliProbe | None = None,
    executable: str | None = None,
) -> ClaudeCodeReviewer:
    """Construct the Claude Code reviewer using the registered or given egress approver."""
    from coder_ai.providers import egress_gate

    resolved = probe if probe is not None else probe_claude_cli(executable)
    gate = EgressGate(approver if approver is not None else egress_gate.egress_approver())
    return ClaudeCodeReviewer(resolved, gate)