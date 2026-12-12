"""AuditedProvider: records every model request of any provider in the audit journal.

create_provider() and as_provider() wrap each provider they make in one AuditedProvider, so
model requests are recorded in one place and no provider adapter imports the audit journal.
The wrapper changes nothing a caller sees: identity, capabilities, replies, stream events,
errors and cancellation all come from the wrapped provider unchanged. It records only the
provider, model, operation, counts, duration, token usage and a safe error summary, never
messages, prompts, answers or stream text.

Each request gives two events: model.invocation 'requested' when it starts, and exactly one
terminal outcome (succeeded, failed, timed_out, refused or cancelled) when it ends, linked by
causation_id. Recording failures never break a request (normal importance, ADR-021).

The model's build (provider.build) is recorded when the provider has already reported it in
this session: the wrapper remembers the build identifiers that pass through list_models(),
describe_models(), describe_model() and model_build(). Nothing is asked of the provider just
to learn it, and it is never guessed from the model's name or tag; if unknown, it is left out.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import aclosing, contextmanager
from typing import TYPE_CHECKING, Any

from coder_ai.audit import (
    AuditEvent,
    AuditJournal,
    ErrorSummary,
    Outcome,
    ProviderIdentity,
    Resource,
    ResourceKind,
    Tokens,
    actor,
    get_journal,
    identifier,
    is_provider_id,
    safe_text,
)
from coder_ai.audit.events import is_identifier
from coder_ai.providers.base import (
    ChatProvider,
    ChatReply,
    GenerationOptions,
    Message,
    ModelEntry,
    ProviderCapabilities,
    ProviderError,
    ProviderInfo,
    ProviderTimeout,
    StreamEnd,
    StreamEvent,
    UnsupportedCapability,
)

if TYPE_CHECKING:
    from coder_ai.providers.models import ModelDescriptor
    from coder_ai.tools.schema import ToolSpec

ACTOR = actor("provider")


def _provider_id(value: Any) -> str:
    """Return a provider id that is safe to store ('unknown' for anything odd)."""
    return value if is_provider_id(value) else "unknown"


def _outcome(error: BaseException) -> Outcome:
    """Return the audit outcome for an exception that ended a request."""
    if isinstance(error, (asyncio.CancelledError, KeyboardInterrupt, GeneratorExit)):
        return Outcome.CANCELLED
    if isinstance(error, ProviderTimeout):
        return Outcome.TIMED_OUT
    if isinstance(error, UnsupportedCapability):
        return Outcome.REFUSED
    return Outcome.FAILED


def _summary(error: BaseException) -> ErrorSummary | None:
    """Summarize a failure: provider errors keep their (redacted) message, others only a kind.

    Provider error messages are written for users and never hold credentials; any other
    exception's text could hold anything, so only its class name is kept.
    """
    if isinstance(error, (asyncio.CancelledError, KeyboardInterrupt, GeneratorExit)):
        return None
    if isinstance(error, ProviderError):
        return ErrorSummary.of(error)
    return ErrorSummary(type(error).__name__ if re.fullmatch(r"[A-Za-z]\w{0,63}",
                                                             type(error).__name__) else "error")


class Invocation:
    """One model request's audit record: a start event and exactly one outcome."""

    def __init__(self, journal: AuditJournal, provider_id: str, model: str, operation: str,
                 build: str | None = None, **metadata: Any) -> None:
        """Record that the request starts; build is the model's build identifier, if known."""
        self.journal = journal
        self.identity = ProviderIdentity(_provider_id(provider_id), identifier(model),
                                         build if is_identifier(build) else None)
        self.resource = Resource(ResourceKind.MODEL, identifier(model))
        self.metadata = {"operation": operation, **metadata}
        self.started = time.monotonic()
        self.finished = False
        start = AuditEvent("model.invocation", Outcome.REQUESTED, ACTOR, resource=self.resource,
                           provider=self.identity, metadata=self.metadata)
        self.start_id = start.event_id
        journal.record(start)

    def finish(self, outcome: Outcome, *, error: ErrorSummary | None = None,
               tokens: Tokens | None = None, **metadata: Any) -> None:
        """Record the request's outcome; only the first call counts."""
        if self.finished:
            return
        self.finished = True
        extra = {key: value for key, value in metadata.items() if value is not None}
        if isinstance(extra.get("finish_reason"), str):
            extra["finish_reason"] = safe_text(extra["finish_reason"], 40)
        self.journal.record(AuditEvent(
            "model.invocation", outcome, ACTOR, resource=self.resource, provider=self.identity,
            error=error, tokens=tokens, duration_ms=int((time.monotonic() - self.started) * 1000),
            metadata={**self.metadata, **extra}, causation_id=self.start_id))

    def fail(self, error: BaseException) -> None:
        """Record the outcome for an exception that ended the request."""
        self.finish(_outcome(error), error=_summary(error))


@contextmanager
def invocation(provider_id: str, model: str, operation: str,
               journal: AuditJournal | None = None, build: str | None = None,
               **metadata: Any) -> Iterator[Invocation]:
    """Record a model request made outside a ChatProvider (such as setup's test prompt).

    build is the model's build identifier if the caller already has it from the provider.
    Leaving normally records 'succeeded' unless the block called finish(); an exception
    records its outcome and is re-raised.
    """
    call = Invocation(journal or get_journal(), provider_id, model, operation, build,
                      **metadata)
    try:
        yield call
    except BaseException as error:
        call.fail(error)
        raise
    call.finish(Outcome.SUCCEEDED)


class AuditedProvider(ChatProvider):
    """A ChatProvider that records each model request and otherwise is the wrapped provider."""

    def __init__(self, inner: ChatProvider, journal: AuditJournal | None = None) -> None:
        """Wrap inner; journal defaults to this process's journal at request time."""
        if isinstance(inner, AuditedProvider):
            inner = inner.inner
        self._inner = inner
        self._journal = journal
        self._builds: dict[str, str] = {}

    @property
    def inner(self) -> ChatProvider:
        """Return the wrapped provider."""
        return self._inner

    def __getattr__(self, name: str) -> Any:
        """Give access to the wrapped provider's own attributes (such as an adapter's client)."""
        if name.startswith("__") or name in ("_inner", "_journal", "_builds"):
            raise AttributeError(name)
        return getattr(self._inner, name)

    def _key(self, model: str) -> str:
        """Return the provider's canonical id for model (as given if that fails)."""
        try:
            return self._inner.normalize_model_id(model)
        except Exception:  # Only used to look up a remembered build; never fails a request.
            return model

    def _remember(self, model: str, build: str | None) -> None:
        """Remember (or, if None, forget) the build the provider reported for model."""
        key = self._key(model)
        if isinstance(build, str) and is_identifier(build):
            self._builds[key] = build
        else:
            self._builds.pop(key, None)

    def build_of(self, model: str | None) -> str | None:
        """Return the build the provider last reported for model (or the configured one)."""
        return self._builds.get(self._key(model or self._inner.model))

    def __repr__(self) -> str:
        """Describe the wrapped provider."""
        return f"AuditedProvider({self._inner!r})"

    def _start(self, operation: str, model: str | None, **metadata: Any) -> Invocation:
        """Record the start of a request to model (or the configured model)."""
        return Invocation(self._journal or get_journal(), self._inner.info.id,
                          model or self._inner.model, operation, self.build_of(model),
                          **metadata)

    @property
    def info(self) -> ProviderInfo:
        """Return the wrapped provider's identity."""
        return self._inner.info

    @property
    def capabilities(self) -> ProviderCapabilities:
        """Return the wrapped provider's capabilities, unchanged."""
        return self._inner.capabilities

    @property
    def model(self) -> str:
        """Return the wrapped provider's configured model."""
        return self._inner.model

    def chat(self, messages: Sequence[Message], *, model: str | None = None,
             tools: Sequence[ToolSpec] | None = None, output_schema: dict[str, Any] | None = None,
             options: GenerationOptions | None = None, unload_after: bool = False,
             timeout: float | None = None) -> ChatReply:
        """Send the request through the wrapped provider and record it."""
        messages = list(messages)
        call = self._start("chat", model, tools=bool(tools),
                           structured=output_schema is not None, messages=len(messages))
        try:
            reply = self._inner.chat(messages, model=model, tools=tools,
                                     output_schema=output_schema, options=options,
                                     unload_after=unload_after, timeout=timeout)
        except BaseException as error:
            call.fail(error)
            raise
        call.finish(Outcome.SUCCEEDED, tool_calls=len(reply.tool_calls))
        return reply

    def _chat(self, messages: list[Message], *, model: str, tools: Sequence[ToolSpec] | None,
              output_schema: dict[str, Any] | None, options: GenerationOptions,
              unload_after: bool, timeout: float | None) -> ChatReply:
        """Not used: chat() goes to the wrapped provider, which checks capabilities itself."""
        return self.chat(messages, model=model, tools=tools, output_schema=output_schema,
                         options=options, unload_after=unload_after, timeout=timeout)

    async def stream_chat(self, messages: Sequence[Message], *, model: str | None = None,
                          options: GenerationOptions | None = None,
                          timeout: float | None = None) -> AsyncIterator[StreamEvent]:
        """Pass the wrapped provider's stream through unchanged and record its outcome.

        Events are yielded as they arrive, never buffered. Cancellation and closing the
        iterator propagate to the wrapped stream; a close after the final event counts as
        success, a close before it as cancelled.
        """
        messages = list(messages)
        call = self._start("stream", model, messages=len(messages))
        ended: StreamEnd | None = None
        try:
            async with aclosing(self._inner.stream_chat(messages, model=model, options=options,
                                                        timeout=timeout)) as events:
                async for event in events:
                    if isinstance(event, StreamEnd):
                        ended = event
                    yield event
        except GeneratorExit:
            self._end_stream(call, ended, closed=True)
            raise
        except BaseException as error:
            call.fail(error)
            raise
        self._end_stream(call, ended)

    @staticmethod
    def _end_stream(call: Invocation, ended: StreamEnd | None, closed: bool = False) -> None:
        """Record a stream's outcome from its final event, if it arrived."""
        if ended is None:
            call.finish(Outcome.CANCELLED if closed else Outcome.FAILED,
                        error=None if closed else ErrorSummary("interrupted"))
            return
        usage = ended.usage
        tokens = Tokens(usage.prompt_tokens, usage.output_tokens) if usage else None
        call.finish(Outcome.SUCCEEDED, tokens=tokens, finish_reason=ended.finish_reason,
                    tool_calls=len(ended.reply.tool_calls))

    def ask(self, prompt: str) -> str:
        """Ask the wrapped provider and record the request (not the prompt or answer)."""
        call = self._start("ask", None, messages=1)
        try:
            answer = self._inner.ask(prompt)
        except BaseException as error:
            call.fail(error)
            raise
        call.finish(Outcome.SUCCEEDED)
        return answer

    def tool_definitions(self, tools: Sequence[ToolSpec]) -> list[dict[str, Any]]:
        """Return the wrapped provider's tool definitions."""
        return self._inner.tool_definitions(tools)

    def list_models(self) -> list[ModelEntry]:
        """Return the wrapped provider's model list, remembering the builds it reports."""
        entries = self._inner.list_models()
        self._builds.clear()
        for entry in entries:
            self._remember(entry.name, entry.build_id)
        return entries

    def normalize_model_id(self, model: str) -> str:
        """Return the wrapped provider's canonical model id."""
        return self._inner.normalize_model_id(model)

    def describe_models(self) -> list[ModelDescriptor]:
        """Return the wrapped provider's model descriptions, remembering their builds."""
        described = self._inner.describe_models()
        self._builds.clear()
        for item in described:
            if item.ref.provider_id == self._inner.info.id:
                self._remember(item.ref.model_id, item.build_id)
        return described

    def describe_model(self, model: str,
                       listed: ModelDescriptor | None = None) -> ModelDescriptor | None:
        """Return the wrapped provider's description of one model, remembering its build."""
        described = self._inner.describe_model(model, listed)
        if described is None:
            self._remember(model, None)
        elif described.ref.provider_id == self._inner.info.id:
            self._remember(described.ref.model_id, described.build_id)
        return described

    def model_build(self, model: str) -> str | None:
        """Return the wrapped provider's build identifier for the model, remembering it."""
        build = self._inner.model_build(model)
        self._remember(model, build)
        return build

    def runtime_context(self, model: str) -> int | None:
        """Return the wrapped provider's current context length for the model."""
        return self._inner.runtime_context(model)

    def max_context(self, model: str) -> int | None:
        """Return the wrapped provider's maximum context length for the model."""
        return self._inner.max_context(model)


def audited(provider: ChatProvider) -> AuditedProvider:
    """Return provider wrapped once in an AuditedProvider (an audited one is returned as is)."""
    return provider if isinstance(provider, AuditedProvider) else AuditedProvider(provider)


def unwrap(provider: ChatProvider) -> ChatProvider:
    """Return the provider inside an AuditedProvider, or provider itself."""
    return provider.inner if isinstance(provider, AuditedProvider) else provider
