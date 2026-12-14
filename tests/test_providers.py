"""Tests for the provider-neutral interface, the Ollama adapter and provider selection.

Nothing here needs a running Ollama server or network access: HTTP calls are replaced by
controlled test doubles, and a guard fails any test that would open a real connection.
"""

import io
import os
import socket
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import httpx

import audit_isolation  # noqa: F401  Keeps tests off the real audit journal.

from coder_ai.cli import main
from coder_ai.config.settings import ConfigError, DEFAULT_CONFIG_TEMPLATE, Settings, resolve_settings
from coder_ai.core.ollama_client import OllamaClient
from coder_ai.providers import (
    ChatProvider,
    ChatReply,
    GenerationOptions,
    InvalidResponse,
    ModelEntry,
    ModelNotFound,
    ProviderCapabilities,
    ProviderError,
    ProviderInfo,
    ProviderTimeout,
    ProviderUnavailable,
    UnknownProviderError,
    UnsupportedCapability,
    as_provider,
    create_provider,
)
from coder_ai.providers.audited import AuditedProvider, unwrap
from coder_ai.providers.ollama import CAPABILITIES, OllamaProvider, map_error
from coder_ai.tools.capability import CAP_UNSUPPORTED, CapabilityGate
from coder_ai.tools.permissions import PermissionLevel
from coder_ai.tools.schema import ParamSpec, ToolCall, ToolSpec
from coder_ai.tools.validation import TEXT_ONLY, UNSUPPORTED, VERIFIED, validate_tool_calling
from coder_ai.tools.validation_store import ValidationStore
from coder_ai.ui.app import CoderApp
from test_agent import AgentTestCase, PlanningOllama, two_tasks
from test_tools import ScriptedClient, reply, tool_call

URL = "http://localhost:11434"
REQUEST = httpx.Request("POST", f"{URL}/api/chat")
ECHO = ToolSpec("echo", "Echo text.", PermissionLevel.READ_ONLY, lambda args: args,
                (ParamSpec("text", "string", "Text.", required=True),))


def no_network(*args, **kwargs):
    """Fail any attempt to open a real network connection."""
    raise AssertionError(f"Unexpected network access: {args!r}")


class NoNetworkTestCase(unittest.TestCase):
    """Fail the test if anything tries to open a socket."""

    def setUp(self) -> None:
        """Block socket connections for the duration of the test."""
        patcher = mock.patch.object(socket.socket, "connect", no_network)
        patcher.start()
        self.addCleanup(patcher.stop)


def response(body: object, status: int = 200) -> httpx.Response:
    """Return an HTTP response with a JSON body."""
    return httpx.Response(status, json=body, request=REQUEST)


class TextOnlyProvider(ChatProvider):
    """A provider without native tool calling or structured output, as a contract test double."""

    def __init__(self) -> None:
        """Record requests."""
        self.requests: list[list[dict]] = []

    @property
    def info(self) -> ProviderInfo:
        """Return a local test identity."""
        return ProviderInfo("plain", "Plain", "local", True)

    @property
    def capabilities(self) -> ProviderCapabilities:
        """Support chat only."""
        return ProviderCapabilities(chat=True)

    @property
    def model(self) -> str:
        """Return the configured model."""
        return "plain-model"

    def _chat(self, messages, *, model, tools, output_schema, options, unload_after, timeout):
        """Record the request and answer with text."""
        self.requests.append(messages)
        return ChatReply("plain answer")

    def ask(self, prompt: str) -> str:
        """Answer with text."""
        return "plain answer"


class ContractTests(unittest.TestCase):
    """The provider-neutral contract and its explicit handling of unsupported capabilities."""

    def test_capabilities_are_reported_and_unknown_names_are_unsupported(self) -> None:
        """supports() answers only for real capability names."""
        caps = ProviderCapabilities(chat=True, structured_output=True)
        self.assertTrue(caps.supports("structured_output"))
        self.assertFalse(caps.supports("native_tool_calling"))
        self.assertFalse(caps.supports("teleport"))
        self.assertEqual(set(caps.to_dict()), {"chat", "structured_output", "native_tool_calling",
                                               "streaming", "model_listing", "model_identity",
                                               "context_window_info"})

    def test_unsupported_tools_and_schema_are_refused_before_any_request(self) -> None:
        """Asking for tools or a schema the provider lacks raises, and nothing is sent."""
        provider = TextOnlyProvider()
        with self.assertRaises(UnsupportedCapability):
            provider.chat([{"role": "user", "content": "x"}], tools=[ECHO])
        with self.assertRaises(UnsupportedCapability):
            provider.chat([{"role": "user", "content": "x"}], output_schema={"type": "object"})
        self.assertEqual(provider.requests, [])
        self.assertEqual(provider.chat([{"role": "user", "content": "x"}]).content, "plain answer")

    def test_optional_features_default_to_unknown_or_unsupported(self) -> None:
        """Defaults never pretend a capability exists."""
        provider = TextOnlyProvider()
        with self.assertRaises(UnsupportedCapability):
            provider.list_models()
        with self.assertRaises(UnsupportedCapability):
            provider.tool_definitions([ECHO])
        self.assertIsNone(provider.model_build("m"))
        self.assertIsNone(provider.runtime_context("m"))
        self.assertIsNone(provider.max_context("m"))

    def test_errors_share_one_base_with_kinds(self) -> None:
        """Every normalized error is a ProviderError with a distinct kind."""
        kinds = {cls.kind for cls in (ProviderError, ProviderUnavailable, ProviderTimeout,
                                      ModelNotFound, InvalidResponse, UnsupportedCapability)}
        self.assertEqual(len(kinds), 6)
        for cls in (ProviderUnavailable, ProviderTimeout, ModelNotFound, InvalidResponse,
                    UnsupportedCapability):
            self.assertTrue(issubclass(cls, ProviderError))

    def test_as_provider(self) -> None:
        """Providers pass through, Ollama-style clients are wrapped (and audited), other
        objects are refused."""
        provider = TextOnlyProvider()
        self.assertIs(as_provider(provider), provider)
        wrapped = as_provider(ScriptedClient([]))
        self.assertIsInstance(wrapped, AuditedProvider)
        self.assertIsInstance(unwrap(wrapped), OllamaProvider)
        self.assertIs(as_provider(wrapped), wrapped)
        with self.assertRaises(TypeError):
            as_provider(object())


class ErrorMappingTests(unittest.TestCase):
    """Ollama and HTTP failures become normalized provider errors."""

    def test_mapping(self) -> None:
        """Each failure maps to its kind and keeps its message."""
        missing = httpx.HTTPStatusError("404 Not Found", request=REQUEST,
                                        response=httpx.Response(404, request=REQUEST))
        broken = httpx.HTTPStatusError("500 Server Error", request=REQUEST,
                                       response=httpx.Response(500, request=REQUEST))
        cases = [(httpx.ConnectError("refused"), ProviderUnavailable),
                 (httpx.ReadTimeout("slow"), ProviderTimeout),
                 (missing, ModelNotFound), (broken, ProviderError),
                 (OSError("disk"), ProviderError), (ValueError("bad json"), InvalidResponse),
                 (KeyError("message"), InvalidResponse), (TypeError("odd"), InvalidResponse)]
        for error, expected in cases:
            with self.subTest(error=type(error).__name__):
                mapped = map_error(error)
                self.assertIs(type(mapped), expected)
                self.assertEqual(str(mapped), str(error))
                self.assertIs(mapped.__cause__, error)

    def test_programming_errors_are_not_hidden(self) -> None:
        """Unrelated exceptions are returned unchanged so they still surface."""
        error = RuntimeError("bug")
        self.assertIs(map_error(error), error)


class OllamaAdapterTests(NoNetworkTestCase):
    """The Ollama adapter against controlled HTTP responses."""

    def setUp(self) -> None:
        """Create an adapter for a local Ollama with a fixed model."""
        super().setUp()
        self.provider = OllamaProvider(OllamaClient(model="qwen2.5-coder:7b", base_url=URL))

    def test_identity_and_capabilities(self) -> None:
        """Report Ollama, its endpoint, locality and capabilities without contacting it."""
        info = self.provider.info
        self.assertEqual((info.id, info.name, info.endpoint, info.local),
                         ("ollama", "Ollama", URL, True))
        self.assertFalse(OllamaProvider(OllamaClient(base_url="http://gpu-box:11434")).info.local)
        self.assertEqual(self.provider.capabilities, CAPABILITIES)
        self.assertTrue(CAPABILITIES.native_tool_calling and CAPABILITIES.structured_output)
        self.assertTrue(CAPABILITIES.streaming)
        self.assertEqual(self.provider.model, "qwen2.5-coder:7b")

    def test_successful_generation_and_wire_format(self) -> None:
        """Neutral options, schema, tools and unload map onto Ollama's /api/chat request."""
        with mock.patch("httpx.post", return_value=response(
                {"message": {"role": "assistant", "content": " hello "}})) as post:
            reply = self.provider.chat([{"role": "user", "content": "hi"}], tools=[ECHO],
                                       output_schema={"type": "object"},
                                       options=GenerationOptions(temperature=0, max_output_tokens=50),
                                       unload_after=True, timeout=9)
        self.assertEqual((reply.content, reply.tool_calls, reply.tool_call_problem),
                         (" hello ", (), None))
        self.assertEqual(reply.message, {"role": "assistant", "content": "hello", "tool_calls": None})
        payload = post.call_args.kwargs["json"]
        self.assertEqual(post.call_args.kwargs["timeout"], 9)
        self.assertEqual(payload["model"], "qwen2.5-coder:7b")
        self.assertEqual(payload["options"], {"temperature": 0, "num_predict": 50})
        self.assertEqual(payload["format"], {"type": "object"})
        self.assertEqual(payload["keep_alive"], 0)
        self.assertFalse(payload["stream"])
        tool = payload["tools"][0]
        self.assertEqual((tool["type"], tool["function"]["name"]), ("function", "echo"))
        self.assertEqual(tool["function"]["parameters"]["required"], ["text"])

    def test_defaults_send_no_optional_fields(self) -> None:
        """A plain request carries no options, format, tools or keep_alive."""
        with mock.patch("httpx.post", return_value=response(
                {"message": {"role": "assistant", "content": "ok"}})) as post:
            self.provider.chat([{"role": "user", "content": "hi"}], model="other:1b")
        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["model"], "other:1b")
        for key in ("options", "format", "tools", "keep_alive"):
            self.assertNotIn(key, payload)

    def test_structured_tool_calls_with_string_arguments(self) -> None:
        """Parse JSON string arguments inside a structured tool_calls entry."""
        calls = [{"function": {"name": "echo", "arguments": '{"text": "hi"}'}}]
        with mock.patch("httpx.post", return_value=response(
                {"message": {"role": "assistant", "content": "", "tool_calls": calls}})):
            reply = self.provider.chat([{"role": "user", "content": "x"}], tools=[ECHO])
        self.assertEqual(reply.tool_calls, (ToolCall("echo", {"text": "hi"}, 0),))

    def test_structured_tool_calls(self) -> None:
        """Structured calls are normalized and echoed back unchanged in the history message."""
        calls = [{"function": {"name": "echo", "arguments": {"text": "a"}}},
                 {"function": {"name": "echo", "arguments": {"text": "b"}}}]
        with mock.patch("httpx.post", return_value=response(
                {"message": {"role": "assistant", "content": "", "tool_calls": calls}})):
            reply = self.provider.chat([{"role": "user", "content": "x"}], tools=[ECHO])
        self.assertEqual(reply.tool_calls, (ToolCall("echo", {"text": "a"}, 0),
                                            ToolCall("echo", {"text": "b"}, 1)))
        self.assertEqual(reply.message["tool_calls"], calls)

    def test_text_only_tool_call_is_not_a_call(self) -> None:
        """A tool call written as text stays text."""
        text = '{"name": "echo", "arguments": {"text": "hi"}}'
        with mock.patch("httpx.post", return_value=response(
                {"message": {"role": "assistant", "content": text}})):
            reply = self.provider.chat([{"role": "user", "content": "x"}], tools=[ECHO])
        self.assertEqual((reply.content, reply.tool_calls), (text, ()))

    def test_malformed_tool_calls_are_reported(self) -> None:
        """A non-list tool_calls field is a problem, never a call."""
        with mock.patch("httpx.post", return_value=response(
                {"message": {"content": "", "tool_calls": {"function": "echo"}}})):
            reply = self.provider.chat([{"role": "user", "content": "x"}], tools=[ECHO])
        self.assertEqual(reply.tool_calls, ())
        self.assertIn("not a list", reply.tool_call_problem)

    def test_connection_failures_and_invalid_responses(self) -> None:
        """Failures become normalized errors."""
        cases = [(httpx.ConnectError("refused", request=REQUEST), ProviderUnavailable),
                 (httpx.ReadTimeout("slow", request=REQUEST), ProviderTimeout),
                 (response({"error": "model not found"}, 404), ModelNotFound),
                 (response({"error": "boom"}, 500), ProviderError),
                 (response(["not", "an", "object"]), InvalidResponse),
                 (response({"no_message": True}), InvalidResponse),
                 (httpx.Response(200, text="not json", request=REQUEST), InvalidResponse)]
        for outcome, expected in cases:
            with self.subTest(expected=expected.__name__, outcome=str(outcome)[:30]):
                effect = {"side_effect": outcome} if isinstance(outcome, Exception) \
                    else {"return_value": outcome}
                with mock.patch("httpx.post", **effect), self.assertRaises(expected):
                    self.provider.chat([{"role": "user", "content": "x"}])

    def test_ask(self) -> None:
        """A one-shot prompt returns text, and failures are normalized."""
        with mock.patch("httpx.post", return_value=response({"message": {"content": "answer"}})):
            self.assertEqual(self.provider.ask("hi"), "answer")
        with mock.patch("httpx.post", side_effect=httpx.ConnectError("refused", request=REQUEST)), \
                self.assertRaises(ProviderUnavailable):
            self.provider.ask("hi")

    def test_model_availability_and_identity(self) -> None:
        """List models and identify the exact build; unknown models have no build."""
        tags = {"models": [{"name": "qwen2.5-coder:7b", "digest": "sha256:abc"},
                           {"name": "llama3:latest", "digest": "sha256:def"}, "junk"]}
        with mock.patch("httpx.get", return_value=response(tags)):
            self.assertEqual(self.provider.list_models(),
                             [ModelEntry("qwen2.5-coder:7b", "sha256:abc"),
                              ModelEntry("llama3:latest", "sha256:def")])
            self.assertEqual(self.provider.model_build("qwen2.5-coder:7b"), "sha256:abc")
            self.assertEqual(self.provider.model_build("llama3"), "sha256:def")
            self.assertIsNone(self.provider.model_build("missing:1b"))
        with mock.patch("httpx.get", side_effect=httpx.ConnectError("down", request=REQUEST)):
            self.assertIsNone(self.provider.model_build("qwen2.5-coder:7b"))
            with self.assertRaises(ProviderUnavailable):
                self.provider.list_models()

    def test_context_lengths(self) -> None:
        """Read runtime and maximum context lengths; failures mean unknown."""
        ps = {"models": [{"name": "qwen2.5-coder:7b", "context_length": 8192}]}
        show = {"model_info": {"qwen2.context_length": 32768}}
        with mock.patch("httpx.get", return_value=response(ps)), \
                mock.patch("httpx.post", return_value=response(show)):
            self.assertEqual(self.provider.runtime_context("qwen2.5-coder:7b"), 8192)
            self.assertIsNone(self.provider.runtime_context("other"))
            self.assertEqual(self.provider.max_context("qwen2.5-coder:7b"), 32768)
        with mock.patch("httpx.get", side_effect=OSError("down")), \
                mock.patch("httpx.post", side_effect=OSError("down")):
            self.assertIsNone(self.provider.runtime_context("qwen2.5-coder:7b"))
            self.assertIsNone(self.provider.max_context("qwen2.5-coder:7b"))


class ToolCallingCapabilityTests(NoNetworkTestCase):
    """Native, text-only and unsupported tool calling stay distinct."""

    def test_verified_and_text_only_through_the_adapter(self) -> None:
        """Ollama models are still tested; a text-written call is text_only."""
        good = reply(calls=[tool_call("report_ready", status="ok")])
        verified = validate_tool_calling(OllamaProvider(ScriptedClient([good, good, good])), "m:1")
        self.assertEqual(verified.status, VERIFIED)
        text = validate_tool_calling(OllamaProvider(ScriptedClient(
            [reply('{"name": "report_ready", "arguments": {"status": "ok"}}')])), "m:1")
        self.assertEqual(text.status, TEXT_ONLY)
        self.assertIn("Ollama's structured tool-call interface", text.reason)

    def test_non_message_reply_fails_validation(self) -> None:
        """A reply that is not a message object fails the test."""
        result = validate_tool_calling(OllamaProvider(ScriptedClient(["not a message"])), "m:1")
        self.assertEqual(result.status, "failed")

    def test_unsupported_provider_is_never_tested_or_saved(self) -> None:
        """Without native tool calling, nothing is sent and nothing is stored."""
        provider = TextOnlyProvider()
        result = validate_tool_calling(provider, "plain-model")
        self.assertEqual(result.status, UNSUPPORTED)
        self.assertEqual(provider.requests, [])
        with tempfile.TemporaryDirectory() as folder:
            store = ValidationStore(Path(folder) / "tool-validation.json")
            capability = CapabilityGate(store).verify(provider, "plain-model", "sha256:x")
            self.assertEqual(capability.state, CAP_UNSUPPORTED)
            self.assertFalse(capability.enabled)
            self.assertIn("does not support native", capability.notice())
            self.assertIsNone(store.current("plain-model", "sha256:x"))


class ProviderSelectionTests(NoNetworkTestCase):
    """Choosing the provider from configuration."""

    def setUp(self) -> None:
        """Create a temporary config folder."""
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.config = Path(self._tmp.name) / "config.toml"

    def test_default_is_ollama_without_network(self) -> None:
        """Existing settings select Ollama, and creating it contacts nothing."""
        with mock.patch("httpx.get", side_effect=no_network), \
                mock.patch("httpx.post", side_effect=no_network):
            provider = create_provider(Settings())
            app = CoderApp()
        self.assertIsInstance(provider, AuditedProvider)
        self.assertIsInstance(unwrap(provider), OllamaProvider)
        self.assertEqual((provider.info.id, provider.model, provider.info.endpoint),
                         ("ollama", "qwen2.5-coder:7b", URL))
        self.assertIsInstance(unwrap(app.provider), OllamaProvider)

    def test_old_config_files_still_work(self) -> None:
        """A config with only [ollama] keeps working and selects Ollama."""
        self.config.write_text('[ollama]\nhost = "http://gpu-box:11434"\nmodel = "llama3:8b"\n')
        settings, sources = resolve_settings(self.config, {})
        self.assertEqual(settings, Settings("http://gpu-box:11434", "llama3:8b", "ollama"))
        self.assertEqual(sources["provider"], "default")
        provider = create_provider(settings)
        self.assertEqual((provider.model, provider.info.endpoint), ("llama3:8b", "http://gpu-box:11434"))

    def test_provider_from_file_and_environment(self) -> None:
        """The file and CODER_AI_PROVIDER select a provider; names are case-insensitive."""
        self.config.write_text('provider = "Ollama"\n')
        settings, sources = resolve_settings(self.config, {})
        self.assertEqual((settings.provider, sources["provider"]), ("ollama", str(self.config)))
        settings, sources = resolve_settings(self.config, {"CODER_AI_PROVIDER": "ollama"})
        self.assertEqual(sources["provider"], "CODER_AI_PROVIDER")

    def test_invalid_provider_configuration(self) -> None:
        """Unknown or malformed provider values give clear errors."""
        self.config.write_text('provider = "anthropic"\n')
        with self.assertRaisesRegex(ConfigError, r"Unknown provider 'anthropic'\. Available providers: "
                                                 r"ollama\..*config\.toml"):
            resolve_settings(self.config, {})
        self.config.write_text('provider = 5\n')
        with self.assertRaisesRegex(ConfigError, "provider must be a non-empty string"):
            resolve_settings(self.config, {})
        self.config.write_text("")
        with self.assertRaisesRegex(ConfigError, "CODER_AI_PROVIDER"):
            resolve_settings(self.config, {"CODER_AI_PROVIDER": "cloud"})
        with self.assertRaises(UnknownProviderError):
            create_provider(Settings(provider="cloud"))

    def test_default_template_is_valid_and_selects_ollama(self) -> None:
        """The commented template parses and documents the provider setting."""
        self.config.write_text(DEFAULT_CONFIG_TEMPLATE)
        self.assertEqual(resolve_settings(self.config, {})[0].provider, "ollama")
        self.assertIn('# provider = "ollama"', DEFAULT_CONFIG_TEMPLATE)


class AppProviderTests(unittest.IsolatedAsyncioTestCase):
    """The terminal UI talks only to the provider."""

    async def test_unsupported_provider_keeps_tools_off(self) -> None:
        """A provider without native tool calling is reported, and plain chat still works."""
        from coder_ai.tools import ToolRuntime, Workspace
        from test_tool_ui import FixedGate

        with tempfile.TemporaryDirectory() as folder:
            gate = FixedGate(None)
            app = CoderApp(Settings(model="plain-model"), tools=ToolRuntime(Workspace(Path(folder)), gate))
            provider = TextOnlyProvider()
            app.provider = provider
            async with app.run_test() as pilot:
                for _ in range(100):
                    await pilot.pause(0.02)
                    if app.capability is not None:
                        break
                else:
                    self.fail("the capability check did not finish in time")
                self.assertEqual(app.capability.state, CAP_UNSUPPORTED)
                self.assertFalse(app.tools_active())
                await pilot.click("#prompt")
                await pilot.press(*"hi", "enter")
                await app.workers.wait_for_complete()
                await pilot.pause()
                log = " ".join(" ".join(line.text for line in app.query_one("#conversation").lines).split())
        self.assertIn("provider does not support native structured tool calls", log)
        self.assertIn("plain answer", log)
        self.assertEqual(provider.requests, [])
        self.assertEqual(gate.verified, [])


class PlanCliProviderTests(AgentTestCase):
    """`coder plan` builds its provider from the configuration."""

    def run_plan(self, environ: dict[str, str]) -> tuple[int, str, str, PlanningOllama]:
        """Run `coder plan create` with a fake Ollama client class and extra environment."""
        output, errors = io.StringIO(), io.StringIO()
        fake = PlanningOllama([two_tasks()])
        cwd = os.getcwd()
        os.chdir(self.root)
        try:
            with mock.patch("coder_ai.context.store.context_root", return_value=self.store_dir), \
                    mock.patch("coder_ai.context.limits.config_path", return_value=self.base / "c.toml"), \
                    mock.patch("coder_ai.config.settings.config_path", return_value=self.base / "c.toml"), \
                    mock.patch("coder_ai.context.project._Detector.git"), \
                    mock.patch("coder_ai.core.ollama_client.OllamaClient", return_value=fake), \
                    mock.patch.dict(os.environ, environ), \
                    redirect_stdout(output), redirect_stderr(errors):
                code = main(["plan", "create", "add export"])
        finally:
            os.chdir(cwd)
        return code, output.getvalue(), errors.getvalue(), fake

    def test_default_provider_plans_through_ollama(self) -> None:
        """Without provider settings, planning goes through the Ollama adapter."""
        code, text, _, fake = self.run_plan({})
        self.assertEqual(code, 0)
        self.assertIn("Tasks (2):", text)
        self.assertEqual(len(fake.requests), 1)
        self.assertIsNotNone(fake.requests[0]["format"])

    def test_invalid_provider_is_a_configuration_error(self) -> None:
        """An unknown provider stops with exit code 2 before anything is sent."""
        code, _, errors, fake = self.run_plan({"CODER_AI_PROVIDER": "cloud"})
        self.assertEqual(code, 2)
        self.assertIn("Unknown provider 'cloud'", errors)
        self.assertEqual(fake.requests, [])


if __name__ == "__main__":
    unittest.main()
