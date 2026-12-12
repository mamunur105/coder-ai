"""Phase 6.0: cloud egress gate (ADR-030)."""

import unittest
import unittest.mock

import audit_isolation  # noqa: F401

from coder_ai import audit
from coder_ai.audit import AuditJournal, set_journal
from coder_ai.providers.base import ChatProvider, ChatReply, GenerationOptions, ProviderCapabilities, ProviderInfo
from coder_ai.providers.egress_gate import (
    EgressDenied,
    EgressGate,
    EgressGatedProvider,
    egress_wrap,
    gate_operational,
    packet_from_messages,
    set_gate_operational,
)
from coder_ai.providers.registry import create_provider
from test_audit_integration import FailingStore, Journaled


class RemoteProvider(ChatProvider):
    """Non-local provider double."""

    def __init__(self) -> None:
        self.sent = False
        self._info = ProviderInfo("remote", "Remote", "https://api.example.com", local=False)

    @property
    def info(self) -> ProviderInfo:
        return self._info

    @property
    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(native_tool_calling=False, structured_output=False, streaming=True)

    @property
    def model(self) -> str:
        return "m"

    def _chat(self, messages, *, model, tools, output_schema, options, unload_after, timeout):
        self.sent = True
        return ChatReply(content="ok", message={"role": "assistant", "content": "ok"})

    def ask(self, prompt: str) -> str:
        self.sent = True
        return "ok"


class EgressGateTests(Journaled):
    """Consent, audit and refusal."""

    def test_remote_chat_refused_without_approver(self) -> None:
        inner = RemoteProvider()
        gate = EgressGate(None)
        wrapped = EgressGatedProvider(inner, gate)
        with self.assertRaises(EgressDenied):
            wrapped.chat([{"role": "user", "content": "hi"}])
        self.assertFalse(inner.sent)

    def test_transfer_with_approval(self) -> None:
        inner = RemoteProvider()
        gate = EgressGate(lambda _view: True)
        wrapped = EgressGatedProvider(inner, gate)
        reply = wrapped.chat([{"role": "user", "content": "hi"}])
        self.assertEqual(reply.content, "ok")
        types = [event["type"] for event in self.records()]
        self.assertIn("egress.requested", types)
        self.assertIn("egress.decided", types)
        self.assertIn("egress.transferred", types)

    def test_audit_unavailable_refuses(self) -> None:
        self.audit_store.failing = True
        inner = RemoteProvider()
        gate = EgressGate(lambda _view: True)
        wrapped = EgressGatedProvider(inner, gate)
        with self.assertRaises(EgressDenied):
            wrapped.chat([{"role": "user", "content": "hi"}])

    def test_redaction_in_packet_hash(self) -> None:
        packet = packet_from_messages("p", "host", [
            {"role": "user", "content": "sk-test-secret12345678901234567890123456"},
        ])
        self.assertNotIn("sk-test", packet.body_hash)

    def test_loopback_ollama_not_wrapped(self) -> None:
        from coder_ai.config.settings import Settings

        settings = Settings(provider="ollama", model="m", ollama_host="http://127.0.0.1:11434")
        client = unittest.mock.MagicMock()
        client.model = "m"
        client.base_url = "http://127.0.0.1:11434"
        with unittest.mock.patch("coder_ai.core.ollama_client.OllamaClient", return_value=client):
            provider = create_provider(settings)
        from coder_ai.providers.audited import AuditedProvider

        self.assertIsInstance(provider, AuditedProvider)
        self.assertFalse(isinstance(provider._inner, EgressGatedProvider))

    def test_gate_disabled_blocks_policy_path(self) -> None:
        set_gate_operational(False)
        self.addCleanup(lambda: set_gate_operational(True))
        from coder_ai.policy import Reason, decide, PolicyRequest

        decision = decide(PolicyRequest("x", "external_requires_approval", False, True))
        self.assertEqual(decision.reason, Reason.EGRESS_GATE_UNAVAILABLE)


if __name__ == "__main__":
    unittest.main()