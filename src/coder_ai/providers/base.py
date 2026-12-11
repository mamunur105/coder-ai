"""The provider-neutral contract between CODER AI and an AI model provider.

Application code (UI, CLI, planning, context, tools) talks to a ChatProvider only. Everything
specific to one provider lives in its adapter: the wire format, tool-call format, structured
output, context-window discovery, model identity and the mapping of its errors.

Three things are kept apart:
- ProviderCapabilities: what the provider's API supports at all (reported by the adapter).
- Model capabilities: what one model actually does, verified by tests (tools/capability.py);
  a provider supporting native tool calls does not mean every model makes them.
- Application policy: what CODER AI allows, e.g. tools only for verified models and no automatic
  fallback to another provider. Policy is never decided by a provider.

Requests are synchronous (chat, ask), except streaming: stream_chat is an async generator of
normalized events (TextDelta, then one StreamEnd), so a task cancellation stops it at once and
closes its connection (ADR-019). Streaming never carries tools or structured output.
"""

from __future__ import annotations

import asyncio
import functools
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Sequence
from contextlib import aclosing
from dataclasses import dataclass, fields
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # Imported only for annotations, so tools and providers never import in a cycle.
    from coder_ai.providers.models import ModelDescriptor
    from coder_ai.tools.schema import ToolCall, ToolSpec

Message = dict[str, Any]


class ProviderError(Exception):
    """A provider request failed; the message never contains credentials."""

    kind = "request_failed"


class ProviderUnavailable(ProviderError):
    """The provider could not be reached."""

    kind = "unavailable"


class ProviderTimeout(ProviderError):
    """The provider did not answer in time."""

    kind = "timeout"


class ModelNotFound(ProviderError):
    """The provider does not have the requested model."""

    kind = "model_not_found"


class InvalidResponse(ProviderError):
    """The provider answered with data that does not have the expected shape."""

    kind = "invalid_response"


class UnsupportedCapability(ProviderError):
    """The caller asked for something this provider does not support."""

    kind = "unsupported"


class ProviderConfigurationError(ProviderError):
    """The provider cannot be used as configured; nothing was sent to it."""

    kind = "configuration"


class MissingCredential(ProviderConfigurationError):
    """The provider needs a credential and none is stored for it."""

    kind = "missing_credential"


class StreamInterrupted(ProviderError):
    """A stream ended before the provider finished the answer; the text so far is incomplete."""

    kind = "interrupted"


@dataclass(frozen=True)
class ProviderInfo:
    """Who the provider is and where it runs."""

    id: str
    name: str
    endpoint: str
    local: bool


@dataclass(frozen=True)
class ProviderCapabilities:
    """What a provider's API supports; individual models may support less."""

    chat: bool = True
    structured_output: bool = False
    native_tool_calling: bool = False
    streaming: bool = False
    model_listing: bool = False
    model_identity: bool = False
    context_window_info: bool = False

    def supports(self, name: str) -> bool:
        """Return True if the named capability is supported; unknown names are not."""
        return name in {item.name for item in fields(self)} and bool(getattr(self, name))

    def to_dict(self) -> dict[str, bool]:
        """Return the capabilities as a JSON-compatible dictionary."""
        return {item.name: getattr(self, item.name) for item in fields(self)}


@dataclass(frozen=True)
class GenerationOptions:
    """Provider-neutral generation settings; None means the provider's default."""

    temperature: float | None = None
    max_output_tokens: int | None = None


@dataclass(frozen=True)
class ModelEntry:
    """One model the provider offers, with an identifier for its exact build if known.

    Kept for list_models() callers; describe_models() returns the richer, neutral
    ModelDescriptor (providers/models.py), which has the same name attribute.
    """

    name: str
    build_id: str | None = None


@dataclass(frozen=True)
class ChatReply:
    """One normalized assistant reply.

    tool_calls come only from the provider's structured tool-call field, never from text.
    message is the assistant turn to append to the conversation, in a form this provider
    accepts back.
    """

    content: str
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call_problem: str | None = None
    message: Message | None = None


@dataclass(frozen=True)
class TextDelta:
    """The next non-empty piece of the assistant's answer text, in order."""

    text: str


@dataclass(frozen=True)
class Usage:
    """Token counts the provider reported for one request; None where it did not report one."""

    prompt_tokens: int | None = None
    output_tokens: int | None = None


@dataclass(frozen=True)
class StreamEnd:
    """A stream finished normally; reply.content equals all TextDelta texts joined."""

    reply: ChatReply
    finish_reason: str | None = None
    usage: Usage | None = None


StreamEvent = TextDelta | StreamEnd


class ChatProvider(ABC):
    """A model provider as the application sees it."""

    @property
    @abstractmethod
    def info(self) -> ProviderInfo:
        """Return the provider's identity; never contacts the provider."""

    @property
    @abstractmethod
    def capabilities(self) -> ProviderCapabilities:
        """Return what the provider's API supports; never contacts the provider."""

    @property
    @abstractmethod
    def model(self) -> str:
        """Return the configured model name, or '' if none is configured."""

    def chat(self, messages: Sequence[Message], *, model: str | None = None,
             tools: Sequence[ToolSpec] | None = None, output_schema: dict[str, Any] | None = None,
             options: GenerationOptions | None = None, unload_after: bool = False,
             timeout: float | None = None) -> ChatReply:
        """Send one non-streaming chat request and return the normalized reply.

        Raises UnsupportedCapability for tools or a schema the provider cannot handle, and a
        ProviderError subclass when the request fails.
        """
        if tools and not self.capabilities.native_tool_calling:
            raise UnsupportedCapability(f"{self.info.name} does not support native tool calling.")
        if output_schema is not None and not self.capabilities.structured_output:
            raise UnsupportedCapability(f"{self.info.name} does not support structured output.")
        return self._chat(list(messages), model=model or self.model, tools=tools,
                          output_schema=output_schema, options=options or GenerationOptions(),
                          unload_after=unload_after, timeout=timeout)

    @abstractmethod
    def _chat(self, messages: list[Message], *, model: str, tools: Sequence[ToolSpec] | None,
              output_schema: dict[str, Any] | None, options: GenerationOptions,
              unload_after: bool, timeout: float | None) -> ChatReply:
        """Perform a chat request whose capabilities were already checked."""

    async def stream_chat(self, messages: Sequence[Message], *, model: str | None = None,
                          options: GenerationOptions | None = None,
                          timeout: float | None = None) -> AsyncIterator[StreamEvent]:
        """Yield the answer as TextDelta events, then exactly one StreamEnd.

        A provider without streaming answers through its own chat() and yields the whole text
        as one delta; no other provider is ever used. Errors are ProviderError exceptions;
        StreamInterrupted means the stream stopped early. Cancelling the consuming task, or
        closing the iterator, stops the stream and releases its connection.
        """
        messages, model = list(messages), model or self.model
        options = options or GenerationOptions()
        if not self.capabilities.streaming:
            request = functools.partial(self.chat, messages, model=model, options=options,
                                        timeout=timeout)
            reply = await asyncio.to_thread(request)
            if reply.content:
                yield TextDelta(reply.content)
            yield StreamEnd(reply)
            return
        parts: list[str] = []
        async with aclosing(self._stream_chat(messages, model=model, options=options,
                                              timeout=timeout)) as events:
            async for event in events:
                if isinstance(event, TextDelta):
                    if event.text:
                        parts.append(event.text)
                        yield event
                    continue
                if not isinstance(event, StreamEnd):
                    raise InvalidResponse(f"{self.info.name} sent an unknown stream event.")
                if event.reply.content != "".join(parts):
                    raise InvalidResponse(f"{self.info.name}'s final reply does not match the "
                                          "streamed text.")
                yield event
                return
        raise StreamInterrupted(f"The {self.info.name} stream ended before the answer was complete.")

    def _stream_chat(self, messages: list[Message], *, model: str, options: GenerationOptions,
                     timeout: float | None) -> AsyncIterator[StreamEvent]:
        """Stream a request (an async generator); required when capabilities.streaming is True."""
        raise UnsupportedCapability(f"{self.info.name} does not support streaming.")

    @abstractmethod
    def ask(self, prompt: str) -> str:
        """Send one prompt with no history and return the answer text."""

    def tool_definitions(self, tools: Sequence[ToolSpec]) -> list[dict[str, Any]]:
        """Return the tools as this provider sends them (used to estimate their size)."""
        raise UnsupportedCapability(f"{self.info.name} does not support native tool calling.")

    def list_models(self) -> list[ModelEntry]:
        """Return the models the provider offers; raises ProviderError on failure."""
        raise UnsupportedCapability(f"{self.info.name} cannot list its models.")

    def normalize_model_id(self, model: str) -> str:
        """Return the provider's canonical id for a model name; the default trims spaces."""
        return model.strip()

    def describe_models(self) -> list[ModelDescriptor]:
        """Return neutral descriptions of the offered models; raises ProviderError on failure.

        The default is built from list_models() and reports nothing else: locality and
        capabilities stay unknown.
        """
        from coder_ai.providers.models import ModelDescriptor, ModelRef

        return [ModelDescriptor(ModelRef(self.info.id, self.normalize_model_id(entry.name)),
                                entry.name, build_id=entry.build_id)
                for entry in self.list_models()]

    def describe_model(self, model: str,
                       listed: ModelDescriptor | None = None) -> ModelDescriptor | None:
        """Return one model's description with any extra metadata, or None if not offered.

        listed, if given, is this provider's own describe_models() entry for the model in the
        same session, so an adapter need not list its models again. Raises ProviderError if
        the provider cannot be asked. The default has no extra metadata: it returns listed,
        or searches describe_models().
        """
        wanted = self.normalize_model_id(model)
        if listed is not None and listed.ref.model_id == wanted:
            return listed
        return next((item for item in self.describe_models() if item.ref.model_id == wanted),
                    None)

    def model_build(self, model: str) -> str | None:
        """Return an identifier for the model's exact build, or None if unknown. Never raises."""
        return None

    def runtime_context(self, model: str) -> int | None:
        """Return the context length the provider currently uses for the model, if reported."""
        return None

    def max_context(self, model: str) -> int | None:
        """Return the model's maximum context length, if the provider reports it."""
        return None
