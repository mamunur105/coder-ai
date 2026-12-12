"""Cloud egress gate: consent, redaction and audit before data leaves this machine (Phase 6.0)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TypeVar

from coder_ai import audit
from coder_ai.audit import AuditEvent, AuditUnavailable, Outcome, Resource, ResourceKind, actor
from coder_ai.audit.events import safe_text
from coder_ai.context.privacy import redact_secrets
from collections.abc import AsyncIterator, Sequence

from coder_ai.providers.base import (
    ChatProvider,
    ChatReply,
    GenerationOptions,
    Message,
    ProviderError,
    ProviderInfo,
    StreamEnd,
    StreamEvent,
)
from coder_ai.tools.schema import ToolSpec

_COMPONENT = actor("egress_gate")
_PREVIEW_LIMIT = 4_000
_GATE_ENABLED = True
_registered_approver = None

# Allowlisted category labels recorded in audit metadata (E3).
EGRESS_CATEGORIES = frozenset({"conversation", "code_excerpt", "review_packet", "tool_output"})

T = TypeVar("T")


class EgressError(ProviderError):
    """An egress transfer was refused."""


class EgressDenied(EgressError):
    """The user or policy denied the transfer."""


def set_egress_approver(approver: EgressApprover | None) -> None:
    """Register who may approve egress (application CLI/TUI)."""
    global _registered_approver
    _registered_approver = approver


def egress_approver() -> EgressApprover | None:
    """Return the registered egress approver."""
    return _registered_approver


def gate_operational() -> bool:
    """Return True when Phase 6.0 egress controls are active."""
    return _GATE_ENABLED


def set_gate_operational(enabled: bool) -> None:
    """Enable or disable the gate (tests only)."""
    global _GATE_ENABLED
    _GATE_ENABLED = enabled


EgressApprover = Callable[["EgressConsentView"], bool]


@dataclass(frozen=True)
class EgressPacket:
    """What would be sent; used for consent and audit only."""

    provider_id: str
    destination: str
    purpose: str
    categories: tuple[str, ...]
    body_hash: str
    byte_estimate: int

    @property
    def fingerprint(self) -> str:
        """Stable id for a single-use consent grant."""
        material = json.dumps({
            "provider": self.provider_id,
            "destination": self.destination,
            "purpose": self.purpose,
            "categories": list(self.categories),
            "body_hash": self.body_hash,
        }, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(material.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class EgressConsentView:
    """What a person sees before approving one transfer."""

    provider_id: str
    destination: str
    purpose: str
    categories: tuple[str, ...]
    preview: str

    @classmethod
    def from_packet(cls, packet: EgressPacket, preview: str) -> "EgressConsentView":
        return cls(packet.provider_id, packet.destination, packet.purpose, packet.categories,
                   preview)


@dataclass
class _ConsentGrant:
    """Single-use approval bound to one packet fingerprint."""

    fingerprint: str
    used: bool = False

    def consume(self, packet: EgressPacket) -> None:
        if self.used or packet.fingerprint != self.fingerprint:
            raise EgressDenied("That egress approval does not match this transfer.")
        self.used = True


def _hash_body(text: str) -> tuple[str, int]:
    data = text.encode("utf-8")
    return hashlib.sha256(data).hexdigest(), len(data)


def packet_from_text(provider_id: str, destination: str, text: str, *,
                     purpose: str = "independent_review",
                     categories: tuple[str, ...] = ("review_packet",)) -> EgressPacket:
    """Build an egress packet from one redacted text body (review packets)."""
    for category in categories:
        if category not in EGRESS_CATEGORIES:
            raise ValueError(f"Unknown egress category {category!r}")
    body = redact_secrets(text)
    if len(body) > _PREVIEW_LIMIT:
        body = body[:_PREVIEW_LIMIT] + "\n[... truncated for egress preview]"
    digest, size = _hash_body(body)
    return EgressPacket(provider_id, safe_text(destination), purpose, categories, digest, size)


def packet_from_messages(provider_id: str, destination: str, messages: list[Message],
                         *, purpose: str = "model_chat",
                         categories: tuple[str, ...] = ("conversation",)) -> EgressPacket:
    """Build an egress packet from chat messages."""
    for category in categories:
        if category not in EGRESS_CATEGORIES:
            raise ValueError(f"Unknown egress category {category!r}")
    parts = []
    for message in messages:
        role = message.get("role", "user")
        content = message.get("content", "")
        if not isinstance(content, str):
            content = json.dumps(content, ensure_ascii=True)
        parts.append(f"{role}: {content}")
    body = redact_secrets("\n".join(parts))
    if len(body) > _PREVIEW_LIMIT:
        body = body[:_PREVIEW_LIMIT] + "\n[... truncated for egress preview]"
    digest, size = _hash_body(body)
    dest = safe_text(destination)
    return EgressPacket(provider_id, dest, purpose, categories, digest, size)


class EgressGate:
    """Enforce consent and audit for one transfer."""

    def __init__(self, approver: EgressApprover | None) -> None:
        self._approver = approver

    def transfer(self, packet: EgressPacket, send: Callable[[], T],
                 *, usage_callback: Callable[[T], dict[str, Any] | None] | None = None) -> T:
        """Record intent, obtain consent, run send(), record outcome. Refuse when not allowed."""
        if not gate_operational():
            raise EgressDenied("Sending data outside this computer is not supported yet.")
        preview = f"Provider: {packet.provider_id}\nDestination: {packet.destination}\n"
        preview += f"Purpose: {packet.purpose}\nCategories: {', '.join(packet.categories)}\n"
        preview += f"About {packet.byte_estimate} bytes (redacted preview hash "
        preview += f"{packet.body_hash[:12]}…)."
        intent = AuditEvent(
            "egress.requested",
            Outcome.REQUESTED,
            _COMPONENT,
            resource=Resource(ResourceKind.MODEL, audit.identifier(packet.provider_id)),
            metadata={
                "destination": packet.destination,
                "purpose": packet.purpose,
                "categories": len(packet.categories),
                "content_hash": packet.body_hash[:32],
                "bytes": packet.byte_estimate,
            },
        )
        journal = audit.get_journal()
        try:
            with journal.critical(intent) as action:
                if self._approver is None:
                    action.set_outcome(Outcome.DENIED)
                    raise EgressDenied("Not sent: egress needs your approval and none is available.")
                approved = self._approver(EgressConsentView.from_packet(packet, preview)) is True
                decision = AuditEvent(
                    "egress.decided",
                    Outcome.ALLOWED if approved else Outcome.DENIED,
                    audit.USER if approved else _COMPONENT,
                    resource=Resource(ResourceKind.MODEL, audit.identifier(packet.provider_id)),
                    causation_id=intent.event_id,
                    metadata={"approved": approved, "content_hash": packet.body_hash[:32]},
                )
                audit.get_journal().require(decision)
                if not approved:
                    action.set_outcome(Outcome.DENIED)
                    raise EgressDenied("Not sent: you did not approve this transfer.")
                grant = _ConsentGrant(packet.fingerprint)
                grant.consume(packet)
                try:
                    result = send()
                except Exception as error:
                    action.set_outcome(Outcome.FAILED)
                    raise
                usage = usage_callback(result) if usage_callback else None
                transferred = AuditEvent(
                    "egress.transferred",
                    Outcome.SUCCEEDED,
                    _COMPONENT,
                    resource=Resource(ResourceKind.MODEL, audit.identifier(packet.provider_id)),
                    causation_id=decision.event_id,
                    metadata=_usage_metadata(usage),
                )
                audit.get_journal().record(transferred)
                action.set_outcome(Outcome.SUCCEEDED)
                return result
        except AuditUnavailable as error:
            raise EgressDenied(f"Not sent: {error}") from error

    def authorize(self, packet: EgressPacket) -> str:
        """Obtain consent for a streaming transfer; call complete() when the stream ends."""
        if not gate_operational():
            raise EgressDenied("Sending data outside this computer is not supported yet.")
        preview = f"Provider: {packet.provider_id}\nDestination: {packet.destination}\n"
        preview += f"Purpose: {packet.purpose}\nCategories: {', '.join(packet.categories)}"
        intent = AuditEvent(
            "egress.requested",
            Outcome.REQUESTED,
            _COMPONENT,
            resource=Resource(ResourceKind.MODEL, audit.identifier(packet.provider_id)),
            metadata={
                "destination": packet.destination,
                "purpose": packet.purpose,
                "categories": len(packet.categories),
                "content_hash": packet.body_hash[:32],
                "bytes": packet.byte_estimate,
            },
        )
        journal = audit.get_journal()
        journal.require(intent)
        if self._approver is None:
            raise EgressDenied("Not sent: egress needs your approval and none is available.")
        approved = self._approver(EgressConsentView.from_packet(packet, preview)) is True
        decision = AuditEvent(
            "egress.decided",
            Outcome.ALLOWED if approved else Outcome.DENIED,
            audit.USER if approved else _COMPONENT,
            resource=Resource(ResourceKind.MODEL, audit.identifier(packet.provider_id)),
            causation_id=intent.event_id,
            metadata={"approved": approved, "content_hash": packet.body_hash[:32]},
        )
        journal.require(decision)
        if not approved:
            raise EgressDenied("Not sent: you did not approve this transfer.")
        _ConsentGrant(packet.fingerprint).consume(packet)
        return decision.event_id

    def complete(self, decision_id: str, outcome: Outcome,
                 usage: dict[str, Any] | None = None) -> None:
        """Record the end of a stream transfer."""
        audit.get_journal().record(AuditEvent(
            "egress.transferred",
            outcome,
            _COMPONENT,
            causation_id=decision_id,
            metadata=_usage_metadata(usage),
        ))


def _usage_metadata(usage: dict[str, Any] | None) -> dict[str, Any]:
    if not usage:
        return {}
    meta: dict[str, Any] = {}
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        value = usage.get(key)
        if isinstance(value, int) and value >= 0:
            meta[key] = value
    return meta


class EgressGatedProvider(ChatProvider):
    """Wrap a provider so every chat/stream passes the egress gate."""

    def __init__(self, inner: ChatProvider, gate: EgressGate) -> None:
        self._inner = inner
        self._gate = gate

    @property
    def info(self) -> ProviderInfo:
        return self._inner.info

    @property
    def capabilities(self):
        return self._inner.capabilities

    @property
    def model(self) -> str:
        return self._inner.model

    def ask(self, prompt: str) -> str:
        packet = packet_from_messages(self.info.id, self.info.endpoint,
                                      [{"role": "user", "content": prompt}],
                                      purpose="model_ask")
        return self._gate.transfer(packet, lambda: self._inner.ask(prompt))

    def _chat(self, messages: list[Message], *, model: str, tools: Sequence[ToolSpec] | None,
              output_schema: dict[str, Any] | None, options: GenerationOptions,
              unload_after: bool, timeout: float | None) -> ChatReply:
        packet = packet_from_messages(self.info.id, self.info.endpoint, messages)
        return self._gate.transfer(
            packet,
            lambda: self._inner._chat(messages, model=model, tools=tools,
                                      output_schema=output_schema, options=options,
                                      unload_after=unload_after, timeout=timeout),
            usage_callback=_usage_from_reply,
        )

    async def stream_chat(self, messages: Sequence[Message], *, model: str | None = None,
                          options: GenerationOptions | None = None,
                          timeout: float | None = None) -> AsyncIterator[StreamEvent]:
        from contextlib import aclosing

        packet = packet_from_messages(self.info.id, self.info.endpoint, list(messages))
        decision_id = self._gate.authorize(packet)
        ended: StreamEnd | None = None
        try:
            async with aclosing(self._inner.stream_chat(messages, model=model, options=options,
                                                        timeout=timeout)) as events:
                async for event in events:
                    if isinstance(event, StreamEnd):
                        ended = event
                    yield event
        except GeneratorExit:
            self._gate.complete(decision_id, Outcome.CANCELLED)
            raise
        except BaseException:
            self._gate.complete(decision_id, Outcome.FAILED)
            raise
        self._gate.complete(decision_id, Outcome.SUCCEEDED, _usage_from_stream_end(ended))


def _usage_from_reply(reply: ChatReply) -> dict[str, Any] | None:
    usage = getattr(reply, "usage", None)
    if usage is None:
        return None
    if hasattr(usage, "prompt_tokens"):
        return {"prompt_tokens": usage.prompt_tokens,
                "completion_tokens": usage.completion_tokens,
                "total_tokens": usage.total_tokens}
    return usage if isinstance(usage, dict) else None


def _usage_from_stream_end(ended: StreamEnd | None) -> dict[str, Any] | None:
    if ended is None or ended.usage is None:
        return None
    usage = ended.usage
    return {"prompt_tokens": usage.prompt_tokens, "completion_tokens": usage.completion_tokens,
            "total_tokens": usage.total_tokens}


def egress_wrap(provider: ChatProvider, approver: EgressApprover | None) -> ChatProvider:
    """Return provider unchanged when local; otherwise wrap with the egress gate."""
    if provider.info.local:
        return provider
    return EgressGatedProvider(provider, EgressGate(approver))


def unwrap_egress(provider: ChatProvider) -> ChatProvider:
    """Return the inner provider if wrapped."""
    if isinstance(provider, EgressGatedProvider):
        return provider._inner
    return provider