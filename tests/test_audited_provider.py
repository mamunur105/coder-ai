"""Tests for AuditedProvider: unchanged provider behaviour (including the Phase 3.3 streaming
contract) and exactly one recorded outcome per model request, with no content stored."""

import asyncio
import inspect
import json
import sqlite3
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import audit_isolation  # noqa: F401  Keeps tests off the real audit journal.

from coder_ai.audit import AuditJournal, SQLiteJournalStore
from coder_ai.config.settings import Settings
from coder_ai.providers import create_provider
from coder_ai.providers.audited import AuditedProvider, audited, invocation, unwrap
from coder_ai.providers.base import (
    ChatProvider,
    ChatReply,
    InvalidResponse,
    ModelEntry,
    ModelNotFound,
    ProviderCapabilities,
    ProviderTimeout,
    StreamEnd,
    StreamInterrupted,
    TextDelta,
    UnsupportedCapability,
    Usage,
)
from test_providers import TextOnlyProvider
from test_streaming import ScriptedStreamingProvider, collect

PROMPT = "PROMPT-CANARY please summarise /Users/someone/secret.py sk-abcdefghijklmnopqrstuvw"
ANSWER = "ANSWER-CANARY"
MESSAGES = [{"role": "system", "content": "SYSTEM-CANARY"}, {"role": "user", "content": PROMPT}]


class Recorded(unittest.TestCase):
    """A test with its own journal and helpers to read the model events in it."""

    def setUp(self) -> None:
        """Create a journal in a temporary folder."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = SQLiteJournalStore(Path(temp.name) / "audit")
        self.journal = AuditJournal(self.store)

    def wrap(self, provider: ChatProvider) -> AuditedProvider:
        """Wrap provider so it records into this test's journal."""
        return AuditedProvider(provider, self.journal)

    def events(self) -> list[dict]:
        """Return the stored model.invocation events, oldest first (none if no journal)."""
        if not self.store.path.exists():
            return []
        return [item.record for item in reversed(self.store.events(limit=100,
                                                                   type_="model.invocation"))]

    def outcomes(self) -> list[str]:
        """Return the outcomes of the stored model events, oldest first."""
        return [event["outcome"] for event in self.events()]

    def assert_no_content(self) -> None:
        """No prompt, system text, answer, streamed text, path or secret was stored."""
        conn = sqlite3.connect(self.store.path)
        try:
            text = "\n".join(row[0] for row in conn.execute("SELECT body FROM events"))
        finally:
            conn.close()
        for canary in ("PROMPT-CANARY", "SYSTEM-CANARY", ANSWER, "STREAM-CANARY", "/Users/someone",
                       "sk-abcdefghij", "secret.py"):
            self.assertNotIn(canary, text)


class StreamingProvider(ScriptedStreamingProvider):
    """A scripted streaming provider with a configurable identity."""


def stream_events(*texts: str, usage: Usage | None = None) -> list:
    """Return scripted deltas followed by a matching final event."""
    return [*(TextDelta(text) for text in texts),
            StreamEnd(ChatReply("".join(texts)), "stop", usage)]


class InterfaceTests(Recorded):
    """The wrapper is the wrapped provider as far as callers can tell."""

    def test_every_chat_provider_method_is_available(self) -> None:
        """Every public ChatProvider member exists on the wrapper and is delegated."""
        names = {name for name, _ in inspect.getmembers(ChatProvider) if not name.startswith("_")}
        wrapper = self.wrap(TextOnlyProvider())
        for name in names:
            self.assertTrue(hasattr(wrapper, name), name)
            self.assertIn(name, AuditedProvider.__dict__, f"{name} is not delegated explicitly")

    def test_identity_capabilities_and_metadata_are_unchanged(self) -> None:
        """info, capabilities, model and model metadata come from the wrapped provider."""
        inner = create_provider(Settings()).inner
        wrapper = self.wrap(inner)
        self.assertEqual(wrapper.info, inner.info)
        self.assertEqual(wrapper.capabilities, inner.capabilities)
        self.assertEqual(wrapper.model, inner.model)
        self.assertEqual(wrapper.normalize_model_id(" m:1 "), inner.normalize_model_id(" m:1 "))
        self.assertIs(wrapper.client, inner.client)
        self.assertIs(unwrap(wrapper), inner)
        self.assertIs(audited(wrapper), wrapper)
        self.assertIs(AuditedProvider(wrapper).inner, inner)
        self.assertEqual(self.events(), [])

    def test_unsupported_capabilities_are_still_refused_and_recorded(self) -> None:
        """The wrapped provider's own capability checks still apply."""
        wrapper = self.wrap(TextOnlyProvider())
        with self.assertRaises(UnsupportedCapability):
            wrapper.chat(MESSAGES, output_schema={"type": "object"})
        self.assertEqual(self.outcomes(), ["requested", "refused"])


class ChatTests(Recorded):
    """Non-streaming requests."""

    def test_chat_reply_is_unchanged_and_recorded_once(self) -> None:
        """The reply passes through; one start and one outcome are recorded."""
        inner = TextOnlyProvider()
        reply = self.wrap(inner).chat(MESSAGES)
        self.assertEqual(reply, ChatReply("plain answer"))
        self.assertEqual(inner.requests, [MESSAGES])
        events = self.events()
        self.assertEqual([event["outcome"] for event in events], ["requested", "succeeded"])
        start, end = events
        self.assertEqual(end["causation_id"], start["event_id"])
        self.assertEqual(end["provider"], {"id": "plain", "model": "plain-model"})
        self.assertEqual(end["metadata"]["operation"], "chat")
        self.assertEqual(end["metadata"]["messages"], 2)
        self.assertIn("duration_ms", end)
        self.assert_no_content()

    def test_ask_is_recorded_without_prompt_or_answer(self) -> None:
        """ask() is recorded as one request; neither prompt nor answer is stored."""
        class Asker(TextOnlyProvider):
            """Answers with a canary."""

            def ask(self, prompt: str) -> str:
                """Return the canary answer."""
                return ANSWER

        self.assertEqual(self.wrap(Asker()).ask(PROMPT), ANSWER)
        self.assertEqual(self.outcomes(), ["requested", "succeeded"])
        self.assert_no_content()

    def test_provider_errors_pass_through_and_map_to_outcomes(self) -> None:
        """Errors are re-raised unchanged; timeouts, failures and their safe messages recorded."""
        for error, outcome in ((ProviderTimeout("Ollama did not answer in 30s."), "timed_out"),
                               (ModelNotFound("m:1 is not installed."), "failed"),
                               (ValueError(f"bad {PROMPT}"), "failed")):
            class Failing(TextOnlyProvider):
                """Fails every request."""

                def _chat(self, *args, **kwargs):
                    """Raise the scripted error."""
                    raise error

            with self.subTest(error=type(error).__name__):
                with self.assertRaises(type(error)) as raised:
                    self.wrap(Failing()).chat(MESSAGES)
                self.assertIs(raised.exception, error)
                last = self.events()[-1]
                self.assertEqual(last["outcome"], outcome)
                self.assertEqual(last["error"]["kind"], getattr(error, "kind", type(error).__name__))
        self.assertEqual(self.events()[-1]["error"], {"kind": "ValueError"})
        self.assert_no_content()

    def test_tool_calls_are_counted_not_stored(self) -> None:
        """Only the number of tool calls in a reply is recorded."""
        from coder_ai.tools.schema import ToolCall

        class Calls(TextOnlyProvider):
            """Replies with two tool calls."""

            def _chat(self, *args, **kwargs):
                """Return two tool calls."""
                return ChatReply("", (ToolCall("read_file", {"path": "SECRET-ARG"}),
                                      ToolCall("list_files", {})))

        self.wrap(Calls()).chat(MESSAGES)
        self.assertEqual(self.events()[-1]["metadata"]["tool_calls"], 2)
        self.assertNotIn("SECRET-ARG", json.dumps(self.events()))

    def test_recording_failure_never_breaks_a_request(self) -> None:
        """A broken journal is reported but the reply still arrives."""
        notices = []
        self.journal.add_listener(notices.append)
        self.store.directory.mkdir()
        self.store.path.write_bytes(b"garbage")
        reply = self.wrap(TextOnlyProvider()).chat(MESSAGES)
        self.assertEqual(reply.content, "plain answer")
        self.assertEqual(self.journal.status().failures, 2)
        self.assertEqual([notice.level for notice in notices], ["warning"])

    def test_odd_identities_are_stored_safely(self) -> None:
        """A strange provider id or model name never stops recording."""
        class Odd(TextOnlyProvider):
            """Has an id and model name that are not safe identifiers."""

            @property
            def info(self):
                """Return an odd identity."""
                from coder_ai.providers.base import ProviderInfo

                return ProviderInfo("Odd-Provider", "Odd", "x", True)

        self.wrap(Odd()).chat(MESSAGES, model="/Users/someone/model weights")
        provider = self.events()[-1]["provider"]
        self.assertEqual(provider, {"id": "unknown", "model": "invalid-identifier"})

    def test_external_invocations_use_the_same_record(self) -> None:
        """invocation() records requests made outside a provider, such as setup's check."""
        with invocation("ollama", "m:1", "setup_check", journal=self.journal):
            pass
        with self.assertRaises(ProviderTimeout):
            with invocation("ollama", "m:1", "setup_check", journal=self.journal):
                raise ProviderTimeout("slow")
        self.assertEqual(self.outcomes(), ["requested", "succeeded", "requested", "timed_out"])


class StreamTests(Recorded, unittest.IsolatedAsyncioTestCase):
    """The Phase 3.3 streaming contract holds through the wrapper (acceptance gate)."""

    async def test_events_pass_through_in_order_and_usage_is_recorded(self) -> None:
        """Deltas and the final event are unchanged; the answer joins exactly."""
        script = stream_events("STREAM-CANARY ", "part two", usage=Usage(12, 34))
        events = await collect(self.wrap(StreamingProvider(script)).stream_chat(MESSAGES))
        self.assertEqual(events, script)
        self.assertEqual("".join(e.text for e in events if isinstance(e, TextDelta)),
                         events[-1].reply.content)
        last = self.events()[-1]
        self.assertEqual((last["outcome"], last["tokens"]), ("succeeded",
                                                             {"prompt": 12, "output": 34}))
        self.assertEqual(last["metadata"]["finish_reason"], "stop")
        self.assertEqual(self.outcomes(), ["requested", "succeeded"])
        self.assert_no_content()

    async def test_empty_answer_stream(self) -> None:
        """A stream with no text still ends with one final event and one outcome."""
        script = [StreamEnd(ChatReply(""), "stop", None)]
        events = await collect(self.wrap(StreamingProvider(script)).stream_chat(MESSAGES))
        self.assertEqual(events, script)
        self.assertEqual(self.outcomes(), ["requested", "succeeded"])
        self.assertNotIn("tokens", self.events()[-1])

    async def test_provider_without_streaming_still_answers_in_one_piece(self) -> None:
        """The fallback through chat() is one request with one outcome."""
        events = await collect(self.wrap(TextOnlyProvider()).stream_chat(MESSAGES))
        self.assertEqual(events, [TextDelta("plain answer"), StreamEnd(ChatReply("plain answer"))])
        self.assertEqual(self.outcomes(), ["requested", "succeeded"])
        self.assertEqual(self.events()[-1]["metadata"]["operation"], "stream")

    async def test_interrupted_stream_is_raised_and_recorded(self) -> None:
        """A stream that stops early raises StreamInterrupted, recorded as failed."""
        provider = StreamingProvider([TextDelta("partial")])
        seen = []
        with self.assertRaises(StreamInterrupted):
            async for event in self.wrap(provider).stream_chat(MESSAGES):
                seen.append(event)
        self.assertEqual(seen, [TextDelta("partial")])
        self.assertTrue(provider.closed)
        last = self.events()[-1]
        self.assertEqual((last["outcome"], last["error"]["kind"]), ("failed", "interrupted"))
        self.assertEqual(self.outcomes(), ["requested", "failed"])

    async def test_invalid_final_event_is_raised_unchanged(self) -> None:
        """The base contract's checks still run inside the wrapped provider."""
        script = [TextDelta("a"), StreamEnd(ChatReply("b"))]
        with self.assertRaises(InvalidResponse):
            await collect(self.wrap(StreamingProvider(script)).stream_chat(MESSAGES))
        self.assertEqual(self.outcomes(), ["requested", "failed"])

    async def test_cancellation_before_the_first_token(self) -> None:
        """Cancelling while waiting for the first event propagates and closes the stream."""
        gate = asyncio.Event()
        provider = StreamingProvider([gate, *stream_events("never")])
        started = asyncio.Event()

        async def consume() -> None:
            """Iterate until cancelled."""
            started.set()
            async for _ in self.wrap(provider).stream_chat(MESSAGES):
                pass

        task = asyncio.create_task(consume())
        await started.wait()
        await asyncio.sleep(0.01)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(provider.closed)
        self.assertEqual(self.outcomes(), ["requested", "cancelled"])

    async def test_cancellation_after_partial_output(self) -> None:
        """Cancelling mid-answer keeps the delivered text and records 'cancelled' once."""
        gate = asyncio.Event()
        provider = StreamingProvider([TextDelta("STREAM-CANARY"), gate, *stream_events("rest")])
        received = []
        first = asyncio.Event()

        async def consume() -> None:
            """Collect deltas until cancelled."""
            async for event in self.wrap(provider).stream_chat(MESSAGES):
                received.append(event)
                first.set()

        task = asyncio.create_task(consume())
        await first.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(received, [TextDelta("STREAM-CANARY")])
        self.assertTrue(provider.closed)
        self.assertEqual(self.outcomes(), ["requested", "cancelled"])
        self.assertNotIn("error", self.events()[-1])
        self.assert_no_content()

    async def test_early_close_before_the_end_is_cancelled(self) -> None:
        """Closing the iterator early stops the wrapped stream; recorded as cancelled once."""
        provider = StreamingProvider(stream_events("one", "two"))
        stream = self.wrap(provider).stream_chat(MESSAGES)
        self.assertEqual(await anext(stream), TextDelta("one"))
        await stream.aclose()
        self.assertTrue(provider.closed)
        self.assertEqual(self.outcomes(), ["requested", "cancelled"])

    async def test_close_after_the_final_event_is_success(self) -> None:
        """A consumer that stops right after StreamEnd records success, not cancellation."""
        stream = self.wrap(StreamingProvider(stream_events("x"))).stream_chat(MESSAGES)
        events = [await anext(stream), await anext(stream)]
        self.assertIsInstance(events[-1], StreamEnd)
        await stream.aclose()
        self.assertEqual(self.outcomes(), ["requested", "succeeded"])

    async def test_a_stream_that_is_never_started_records_nothing(self) -> None:
        """Creating the iterator alone sends nothing and records nothing."""
        stream = self.wrap(StreamingProvider(stream_events("x"))).stream_chat(MESSAGES)
        await stream.aclose()
        self.assertEqual(self.events(), [])

    async def test_deltas_are_not_delayed_by_buffering(self) -> None:
        """Each delta reaches the consumer before the provider produces the next one."""
        gate = asyncio.Event()
        provider = StreamingProvider([TextDelta("first"), gate, TextDelta("second"),
                                      StreamEnd(ChatReply("firstsecond"))])
        stream = self.wrap(provider).stream_chat(MESSAGES)
        self.assertEqual(await asyncio.wait_for(anext(stream), 1), TextDelta("first"))
        gate.set()
        rest = [event async for event in stream]
        self.assertEqual(rest[-1].reply.content, "firstsecond")


DIGEST = "sha256:" + "ab12" * 16


class BuildProvider(TextOnlyProvider):
    """A provider that reports model builds and counts every metadata request."""

    def __init__(self, build: str | None = DIGEST) -> None:
        """Report build for plain-model; start with no requests counted."""
        super().__init__()
        self.build = build
        self.metadata_calls: list[str] = []

    def list_models(self) -> list[ModelEntry]:
        """Return plain-model with its build and one model without a build."""
        self.metadata_calls.append("list_models")
        return [ModelEntry("plain-model", self.build), ModelEntry("other:1", None)]

    def model_build(self, model: str) -> str | None:
        """Return the build for plain-model."""
        self.metadata_calls.append("model_build")
        return self.build if model == "plain-model" else None


class BuildIdentityTests(Recorded):
    """The model build is recorded when the provider already reported it (Fix 3)."""

    def provider_identities(self) -> list[dict]:
        """Return the provider part of every stored model event, oldest first."""
        return [event["provider"] for event in self.events()]

    def test_reported_build_is_recorded_without_extra_requests(self) -> None:
        """A build seen in the model list is recorded, provider-qualified, for chat and ask."""
        inner = BuildProvider()
        wrapper = self.wrap(inner)
        wrapper.list_models()
        self.assertEqual(inner.metadata_calls, ["list_models"])
        wrapper.chat(MESSAGES)
        wrapper.ask(PROMPT)
        self.assertEqual(inner.metadata_calls, ["list_models"])  # Nothing more was asked.
        self.assertEqual(self.provider_identities(),
                         [{"id": "plain", "model": "plain-model", "build": DIGEST}] * 4)
        self.assert_no_content()

    def test_missing_build_is_left_out_and_nothing_breaks(self) -> None:
        """Without a reported build the request works and no build is stored or fetched."""
        inner = BuildProvider()
        wrapper = self.wrap(inner)
        self.assertEqual(wrapper.chat(MESSAGES).content, "plain answer")
        self.assertEqual(inner.metadata_calls, [])
        self.assertEqual(self.outcomes(), ["requested", "succeeded"])
        self.assertEqual(self.provider_identities(), [{"id": "plain", "model": "plain-model"}] * 2)
        wrapper.list_models()
        wrapper.chat(MESSAGES, model="other:1")  # Listed, but without a build.
        self.assertNotIn("build", self.provider_identities()[-1])

    def test_build_follows_the_latest_report(self) -> None:
        """A newer report replaces the build; a model reported without one loses it."""
        inner = BuildProvider()
        wrapper = self.wrap(inner)
        wrapper.list_models()
        inner.build = "sha256:" + "cd34" * 16
        self.assertEqual(wrapper.model_build("plain-model"), inner.build)
        wrapper.chat(MESSAGES)
        self.assertEqual(self.provider_identities()[-1]["build"], inner.build)
        inner.build = None
        self.assertIsNone(wrapper.model_build("plain-model"))
        wrapper.chat(MESSAGES)
        self.assertNotIn("build", self.provider_identities()[-1])

    def test_build_is_never_guessed_from_the_name(self) -> None:
        """A tag that looks like a digest is not taken as the build."""
        wrapper = self.wrap(BuildProvider())
        wrapper.chat(MESSAGES, model="plain-model:sha256-" + "ab12" * 16)
        self.assertNotIn("build", self.provider_identities()[-1])

    def test_unsafe_build_values_are_not_stored(self) -> None:
        """A build that is not a safe identifier (a path, a secret) is left out."""
        for value in ("/Users/someone/blob", "sk-abcdefghijklmnopqrstuvw", "a b"):
            with self.subTest(value=value):
                wrapper = self.wrap(BuildProvider(value))
                wrapper.list_models()
                wrapper.chat(MESSAGES)
                self.assertNotIn("build", self.provider_identities()[-1])
        self.assert_no_content()

    def test_stream_records_the_build(self) -> None:
        """Streaming requests carry the build too, and the stream is unchanged."""
        inner = StreamingProvider(stream_events("STREAM-", "CANARY"))
        wrapper = self.wrap(inner)
        wrapper._remember(inner.model, DIGEST)
        events = asyncio.run(collect(wrapper.stream_chat(MESSAGES)))
        self.assertEqual(events[-1].reply.content, "STREAM-CANARY")
        self.assertEqual({identity.get("build") for identity in self.provider_identities()},
                         {DIGEST})
        self.assert_no_content()

    def test_invocation_records_a_given_build(self) -> None:
        """invocation() records the build its caller already has, and none otherwise."""
        with invocation("ollama", "m:1", "setup_check", journal=self.journal, build=DIGEST):
            pass
        with invocation("ollama", "m:1", "setup_check", journal=self.journal):
            pass
        builds = [identity.get("build") for identity in self.provider_identities()]
        self.assertEqual(builds, [DIGEST, DIGEST, None, None])

    def test_ollama_digest_from_its_listing_is_recorded(self) -> None:
        """With Ollama, the /api/tags digest is used; a request asks Ollama nothing extra."""
        from test_model_registry import LOCAL_TAG, TagsClient

        from coder_ai.providers.ollama import OllamaProvider

        client = TagsClient(entries=(LOCAL_TAG,))
        wrapper = self.wrap(OllamaProvider(client))
        wrapper.describe_models()
        calls = list(client.calls)
        with unittest.mock.patch.object(OllamaProvider, "_chat",
                                        return_value=ChatReply("ANSWER-CANARY")):
            wrapper.chat(MESSAGES, model="qwen2.5-coder:7b")
        self.assertEqual(client.calls, calls)
        self.assertEqual(self.provider_identities()[-1],
                         {"id": "ollama", "model": "qwen2.5-coder:7b",
                          "build": LOCAL_TAG["digest"]})
        self.assert_no_content()


if __name__ == "__main__":
    unittest.main()
