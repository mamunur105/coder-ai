"""Phase 6.2: OpenAI provider adapter."""

from __future__ import annotations

import json
import unittest
from unittest import mock

import httpx

import audit_isolation  # noqa: F401

from coder_ai.config.settings import Settings
from coder_ai.providers.base import (
    GenerationOptions,
    ModelNotFound,
    ProviderConfigurationError,
    ProviderUnavailable,
)
from coder_ai.providers.conformance import assert_egress_protected, ConformanceError
from coder_ai.providers.credentials import Secret
from coder_ai.providers.egress_gate import egress_wrap, set_gate_operational
from coder_ai.providers.egress_gate import set_egress_approver
from coder_ai.providers.openai import DEFAULT_BASE_URL, OpenAIProvider
from coder_ai.providers.registry import create_provider
from coder_ai.tools.schema import ParamSpec, ToolSpec
from coder_ai.tools.permissions import PermissionLevel
from test_audit_integration import Journaled

ECHO = ToolSpec(
    "echo",
    "Echo text.",
    PermissionLevel.READ_ONLY,
    lambda args: args,
    (ParamSpec("text", "string", "Text.", required=True),),
)


class OpenAIProviderTests(unittest.TestCase):
    """HTTP mapping and error normalization."""

    def setUp(self) -> None:
        self.calls: list[tuple[str, str, object]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content) if request.content else None
            path = request.url.path
            self.calls.append((request.method, path, body))
            if path.endswith("/models"):
                return httpx.Response(200, json={
                    "data": [{"id": "gpt-4o-mini", "object": "model"}],
                })
            if path.endswith("/chat/completions"):
                if body and body.get("stream"):
                    lines = [
                        'data: {"choices":[{"delta":{"content":"Hi"}}]}\n\n',
                        'data: {"choices":[{"finish_reason":"stop"}],"usage":{"prompt_tokens":1,"completion_tokens":2}}\n\n',
                        "data: [DONE]\n\n",
                    ]
                    return httpx.Response(200, content="".join(lines))
                return httpx.Response(200, json={
                    "choices": [{"message": {"role": "assistant", "content": " ok "}}],
                    "usage": {"prompt_tokens": 3, "completion_tokens": 4},
                })
            return httpx.Response(404, json={"error": "missing"})

        transport = httpx.MockTransport(handler)
        client = httpx.Client(base_url=DEFAULT_BASE_URL, transport=transport)
        async_client = httpx.AsyncClient(base_url=DEFAULT_BASE_URL, transport=transport)
        self.provider = OpenAIProvider(
            Secret("sk-test"),
            model="gpt-4o-mini",
            client=client,
            async_client=async_client,
        )

    def test_identity_is_non_local(self) -> None:
        info = self.provider.info
        self.assertEqual(info.id, "openai")
        self.assertFalse(info.local)
        self.assertEqual(info.endpoint, DEFAULT_BASE_URL)

    def test_chat_request_shape(self) -> None:
        reply = self.provider.chat(
            [{"role": "user", "content": "hello"}],
            tools=[ECHO],
            output_schema={"type": "object", "properties": {}, "additionalProperties": False},
            options=GenerationOptions(temperature=0.2, max_output_tokens=100),
        )
        self.assertEqual(reply.content, " ok ")
        method, path, body = self.calls[-1]
        self.assertTrue(path.endswith("/chat/completions"))
        self.assertEqual(method, "POST")
        assert isinstance(body, dict)
        self.assertEqual(body["model"], "gpt-4o-mini")
        self.assertFalse(body["stream"])
        self.assertIn("tools", body)
        self.assertEqual(body["response_format"]["type"], "json_schema")

    def test_models_list(self) -> None:
        models = self.provider.list_models()
        self.assertEqual([item.name for item in models], ["gpt-4o-mini"])

    def test_errors_normalized(self) -> None:
        transport = httpx.MockTransport(lambda _req: httpx.Response(401, json={"error": "bad key"}))
        provider = OpenAIProvider(
            Secret("sk-test"),
            client=httpx.Client(base_url=DEFAULT_BASE_URL, transport=transport),
            async_client=httpx.AsyncClient(base_url=DEFAULT_BASE_URL, transport=transport),
        )
        with self.assertRaises(ProviderConfigurationError):
            provider.ask("x")

        transport2 = httpx.MockTransport(
            lambda _req: httpx.Response(404, json={"error": "model"}))
        provider2 = OpenAIProvider(
            Secret("sk-test"),
            client=httpx.Client(base_url=DEFAULT_BASE_URL, transport=transport2),
            async_client=httpx.AsyncClient(base_url=DEFAULT_BASE_URL, transport=transport2),
        )
        with self.assertRaises(ModelNotFound):
            provider2.ask("x")


class OpenAIRegistryTests(Journaled):
    """Provider factory and egress wrapping."""

    def test_create_openai_requires_key(self) -> None:
        settings = Settings(provider="openai", model="gpt-4o-mini")
        with self.assertRaises(Exception):
            create_provider(settings, credentials=_EmptyStore())

    def test_create_openai_wraps_egress(self) -> None:
        set_gate_operational(True)
        set_egress_approver(lambda _v: True)
        settings = Settings(provider="openai", model="gpt-4o-mini")
        provider = create_provider(settings, credentials=_Store())
        assert_egress_protected(provider)

    def test_unwrapped_openai_fails_conformance(self) -> None:
        bare = OpenAIProvider(Secret("sk-test"))
        with self.assertRaises(ConformanceError):
            assert_egress_protected(bare)


class _Store:
    def resolve(self, provider_id: str, environ=None):
        from coder_ai.providers.credentials import ResolvedKey

        return ResolvedKey(Secret("sk-test"), "store", None)


class _EmptyStore:
    def resolve(self, provider_id: str, environ=None):
        return None


if __name__ == "__main__":
    unittest.main()