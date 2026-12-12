"""Tests for /model in the terminal UI: listing, session-only switching and the remote guard.

Every provider is a fake Ollama with recorded /api/tags data: no network, no running Ollama,
no credentials.
"""

import threading
from pathlib import Path
from unittest import mock

import audit_isolation  # noqa: F401  Keeps tests off the real audit journal.

from coder_ai.config.settings import Settings
from coder_ai.providers.ollama import OllamaProvider
from coder_ai.tools import ToolRuntime, Workspace
from coder_ai.tools.capability import CAP_VERIFIED, SOURCE_STORED, Capability, CapabilityGate
from coder_ai.tools.validation import VERIFIED, ValidationResult
from coder_ai.tools.validation_store import ValidationStore
from coder_ai.ui.app import CoderApp
from coder_ai.ui.approval import ConfirmScreen
from test_context import FakeOllama
from test_context_ui import MODEL, ContextUITestCase

OTHER = "other:2b"
CLOUD = "big:cloud"
TAGS = [{"name": MODEL, "digest": "sha256:first"},
        {"name": OTHER, "digest": "sha256:other"},
        {"name": CLOUD, "digest": "sha256:cloud", "remote_host": "https://ollama.com:443",
         "remote_model": "big"}]


class SwitchFake(FakeOllama):
    """A fake Ollama that lists several models and records which endpoints were used."""

    def __init__(self, model: str, calls: list, tags: list | None = None,
                 replies: list | None = None) -> None:
        """Share the call log between instances, as one server would."""
        super().__init__(model, replies=replies or ["first answer", "second answer"])
        self.calls = calls
        self.entries = TAGS if tags is None else tags
        self.down = False

    def tags(self) -> dict:
        """Return the recorded model list, or fail like an unreachable server."""
        self.calls.append(("tags", self.model))
        if self.down:
            from coder_ai.providers.base import ProviderUnavailable

            raise ProviderUnavailable("connection refused")
        return {"models": list(self.entries)}

    def chat_once(self, messages, **kwargs) -> dict:
        """Record a chat request for this client's model."""
        self.calls.append(("chat", kwargs.get("model") or self.model))
        return super().chat_once(messages, **kwargs)

    async def chat_stream(self, messages, **kwargs):
        """Record a streamed request for this client's model."""
        self.calls.append(("stream", kwargs.get("model") or self.model))
        async for event in super().chat_stream(messages, **kwargs):
            yield event


def flat(text: str) -> str:
    """Return text with all whitespace collapsed, since the log wraps long lines."""
    return " ".join(text.split())


class ModelCommandTests(ContextUITestCase):
    """`/model` lists models and switches this session only, after confirmation."""

    def setUp(self) -> None:
        """Share one call log; new provider instances come from a patched factory."""
        super().setUp()
        self.calls: list = []
        self.created: list[OllamaProvider] = []
        patcher = mock.patch("coder_ai.ui.app.create_provider", side_effect=self.create)
        patcher.start()
        self.addCleanup(patcher.stop)
        writes = mock.patch("coder_ai.config.editor.set_configured_model",
                            side_effect=AssertionError("the config file must not change"))
        writes.start()
        self.addCleanup(writes.stop)

    def create(self, settings: Settings) -> OllamaProvider:
        """Create a new provider instance for the settings, as create_provider does."""
        provider = OllamaProvider(SwitchFake(settings.model, self.calls))
        self.created.append(provider)
        return provider

    def model_app(self, gate: CapabilityGate | None = None, model: str = MODEL) -> CoderApp:
        """Return an app on the fake server, with tools if a gate is given."""
        tools = ToolRuntime(Workspace(self.root), gate) if gate is not None else None
        app = CoderApp(Settings(model=model), tools=tools, context=self.context())
        app.provider = OllamaProvider(SwitchFake(model, self.calls))
        self.created.clear()
        return app

    async def switch(self, pilot, name: str, answer: str | None = "yes") -> None:
        """Type /model NAME and answer the confirmation (None leaves it open)."""
        await self.send(pilot, f"/model {name}")
        await self.wait_for(pilot, lambda: isinstance(pilot.app.screen, ConfirmScreen))
        if answer == "escape":
            await pilot.press("escape")
        elif answer is not None:
            await pilot.click(f"#{answer}")
        await pilot.pause()

    async def test_model_lists_models_and_capabilities(self) -> None:
        """/model shows each model's availability, locality and the session model's profile."""
        app = self.model_app()
        async with app.run_test() as pilot:
            await self.ready(pilot)
            await self.send(pilot, "/model")
            await self.wait_for(pilot, lambda: "Models from Ollama" in self.log_text(app))
            text = flat(self.log_text(app))
        self.assertIn(f"* {MODEL} available local tools: not tested", text)
        self.assertIn(f"{OTHER} available local tools: not tested", text)
        self.assertIn(f"{CLOUD} available remote (refused)", text)
        self.assertIn(f"Capabilities of {MODEL}", text)
        self.assertIn("native_tool_calling: unknown (none)", text)
        self.assertNotIn(("chat", MODEL), self.calls)

    async def test_session_only_switch_keeps_the_conversation(self) -> None:
        """A confirmed switch uses a new provider instance; history and config stay."""
        app = self.model_app()
        async with app.run_test() as pilot:
            await self.ready(pilot)
            await self.send(pilot, "hello")
            await self.wait_for(pilot, lambda: app.last_answer == "first answer")
            old = app.provider
            history = list(app.conversation_history)
            turns = [turn.content for turn in app.context.session.turns]
            await self.switch(pilot, OTHER)
            await self.wait_for(pilot, lambda: f"Context window for {OTHER}" in self.log_text(app))
            self.assertIsNot(app.provider, old)
            self.assertIs(app.provider, self.created[-1])
            self.assertEqual((app.provider.model, old.model), (OTHER, MODEL))
            self.assertEqual(app.settings.model, OTHER)
            self.assertEqual(app.conversation_history, history)
            self.assertEqual([turn.content for turn in app.context.session.turns], turns)
            self.assertIn("your config file is unchanged", flat(self.log_text(app)))
            self.assertIn(f"Local AI: {OTHER}", str(app.query_one("#status").render()))
            await self.send(pilot, "again")
            await self.wait_for(pilot, lambda: app.last_answer == "first answer"
                                and len(app.conversation_history) == 4)
        self.assertIn(("stream", OTHER), self.calls)
        self.assertEqual(app.conversation_history[-1], f"AI ({OTHER}):\nfirst answer")
        self.assertEqual(app.context.last_window.tokens > 0, True)

    async def test_declining_changes_nothing(self) -> None:
        """No, Escape, or a declined dialog keep the current provider instance."""
        app = self.model_app()
        async with app.run_test() as pilot:
            await self.ready(pilot)
            old = app.provider
            for answer in ("no", "escape"):
                await self.switch(pilot, OTHER, answer)
                await self.wait_for(pilot, lambda: not app._switching)
                self.assertIs(app.provider, old)
            self.assertEqual(self.log_text(app).count("The model was not changed."), 2)
        self.assertEqual(self.created, [])

    async def test_invalid_selections_are_refused(self) -> None:
        """Missing, remote, unknown and current models are refused without a dialog."""
        app = self.model_app()
        async with app.run_test() as pilot:
            await self.ready(pilot)
            for name, text in (("missing:1b", "not installed"), (CLOUD, "runs remotely"),
                               (MODEL, "already this session's model")):
                await self.send(pilot, f"/model {name}")
                await self.wait_for(pilot, lambda: text in flat(self.log_text(app)))
                self.assertFalse(isinstance(app.screen, ConfirmScreen))
            app.provider.client.down = True
            app.models.refresh()
            await self.send(pilot, f"/model {OTHER}")
            await self.wait_for(pilot,
                                lambda: "availability is unknown" in flat(self.log_text(app)))
            self.assertFalse(app._switching)
        self.assertEqual(self.created, [])

    async def test_switching_is_refused_while_anything_runs(self) -> None:
        """Chat, streaming, tool turns and planning block a switch, before and after the dialog."""
        app = self.model_app()
        async with app.run_test() as pilot:
            await self.ready(pilot)
            for attribute, value, text in (
                    ("_chat_worker", object(), "an answer is being streamed"),
                    ("_turn", object(), "a tool turn is running"),
                    ("_plan_cancel", threading.Event(), "planning is running")):
                setattr(app, attribute, value)
                app.handle_command(f"/model {OTHER}")
                await pilot.pause()
                self.assertIn(f"The model was not changed: {text}", flat(self.log_text(app)))
                setattr(app, attribute, None)
            app.query_one("#prompt").disabled = True
            app.handle_command(f"/model {OTHER}")
            await pilot.pause()
            self.assertIn("a request is running", flat(self.log_text(app)))
            app.query_one("#prompt").disabled = False
            # Something starts while the dialog is open: the switch is still refused.
            await self.switch(pilot, OTHER, answer=None)
            app._turn = object()
            await pilot.click("#yes")
            await pilot.pause()
            app._turn = None
            self.assertEqual(app.provider.model, MODEL)
        self.assertEqual(self.created, [])

    async def test_switching_is_refused_during_a_real_stream(self) -> None:
        """While an answer streams, /model is refused and the stream is unaffected."""
        import asyncio

        from test_streaming import StreamingFake, StreamServer, end, line

        gate = asyncio.Event()
        server = StreamServer([line("par"), gate, line("tial"), end()])
        app = self.app(StreamingFake(server))
        async with app.run_test() as pilot:
            await self.ready(pilot)
            await self.send(pilot, "question")
            await self.wait_for(pilot, lambda: server.streams and server.streams[0].waiting.is_set())
            old = app.provider
            app.handle_command(f"/model {OTHER}")
            await pilot.pause()
            self.assertIn("The model was not changed: an answer is being streamed",
                          flat(self.log_text(app)))
            gate.set()
            await self.wait_for(pilot, lambda: app.last_answer == "partial")
            self.assertIs(app.provider, old)

    async def test_tools_stay_off_until_the_new_build_is_verified(self) -> None:
        """A verified result for one build never carries over to the switched-to model."""
        store = ValidationStore(Path(self._tmp.name) / "tool-validation.json")
        store.save(ValidationResult(MODEL, VERIFIED, "ok"), "sha256:first", None, "ollama")
        store.save(ValidationResult(OTHER, VERIFIED, "ok"), "sha256:OLD-BUILD", None, "ollama")
        gate = CapabilityGate(store)
        gate.verify = mock.Mock(side_effect=lambda provider, model, digest: Capability(
            model, "not_observed", "runtime"))
        app = self.model_app(gate)
        async with app.run_test() as pilot:
            await self.ready(pilot)
            await self.wait_for(pilot, lambda: app.capability is not None)
            self.assertTrue(app.tools_active())
            old = app.provider
            await self.switch(pilot, OTHER)
            self.assertFalse(app.tools_active())  # Off at once, before the new check.
            await self.wait_for(pilot, lambda: gate.verify.called and app.capability is not None)
            self.assertEqual(gate.verify.call_args.args[1:], (OTHER, "sha256:other"))
            self.assertIs(gate.verify.call_args.args[0], app.provider)
            self.assertFalse(app.tools_active())
            # A late result for the previous provider instance is ignored.
            app._capability_ready(Capability(OTHER, CAP_VERIFIED, SOURCE_STORED), old)
            self.assertEqual(app.capability.state, "not_observed")
            self.assertFalse(app.tools_active())

    async def test_provider_command_stays_offline_and_safe(self) -> None:
        """/provider points to /model and still reads no model list and no key."""
        app = self.model_app()
        async with app.run_test() as pilot:
            await self.ready(pilot)
            before = list(self.calls)
            await self.send(pilot, "/provider")
            await pilot.pause()
            text = self.log_text(app)
        self.assertIn("/model", text)
        self.assertEqual(self.calls, before)


class RemoteModelGuardTests(ContextUITestCase):
    """A remote model configured for the session is refused before anything is sent."""

    def app_for(self, model: str, gate: CapabilityGate | None = None):
        """Return an app on the fake server whose session model is model."""
        calls: list = []
        tools = ToolRuntime(Workspace(self.root), gate) if gate is not None else None
        app = CoderApp(Settings(model=model), tools=tools, context=self.context())
        app.provider = OllamaProvider(SwitchFake(model, calls))
        return app, calls

    async def test_chat_planning_and_tool_check_refuse_a_remote_model(self) -> None:
        """Streaming chat, planning and the tool-call test never reach a remote model."""
        gate = CapabilityGate(ValidationStore(Path(self._tmp.name) / "v.json"))
        gate.verify = mock.Mock(side_effect=AssertionError("tool test sent to a remote model"))
        app, calls = self.app_for(CLOUD, gate)
        async with app.run_test() as pilot:
            await self.ready(pilot)
            await self.wait_for(pilot,
                                lambda: "Project tools are disabled" in flat(self.log_text(app)))
            await self.send(pilot, "hello")
            await self.wait_for(pilot, lambda: "Model refused" in flat(self.log_text(app)))
            await self.send(pilot, "/plan create add a feature")
            await self.wait_for(pilot,
                                lambda: flat(self.log_text(app)).count("runs remotely") >= 3)
            self.assertIsNone(app._plan_cancel)
        self.assertFalse(any(kind in ("chat", "stream") for kind, _ in calls))
        gate.verify.assert_not_called()

    async def test_unconfirmed_locality_sends_nothing(self) -> None:
        """If the model list cannot be read, the request is not sent."""
        app, calls = self.app_for(MODEL)
        app.provider.client.down = True
        async with app.run_test() as pilot:
            await self.ready(pilot)
            await self.send(pilot, "hello")
            await self.wait_for(pilot, lambda: "Could not confirm" in flat(self.log_text(app)))
        self.assertFalse(any(kind in ("chat", "stream") for kind, _ in calls))
