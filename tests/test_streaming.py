"""Tests for provider streaming (Phase 3.3): the async contract, Ollama's /api/chat stream and the
TUI's incremental answer with cancellation, using in-memory HTTP streams only."""

import asyncio
import json
import socket
import time
import unittest
from unittest import mock

import httpx

import audit_isolation  # noqa: F401  Keeps tests off the real audit journal.

from coder_ai.core.ollama_client import OllamaClient
from coder_ai.providers.base import (
    ChatReply,
    GenerationOptions,
    InvalidResponse,
    ModelNotFound,
    ProviderCapabilities,
    ProviderError,
    ProviderTimeout,
    ProviderUnavailable,
    StreamEnd,
    StreamInterrupted,
    TextDelta,
    UnsupportedCapability,
    Usage,
)
from coder_ai.providers.ollama import OllamaProvider
from coder_ai.tools.capability import CAP_TEXT_ONLY, CAP_VERIFIED
from test_context import FakeOllama
from test_context_ui import MODEL, ContextUITestCase
from test_providers import TextOnlyProvider
from test_tool_ui import FixedGate
from test_tools import reply, tool_call

CONTROL = set(map(chr, [*range(0x00, 0x09), *range(0x0B, 0x20), *range(0x7F, 0xA0)]))


class NetworkGuard:
    """Count and refuse socket connections, so tests prove they never reach a network."""

    def __init__(self, test: unittest.TestCase) -> None:
        """Patch socket.connect for the test's duration."""
        self.attempts = 0
        patcher = mock.patch.object(socket.socket, "connect", self.refuse)
        patcher.start()
        test.addCleanup(patcher.stop)

    def refuse(self, *args, **kwargs):
        """Record the attempt and refuse it."""
        self.attempts += 1
        raise OSError("network access is blocked in tests")


def line(content: str | None = None, done: bool = False, **extra) -> bytes:
    """Return one /api/chat NDJSON line."""
    event: dict = {"done": done, **extra}
    if content is not None:
        event["message"] = {"role": "assistant", "content": content}
    return (json.dumps(event, ensure_ascii=False) + "\n").encode()


def end(**extra) -> bytes:
    """Return the final /api/chat event."""
    return line("", True, done_reason="stop", **extra)


class GatedStream(httpx.AsyncByteStream):
    """An HTTP response body served piece by piece; an asyncio.Event pauses it until set.

    An exception in the pieces is raised as the transport would raise it; closed records that the
    client closed the response.
    """

    def __init__(self, pieces: list) -> None:
        """Store the pieces."""
        self.pieces = pieces
        self.closed = False
        self.waiting = asyncio.Event()

    async def __aiter__(self):
        """Yield bytes, waiting at each gate."""
        for piece in self.pieces:
            if isinstance(piece, asyncio.Event):
                self.waiting.set()
                await piece.wait()
                self.waiting.clear()
            elif isinstance(piece, BaseException):
                raise piece
            else:
                yield piece

    async def aclose(self) -> None:
        """Record that the response was closed."""
        self.closed = True


class StreamServer:
    """A fake Ollama /api/chat endpoint behind httpx.MockTransport, recording each request."""

    def __init__(self, *bodies: list, status: int = 200) -> None:
        """Serve one body per request, in order."""
        self.bodies = list(bodies)
        self.status = status
        self.requests: list[httpx.Request] = []
        self.streams: list[GatedStream] = []
        self.transport = httpx.MockTransport(self.handle)

    async def handle(self, request: httpx.Request) -> httpx.Response:
        """Answer one request with the next body."""
        self.requests.append(request)
        body = self.bodies.pop(0)
        if isinstance(body, BaseException):
            raise body
        stream = GatedStream(body)
        self.streams.append(stream)
        return httpx.Response(self.status, stream=stream)

    def payload(self, index: int = 0) -> dict:
        """Return a recorded request body."""
        return json.loads(self.requests[index].content)

    def client(self, model: str = "m:1b") -> OllamaClient:
        """Return a client whose streaming requests go to this server."""
        return OllamaClient(model=model, stream_transport=self.transport)


async def collect(stream) -> list:
    """Return every event of an async stream."""
    return [event async for event in stream]


MESSAGES = [{"role": "user", "content": "hi"}]


class ScriptedStreamingProvider(TextOnlyProvider):
    """A streaming provider whose _stream_chat yields scripted events, for contract tests."""

    def __init__(self, events: list) -> None:
        """Store events; an asyncio.Event among them pauses the stream until set."""
        super().__init__()
        self.events = events
        self.closed = False

    @property
    def capabilities(self) -> ProviderCapabilities:
        """Support chat and streaming."""
        return ProviderCapabilities(chat=True, streaming=True)

    async def _stream_chat(self, messages, *, model, options, timeout):
        """Yield the scripted events, recording when the stream is closed."""
        try:
            for event in self.events:
                if isinstance(event, asyncio.Event):
                    await event.wait()
                else:
                    yield event
        finally:
            self.closed = True


class StreamingContractTests(unittest.IsolatedAsyncioTestCase):
    """ChatProvider.stream_chat: event order, the join invariant and same-provider fallback."""

    def setUp(self) -> None:
        """Block the network."""
        self.network = NetworkGuard(self)

    def tearDown(self) -> None:
        """No test may reach a network."""
        self.assertEqual(self.network.attempts, 0)

    async def test_provider_without_streaming_answers_in_one_piece(self) -> None:
        """No streaming: the same provider's chat() is used and its whole answer is one delta."""
        provider = TextOnlyProvider()
        events = await collect(provider.stream_chat(MESSAGES))
        self.assertEqual(events, [TextDelta("plain answer"), StreamEnd(ChatReply("plain answer"))])
        self.assertEqual(provider.requests, [MESSAGES])

    async def test_fallback_with_empty_answer_has_no_empty_delta(self) -> None:
        """An empty non-streamed answer yields only the final event."""
        provider = TextOnlyProvider()
        provider._chat = lambda messages, **kwargs: ChatReply("")
        self.assertEqual(await collect(provider.stream_chat(MESSAGES)), [StreamEnd(ChatReply(""))])

    async def test_fallback_keeps_the_providers_errors(self) -> None:
        """A failing non-streamed request raises the provider's own error; nothing else is tried."""
        provider = TextOnlyProvider()

        def fail(messages, **kwargs):
            """Fail the way a provider does."""
            raise ProviderUnavailable("down")

        provider._chat = fail
        with self.assertRaises(ProviderUnavailable):
            await collect(provider.stream_chat(MESSAGES))

    async def test_deltas_join_to_the_final_reply_and_empty_deltas_are_dropped(self) -> None:
        """Empty deltas are skipped; the stream ends with exactly one StreamEnd."""
        final = StreamEnd(ChatReply("ab"), "stop", Usage(3, 2))
        provider = ScriptedStreamingProvider([TextDelta("a"), TextDelta(""), TextDelta("b"), final])
        events = await collect(provider.stream_chat(MESSAGES))
        self.assertEqual(events, [TextDelta("a"), TextDelta("b"), final])
        self.assertEqual("".join(e.text for e in events[:-1]), events[-1].reply.content)

    async def test_nothing_is_yielded_after_the_final_event(self) -> None:
        """Events after StreamEnd are not passed on and the provider stream is closed."""
        provider = ScriptedStreamingProvider([StreamEnd(ChatReply("")), TextDelta("late")])
        self.assertEqual(await collect(provider.stream_chat(MESSAGES)), [StreamEnd(ChatReply(""))])
        self.assertTrue(provider.closed)

    async def test_a_final_reply_that_does_not_match_the_text_is_rejected(self) -> None:
        """The join invariant is enforced, not assumed."""
        provider = ScriptedStreamingProvider([TextDelta("a"), StreamEnd(ChatReply("abc"))])
        with self.assertRaises(InvalidResponse):
            await collect(provider.stream_chat(MESSAGES))

    async def test_a_stream_without_a_final_event_is_interrupted(self) -> None:
        """Running out of events before StreamEnd raises StreamInterrupted."""
        provider = ScriptedStreamingProvider([TextDelta("part")])
        with self.assertRaises(StreamInterrupted) as caught:
            await collect(provider.stream_chat(MESSAGES))
        self.assertEqual(caught.exception.kind, "interrupted")
        self.assertIsInstance(caught.exception, ProviderError)

    async def test_streaming_claimed_but_not_implemented_is_unsupported(self) -> None:
        """A provider reporting streaming without _stream_chat fails clearly."""
        provider = TextOnlyProvider()
        with mock.patch.object(TextOnlyProvider, "capabilities",
                               ProviderCapabilities(chat=True, streaming=True)):
            with self.assertRaises(UnsupportedCapability):
                await collect(provider.stream_chat(MESSAGES))
        self.assertEqual(provider.requests, [])

    async def test_cancellation_propagates_and_closes_the_provider_stream(self) -> None:
        """Cancelling the consumer, before or after text, raises CancelledError and closes."""
        for before in (True, False):
            with self.subTest(before_first_text=before):
                gate = asyncio.Event()
                events = [gate] if before else [TextDelta("part"), gate]
                provider = ScriptedStreamingProvider(events)
                seen: list = []

                async def consume() -> None:
                    """Collect events until cancelled."""
                    async for event in provider.stream_chat(MESSAGES):
                        seen.append(event)

                task = asyncio.create_task(consume())
                await asyncio.sleep(0.01)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                self.assertTrue(provider.closed)
                self.assertFalse(any(isinstance(event, StreamEnd) for event in seen))

    async def test_options_and_model_reach_the_provider(self) -> None:
        """The default model and options are filled in for the provider."""
        provider = ScriptedStreamingProvider([StreamEnd(ChatReply(""))])
        calls = []
        original = provider._stream_chat

        def spy(messages, **kwargs):
            """Record the arguments."""
            calls.append(kwargs)
            return original(messages, **kwargs)

        provider._stream_chat = spy
        await collect(provider.stream_chat(MESSAGES, timeout=5.0))
        self.assertEqual(calls, [{"model": "plain-model", "options": GenerationOptions(),
                                  "timeout": 5.0}])


class OllamaClientStreamTests(unittest.IsolatedAsyncioTestCase):
    """OllamaClient.chat_stream: the request, NDJSON parsing, HTTP errors and cleanup."""

    def setUp(self) -> None:
        """Block the network."""
        self.network = NetworkGuard(self)

    def tearDown(self) -> None:
        """No test may reach a network."""
        self.assertEqual(self.network.attempts, 0)

    async def test_request_body_matches_chat_once_with_stream_true(self) -> None:
        """The streaming request has the same fields as a non-streaming one, plus stream: true."""
        server = StreamServer([end()])
        client = server.client()
        await collect(client.chat_stream(MESSAGES, options={"temperature": 0.1}, model="x:2b",
                                         keep_alive=0))
        self.assertEqual(server.requests[0].url.path, "/api/chat")
        expected = client._chat_payload(MESSAGES, model="x:2b", stream=False,
                                        options={"temperature": 0.1}, keep_alive=0)
        self.assertEqual(server.payload(), {**expected, "stream": True})

    async def test_events_blank_lines_and_split_unicode(self) -> None:
        """Lines split across chunks, blank lines and multi-byte characters are handled."""
        data = line("你好 ✓") + b"\n\n" + end()
        server = StreamServer([data[:5], data[5:9], data[9:]])
        events = await collect(server.client().chat_stream(MESSAGES))
        self.assertEqual([e.get("message", {}).get("content") for e in events], ["你好 ✓", ""])
        self.assertTrue(server.streams[0].closed)

    async def test_malformed_events_are_rejected_without_their_content(self) -> None:
        """Invalid JSON and non-object lines raise ValueError that does not echo the data."""
        for body in (b"{secret-token\n", b'["secret-token"]\n'):
            with self.subTest(body=body):
                server = StreamServer([line("ok") + body])
                with self.assertRaises(ValueError) as caught:
                    await collect(server.client().chat_stream(MESSAGES))
                self.assertNotIn("secret-token", str(caught.exception))
                self.assertIsNone(caught.exception.__cause__)
                self.assertTrue(server.streams[0].closed)

    async def test_http_errors_read_the_body_and_raise(self) -> None:
        """404 and 500 raise HTTPStatusError after the error body is read; the stream is closed."""
        for status in (404, 500):
            with self.subTest(status=status):
                server = StreamServer([b'{"error": "model not found"}'], status=status)
                with self.assertRaises(httpx.HTTPStatusError) as caught:
                    await collect(server.client().chat_stream(MESSAGES))
                self.assertEqual(caught.exception.response.status_code, status)
                self.assertEqual(caught.exception.response.content, b'{"error": "model not found"}')
                self.assertTrue(server.streams[0].closed)

    async def test_timeout_limits_connecting_and_each_read(self) -> None:
        """The timeout is per read (not the whole answer); connecting waits at most 10 s."""
        server = StreamServer([end()], [end()])
        await collect(server.client().chat_stream(MESSAGES, timeout=42.0))
        await collect(server.client().chat_stream(MESSAGES, timeout=3.0))
        first, second = (request.extensions["timeout"] for request in server.requests)
        self.assertEqual((first["connect"], first["read"]), (10.0, 42.0))
        self.assertEqual((second["connect"], second["read"]), (3.0, 3.0))

    async def test_read_timeout_propagates(self) -> None:
        """A read timeout from the transport is raised to the caller."""
        server = StreamServer([line("a"), httpx.ReadTimeout("slow")])
        with self.assertRaises(httpx.ReadTimeout):
            await collect(server.client().chat_stream(MESSAGES))
        self.assertTrue(server.streams[0].closed)

    async def test_closing_early_closes_the_response(self) -> None:
        """Closing the iterator after the first event closes the HTTP response."""
        server = StreamServer([line("a"), asyncio.Event()])
        events = server.client().chat_stream(MESSAGES)
        self.assertEqual((await anext(events))["message"]["content"], "a")
        await events.aclose()
        self.assertTrue(server.streams[0].closed)

    async def test_non_streaming_methods_are_unchanged(self) -> None:
        """chat_once still sends stream: false through the synchronous client."""
        with mock.patch("httpx.post") as post:
            post.return_value = httpx.Response(200, json={"message": {"content": "x"}},
                                               request=httpx.Request("POST", "http://h"))
            OllamaClient(model="m").chat_once(MESSAGES)
        self.assertIs(post.call_args.kwargs["json"]["stream"], False)


class OllamaStreamAdapterTests(unittest.IsolatedAsyncioTestCase):
    """OllamaProvider._stream_chat: normalized events and error mapping."""

    def setUp(self) -> None:
        """Block the network."""
        self.network = NetworkGuard(self)

    def tearDown(self) -> None:
        """No test may reach a network."""
        self.assertEqual(self.network.attempts, 0)

    async def stream(self, *pieces, **kwargs) -> tuple[list, StreamServer]:
        """Stream one answer from a fake server and return the events."""
        server = StreamServer(list(pieces))
        provider = OllamaProvider(server.client())
        return await collect(provider.stream_chat(MESSAGES, **kwargs)), server

    async def test_text_final_reply_usage_and_finish_reason(self) -> None:
        """Content becomes deltas; the end carries the joined reply, reason and token counts."""
        events, server = await self.stream(line("Hel"), line(""), line("lo\n"),
                                           line("", True, done_reason="length",
                                                prompt_eval_count=7, eval_count=3))
        self.assertEqual(events[:-1], [TextDelta("Hel"), TextDelta("lo\n")])
        final = events[-1]
        self.assertEqual(final.reply.content, "Hello\n")
        self.assertEqual(final.reply.tool_calls, ())
        self.assertEqual((final.finish_reason, final.usage), ("length", Usage(7, 3)))
        self.assertEqual(server.payload()["model"], "m:1b")
        self.assertNotIn("tools", server.payload())
        self.assertTrue(server.streams[0].closed)

    async def test_text_in_the_final_event_is_kept(self) -> None:
        """Content arriving with done: true is part of the answer."""
        events, _ = await self.stream(line("a"), line("b", True))
        self.assertEqual(events, [TextDelta("a"), TextDelta("b"), StreamEnd(ChatReply(
            "ab", message={"role": "assistant", "content": "ab", "tool_calls": None}),
            None, Usage())])

    async def test_bad_usage_values_are_unknown(self) -> None:
        """Counts that are not non-negative integers are reported as unknown."""
        events, _ = await self.stream(end(prompt_eval_count=True, eval_count=-1))
        self.assertEqual(events[-1].usage, Usage(None, None))

    async def test_thinking_and_tool_calls_are_ignored(self) -> None:
        """Only message.content is used; streamed tool_calls are never turned into calls."""
        event = {"message": {"role": "assistant", "content": '{"name": "write_file"}',
                             "thinking": "secret plan",
                             "tool_calls": [{"function": {"name": "write_file", "arguments": {}}}]},
                 "done": False}
        events, _ = await self.stream(json.dumps(event).encode() + b"\n", end())
        self.assertEqual(events[0], TextDelta('{"name": "write_file"}'))
        self.assertEqual(events[-1].reply.tool_calls, ())
        self.assertNotIn("secret plan", events[-1].reply.content)

    async def test_options_and_timeout_are_sent(self) -> None:
        """Generation options become Ollama options; the timeout reaches the request."""
        _, server = await self.stream(end(), options=GenerationOptions(0.2, 50), timeout=9.0)
        self.assertEqual(server.payload()["options"], {"temperature": 0.2, "num_predict": 50})
        self.assertEqual(server.requests[0].extensions["timeout"]["read"], 9.0)

    async def test_error_event_is_a_cleaned_shortened_provider_error(self) -> None:
        """An {"error"} event raises ProviderError without terminal controls or unbounded text."""
        error = {"error": "\x1b[31mmodel crashed\x07 " + "x" * 1000}
        with self.assertRaises(ProviderError) as caught:
            await self.stream(line("partial"), json.dumps(error).encode() + b"\n")
        message = str(caught.exception)
        self.assertIn("model crashed", message)
        self.assertFalse(CONTROL & set(message))
        self.assertLess(len(message), 400)

    async def test_failures_map_to_provider_errors(self) -> None:
        """Each failure becomes the matching normalized error, chained to the original."""
        cases = [
            ([httpx.ConnectError("refused")], ProviderUnavailable),
            ([httpx.ReadTimeout("slow")], ProviderTimeout),
            ([line("partial"), httpx.ReadError("reset")], StreamInterrupted),
            ([line("partial"), httpx.ReadTimeout("slow")], StreamInterrupted),
            ([line("partial"), b"not json\n"], InvalidResponse),
            ([line("partial")], StreamInterrupted),
        ]
        for pieces, expected in cases:
            with self.subTest(expected=expected.__name__, pieces=len(pieces)):
                with self.assertRaises(expected) as caught:
                    await self.stream(*pieces)
                if expected is not StreamInterrupted or len(pieces) > 1:
                    self.assertIsNotNone(caught.exception.__cause__)

    async def test_connection_failure_before_any_response(self) -> None:
        """A refused connection is ProviderUnavailable."""
        server = StreamServer(httpx.ConnectError("refused"))
        with self.assertRaises(ProviderUnavailable):
            await collect(OllamaProvider(server.client()).stream_chat(MESSAGES))

    async def test_missing_model_is_model_not_found(self) -> None:
        """HTTP 404 maps to ModelNotFound."""
        server = StreamServer([b'{"error": "model not found"}'], status=404)
        with self.assertRaises(ModelNotFound):
            await collect(OllamaProvider(server.client()).stream_chat(MESSAGES))

    async def test_cancellation_and_early_close_close_the_response(self) -> None:
        """Cancelling while waiting, or closing after text, closes the HTTP response."""
        server = StreamServer([line("a"), asyncio.Event()], [asyncio.Event()])
        provider = OllamaProvider(server.client())
        events = provider.stream_chat(MESSAGES)
        self.assertEqual(await anext(events), TextDelta("a"))
        await events.aclose()
        self.assertTrue(server.streams[0].closed)
        task = asyncio.create_task(collect(provider.stream_chat(MESSAGES)))
        await asyncio.wait_for(self._wait(server, 1), 2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(server.streams[1].closed)

    @staticmethod
    async def _wait(server: StreamServer, index: int) -> None:
        """Wait until the server's stream number index is paused at a gate."""
        while len(server.streams) <= index:
            await asyncio.sleep(0.005)
        await server.streams[index].waiting.wait()


class StreamingFake(FakeOllama):
    """FakeOllama whose chat_stream goes through the real OllamaClient to a StreamServer."""

    def __init__(self, server: StreamServer) -> None:
        """Answer context queries locally and stream chat through the server."""
        super().__init__(MODEL)
        self.http = server.client(MODEL)

    def chat_stream(self, messages, **kwargs):
        """Stream through the real client and the fake server."""
        return self.http.chat_stream(messages, **kwargs)


class StreamingUITests(ContextUITestCase):
    """The TUI shows streamed answers as they arrive and stops them with Escape."""

    def setUp(self) -> None:
        """Create the project and block the network."""
        super().setUp()
        self.network = NetworkGuard(self)

    def tearDown(self) -> None:
        """No test may reach a network."""
        self.assertEqual(self.network.attempts, 0)

    def streaming_app(self, server: StreamServer):
        """Return an app whose provider streams from the fake server."""
        return self.app(StreamingFake(server))

    @staticmethod
    def live_text(app) -> str:
        """Return the live (unfinished) line's text."""
        return str(app.query_one("#live-answer").content)

    @staticmethod
    def turns(app) -> list[str]:
        """Return the saved conversation turns."""
        return [turn.content for turn in app.context.session.turns]

    async def paused(self, pilot, server: StreamServer, index: int = 0) -> None:
        """Wait until the stream is waiting at a gate."""
        await self.wait_for(pilot, lambda: len(server.streams) > index
                            and server.streams[index].waiting.is_set())

    async def test_text_appears_line_by_line_before_the_answer_finishes(self) -> None:
        """First text shows at once; finished lines go to the log, the rest to the live line."""
        first, second = asyncio.Event(), asyncio.Event()
        server = StreamServer([line("Hel"), first, line("lo 你好\nwor"), second,
                               line("ld\n✓"), end(prompt_eval_count=1, eval_count=2)])
        app = self.streaming_app(server)
        async with app.run_test() as pilot:
            await self.ready(pilot)
            await self.send(pilot, "greet")
            await self.paused(pilot, server)
            await self.wait_for(pilot, lambda: self.live_text(app) == "Hel")
            self.assertTrue(app.query_one("#live-answer").display)
            self.assertIn(f"{app.model_label}:", self.log_text(app))
            self.assertTrue(app.query_one("#prompt").disabled)
            self.assertIn("generating", str(app.query_one("#status").content))
            first.set()
            await self.wait_for(pilot, lambda: "Hello 你好" in self.log_text(app))
            await self.wait_for(pilot, lambda: self.live_text(app) == "wor")
            self.assertEqual(self.turns(app), [])
            self.assertEqual(app.last_answer, "")
            second.set()
            await self.wait_for(pilot, lambda: not app.query_one("#prompt").disabled)
            self.assertFalse(app.query_one("#live-answer").display)
            log = self.log_text(app)
            self.assertIn("world", log)
            self.assertIn("✓", log)
            self.assertEqual(self.turns(app), ["greet", "Hello 你好\nworld\n✓"])
            self.assertEqual(app.last_answer, "Hello 你好\nworld\n✓")
            self.assertIsNone(app._chat_worker)
        self.assertTrue(server.streams[0].closed)

    async def test_completed_answer_is_saved_once_and_copyable(self) -> None:
        """The saved answer equals the streamed text and Copy Last Answer uses it."""
        server = StreamServer([line("one "), line("two"), end()])
        app = self.streaming_app(server)
        async with app.run_test() as pilot:
            await self.ready(pilot)
            await self.send(pilot, "count")
            await self.wait_for(pilot, lambda: app.last_answer == "one two")
            copies = []
            app.copy_text = lambda content, message: copies.append(content)
            app.query_one("#copy-answer").press()
            await self.wait_for(pilot, lambda: copies)
        self.assertEqual(self.turns(app), ["count", "one two"])
        self.assertEqual(copies, ["one two"])

    async def test_escape_before_the_first_token(self) -> None:
        """Escape while the model has not answered stops at once and saves nothing."""
        server = StreamServer([asyncio.Event()])
        app = self.streaming_app(server)
        async with app.run_test() as pilot:
            await self.ready(pilot)
            await self.send(pilot, "slow question")
            await self.paused(pilot, server)
            started = time.monotonic()
            await pilot.press("escape")
            await self.wait_for(pilot, lambda: "Stopped before the model answered" in
                                self.log_text(app))
            await self.wait_for(pilot, lambda: not app.query_one("#prompt").disabled)
            self.assertLess(time.monotonic() - started, 2)
            self.assertTrue(server.streams[0].closed)
            self.assertIsNone(app._chat_worker)
            self.assertEqual(self.turns(app), [])
            self.assertEqual(app.last_answer, "")
            self.assertNotIn(f"{app.model_label}:", self.log_text(app))

    async def test_escape_after_partial_output_keeps_it_visible_and_unsaved(self) -> None:
        """Escape while waiting for the next chunk keeps the text shown and does not save it."""
        server = StreamServer([line("first line\nhalf"), asyncio.Event()])
        app = self.streaming_app(server)
        async with app.run_test() as pilot:
            await self.ready(pilot)
            await self.send(pilot, "long answer")
            await self.paused(pilot, server)
            await self.wait_for(pilot, lambda: self.live_text(app) == "half")
            await pilot.press("escape")
            await self.wait_for(pilot, lambda: "Stopped: the answer was cut short" in
                                self.log_text(app))
            await self.wait_for(pilot, lambda: not app.query_one("#prompt").disabled)
            log = self.log_text(app)
            self.assertIn("first line", log)
            self.assertIn("half", log)
            self.assertFalse(app.query_one("#live-answer").display)
            self.assertTrue(server.streams[0].closed)
            self.assertEqual(self.turns(app), [])
            self.assertEqual(app.last_answer, "")

    async def test_next_prompt_after_a_stop_works(self) -> None:
        """After stopping, the next answer streams and is saved normally."""
        server = StreamServer([line("cut"), asyncio.Event()], [line("fine"), end()])
        app = self.streaming_app(server)
        async with app.run_test() as pilot:
            await self.ready(pilot)
            await self.send(pilot, "first")
            await self.paused(pilot, server)
            await pilot.press("escape")
            await self.wait_for(pilot, lambda: not app.query_one("#prompt").disabled)
            await self.send(pilot, "second")
            await self.wait_for(pilot, lambda: app.last_answer == "fine")
        self.assertEqual(self.turns(app), ["second", "fine"])

    async def test_interrupted_stream_keeps_text_and_saves_nothing(self) -> None:
        """A stream that breaks after text shows an interruption note; nothing is saved."""
        for pieces in ([line("partial\nanswer")],
                       [line("partial\nanswer"), httpx.ReadError("reset")]):
            with self.subTest(error=len(pieces) > 1):
                server = StreamServer(pieces)
                app = self.streaming_app(server)
                async with app.run_test() as pilot:
                    await self.ready(pilot)
                    await self.send(pilot, "question")
                    await self.wait_for(pilot, lambda: "Interrupted:" in self.log_text(app))
                    await self.wait_for(pilot, lambda: not app.query_one("#prompt").disabled)
                    log = self.log_text(app)
                    self.assertIn("partial", log)
                    self.assertIn("answer", log)
                    self.assertIn("not saved", log)
                    self.assertEqual(self.turns(app), [])
                    self.assertEqual(app.last_answer, "")
                self.assertTrue(server.streams[0].closed)

    async def test_connection_error_before_text(self) -> None:
        """A refused connection shows the usual connection error and re-enables input."""
        server = StreamServer(httpx.ConnectError("refused"))
        app = self.streaming_app(server)
        async with app.run_test() as pilot:
            await self.ready(pilot)
            await self.send(pilot, "question")
            await self.wait_for(pilot, lambda: "Connection Error:" in self.log_text(app))
            await self.wait_for(pilot, lambda: not app.query_one("#prompt").disabled)
            self.assertIn("connection error", str(app.query_one("#status").content))
        self.assertEqual(self.turns(app), [])

    async def test_closing_the_app_during_a_stream_cancels_it(self) -> None:
        """Quitting while waiting for a token closes the response without waiting for a timeout."""
        for partial in (False, True):
            with self.subTest(partial=partial):
                server = StreamServer([line("text"), asyncio.Event()] if partial
                                      else [asyncio.Event()])
                app = self.streaming_app(server)
                started = time.monotonic()
                async with app.run_test() as pilot:
                    await self.ready(pilot)
                    await self.send(pilot, "question")
                    await self.paused(pilot, server)
                    worker = app._chat_worker
                self.assertLess(time.monotonic() - started, 10)
                self.assertTrue(server.streams[0].closed)
                self.assertTrue(worker.is_cancelled)
                self.assertTrue(worker.is_finished)
                self.assertEqual(self.turns(app), [])
                pending = [task for task in asyncio.all_tasks()
                           if task is not asyncio.current_task() and not task.done()]
                self.assertEqual(pending, [])

    async def test_streamed_control_sequences_are_removed(self) -> None:
        """ESC, CSI, OSC, DEL and C1 are removed, also when split across chunks."""
        server = StreamServer([line("red \x1b"), line("[31mtext\x1b]0;ti"), line("tle\x07 x\x7f"),
                               line("y\x9b1m z\tTab 你好"), line("\npartial \x1b"), line("[2J"),
                               asyncio.Event(), end()])
        app = self.streaming_app(server)
        async with app.run_test() as pilot:
            await self.ready(pilot)
            await self.send(pilot, "colours")
            await self.paused(pilot, server)
            await self.wait_for(pilot, lambda: self.live_text(app) == "partial [2J")
            self.assertFalse(CONTROL & set(self.log_text(app)))
            server.streams[0].pieces[6].set()
            await self.wait_for(pilot, lambda: app.last_answer != "")
            log = self.log_text(app)
        self.assertFalse(CONTROL & set(log))
        self.assertIn("red [31mtext]0;title xy1m z", log)
        self.assertIn("你好", log)
        self.assertIn("\x1b", app.last_answer)  # Memory keeps the model's text; display is cleaned.

    async def test_tool_turns_stay_non_streaming(self) -> None:
        """With verified tools, the tool loop uses chat() with tools, never the stream."""
        from test_tools import ScriptedClient

        client = ScriptedClient([reply(calls=[tool_call("list_files")]), reply("listed")], MODEL)
        client.chat_stream = mock.Mock(side_effect=AssertionError("streamed a tool turn"))
        app = self.app(client, FixedGate(CAP_VERIFIED))
        async with app.run_test() as pilot:
            await self.ready(pilot)
            await self.wait_for(pilot, lambda: app.capability is not None)
            await self.send(pilot, "list files")
            await self.wait_for(pilot, lambda: "listed" in self.log_text(app))
        client.chat_stream.assert_not_called()
        self.assertIsNotNone(client.requests[0]["tools"])

    async def test_text_only_model_streams_without_tools(self) -> None:
        """When the tool gate keeps tools off, plain chat streams and sends no tools."""
        server = StreamServer([line("plain"), end()])
        app = self.app(StreamingFake(server), FixedGate(CAP_TEXT_ONLY))
        app.provider.client.tags = lambda: {"models": [{"name": MODEL, "digest": "sha256:x"}]}
        async with app.run_test() as pilot:
            await self.ready(pilot)
            await self.wait_for(pilot, lambda: app.capability is not None)
            await self.send(pilot, "hello")
            await self.wait_for(pilot, lambda: app.last_answer == "plain")
        self.assertNotIn("tools", server.payload())


if __name__ == "__main__":
    unittest.main()
