"""The Ollama adapter: CODER AI's first provider, a local model runtime.

Everything specific to Ollama's /api/chat lives here: the tool-definition and tool-call wire
formats, structured output through `format`, keep_alive, context lengths from /api/ps and
/api/show, model digests from /api/tags, and the mapping of HTTP errors. Local model
management (detection, downloads, setup) uses OllamaClient directly and is not part of the
provider interface.
"""

import dataclasses
import json
from collections.abc import AsyncIterator, Sequence
from typing import Any

import httpx

from coder_ai.core.ollama_client import DEFAULT_BASE_URL, DEFAULT_MODEL, OllamaClient
from coder_ai.providers.base import (
    ChatProvider,
    ChatReply,
    GenerationOptions,
    InvalidResponse,
    Message,
    ModelEntry,
    ModelNotFound,
    ProviderCapabilities,
    ProviderError,
    ProviderInfo,
    ProviderTimeout,
    ProviderUnavailable,
    StreamEnd,
    StreamEvent,
    StreamInterrupted,
    TextDelta,
    Usage,
)
from coder_ai.models.report import clean
from coder_ai.providers.models import (
    CHAT,
    NATIVE_TOOL_CALLING,
    THINKING,
    VISION,
    Availability,
    ModelDescriptor,
    ModelRef,
)
from coder_ai.tools.schema import ToolCall, ToolSpec

PROVIDER_ID = "ollama"
PROVIDER_NAME = "Ollama"
CAPABILITIES = ProviderCapabilities(chat=True, structured_output=True, native_tool_calling=True,
                                    streaming=True, model_listing=True, model_identity=True,
                                    context_window_info=True)


# Ollama's capability names mapped to neutral ones; others (embedding, insert) are not used.
REPORTED_CAPABILITIES = {"completion": CHAT, "tools": NATIVE_TOOL_CALLING, "vision": VISION,
                         "thinking": THINKING}


def normalize_model_id(model: str) -> str:
    """Return Ollama's canonical name: an untagged name means the ':latest' tag."""
    name = model.strip()
    return name if not name or ":" in name.rsplit("/", 1)[-1] else f"{name}:latest"


def _reports_remote(data: object) -> bool:
    """Return True if an Ollama record carries the fields Ollama sets for cloud models."""
    return isinstance(data, dict) and any(
        isinstance(data.get(key), str) and data[key].strip()
        for key in ("remote_host", "remote_model"))


def show_context_length(show: dict[str, Any] | None) -> int | None:
    """Return the trained maximum context from an /api/show reply, if reported.

    The one rule for Ollama's model maximum, used by max_context() and by descriptors, so
    the "Max context" shown and the context window always agree.
    """
    info = show.get("model_info") if isinstance(show, dict) else None
    if not isinstance(info, dict):
        return None
    for key, value in info.items():
        if str(key).endswith(".context_length") and isinstance(value, int) and value > 0:
            return value
    return None


def _reported(capabilities: list[str] | None) -> frozenset[str] | None:
    """Map Ollama's capability names to neutral ones; None if Ollama reported none."""
    if capabilities is None:
        return None
    return frozenset(REPORTED_CAPABILITIES[name] for name in capabilities
                     if name in REPORTED_CAPABILITIES)


def with_show(listed: ModelDescriptor, show: dict[str, Any] | None) -> ModelDescriptor:
    """Add an /api/show reply's details to a descriptor built from /api/tags.

    Locality only ever becomes remote; nothing the list reported is dropped. Without a
    usable reply the listed descriptor is returned unchanged.
    """
    from coder_ai.models.discovery import parse_model

    if not isinstance(show, dict):
        return listed
    info = parse_model({"name": listed.display_name}, show)
    reported = _reported(info.capabilities)
    return dataclasses.replace(
        listed, remote=bool(listed.remote) or _reports_remote(show),
        context_length=show_context_length(show),
        reported=listed.reported if reported is None else reported)


def descriptor_from_ollama(entry: dict[str, Any], show: dict[str, Any] | None = None) -> ModelDescriptor:
    """Build a neutral descriptor from an /api/tags entry and an optional /api/show reply.

    Parsing reuses models.discovery.parse_model. A model is remote only if Ollama marks it
    with its remote_host or remote_model fields; a name ending in "cloud" alone proves
    nothing. Ollama reports no output-token limit, so that stays unknown. With an /api/show
    reply, the maximum context follows show_context_length, as max_context() does.
    """
    from coder_ai.models.discovery import parse_model

    info = parse_model(entry)
    listed = ModelDescriptor(
        ref=ModelRef(PROVIDER_ID, normalize_model_id(info.name)), display_name=info.name,
        remote=_reports_remote(entry), build_id=info.digest,
        context_length=info.context_length, reported=_reported(info.capabilities))
    return with_show(listed, show)


def map_error(error: Exception) -> Exception:
    """Return the normalized ProviderError for an Ollama request failure.

    Exceptions that are not request failures are returned unchanged, so callers re-raise them.
    """
    if isinstance(error, ProviderError):
        return error
    if isinstance(error, httpx.HTTPStatusError) and error.response.status_code == 404:
        mapped: ProviderError = ModelNotFound(str(error))
    elif isinstance(error, httpx.ConnectError):
        mapped = ProviderUnavailable(str(error))
    elif isinstance(error, httpx.TimeoutException):
        mapped = ProviderTimeout(str(error))
    elif isinstance(error, (httpx.HTTPError, OSError)):
        mapped = ProviderError(str(error))
    elif isinstance(error, (ValueError, KeyError, TypeError)):
        mapped = InvalidResponse(str(error))
    else:
        return error
    mapped.__cause__ = error
    return mapped


def tool_definition(spec: ToolSpec) -> dict[str, Any]:
    """Return one tool in Ollama's /api/chat tools format."""
    return {"type": "function",
            "function": {"name": spec.name, "description": spec.description,
                         "parameters": spec.parameters_schema()}}


def coerce_tool_arguments(raw: object) -> object:
    """Return JSON-parsed arguments when Ollama sends function.arguments as a string.

    Only structured ``tool_calls`` entries are coerced; assistant text is never parsed here.
    """
    if isinstance(raw, str):
        text = raw.strip()
        if text:
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return raw
    return raw


def parse_tool_calls(message: dict[str, Any]) -> tuple[list[ToolCall], str | None]:
    """Return calls from message['tool_calls'] only, plus any format problem.

    The assistant's text content is deliberately ignored: JSON, code blocks or instructions
    written as text are never treated as tool calls.
    """
    raw = message.get("tool_calls")
    if raw is None or raw == []:
        return [], None
    if not isinstance(raw, list):
        return [], "The reply's tool_calls field was not a list; no tools were run."
    calls = []
    for index, item in enumerate(raw):
        function = item.get("function") if isinstance(item, dict) else None
        if not isinstance(function, dict):
            calls.append(ToolCall(None, None, index))  # type: ignore[arg-type]
            continue
        arguments = coerce_tool_arguments(function.get("arguments"))
        calls.append(ToolCall(function.get("name"), arguments, index))
    return calls, None


def reply_from_message(reply: object) -> ChatReply:
    """Normalize one /api/chat reply message; raises InvalidResponse if it is not an object."""
    if not isinstance(reply, dict):
        raise InvalidResponse("Malformed /api/chat response: the message is not an object")
    content = reply.get("content")
    text = content if isinstance(content, str) else ""
    calls, problem = parse_tool_calls(reply)
    message = {"role": "assistant", "content": text.strip(), "tool_calls": reply.get("tool_calls")}
    return ChatReply(text, tuple(calls), problem, message)


ERROR_TEXT_LIMIT = 300


def _count(value: object) -> int | None:
    """Return a token count Ollama reported, or None if it is missing or not a count."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def stream_error(event: dict[str, Any]) -> ProviderError:
    """Return the error for an {"error": ...} stream event, cleaned and shortened for display."""
    text = clean(str(event.get("error") or "unknown error")).strip()[:ERROR_TEXT_LIMIT]
    return ProviderError(f"Ollama reported an error: {text}")


def _options(options: GenerationOptions) -> dict[str, Any]:
    """Translate neutral generation options into Ollama's options object."""
    result: dict[str, Any] = {}
    if options.temperature is not None:
        result["temperature"] = options.temperature
    if options.max_output_tokens is not None:
        result["num_predict"] = options.max_output_tokens
    return result


class OllamaProvider(ChatProvider):
    """Talk to models through an Ollama server's HTTP API."""

    def __init__(self, client: Any = None, *, model: str = DEFAULT_MODEL,
                 base_url: str = DEFAULT_BASE_URL) -> None:
        """Wrap an Ollama API client; creating one never contacts the server."""
        self.client = client if client is not None else OllamaClient(model=model, base_url=base_url)

    @property
    def info(self) -> ProviderInfo:
        """Return Ollama's identity and whether its server is on this machine."""
        from coder_ai.config.settings import is_loopback_host

        endpoint = str(getattr(self.client, "base_url", ""))
        return ProviderInfo(PROVIDER_ID, PROVIDER_NAME, endpoint, is_loopback_host(endpoint))

    @property
    def capabilities(self) -> ProviderCapabilities:
        """Return what Ollama's API supports."""
        return CAPABILITIES

    @property
    def model(self) -> str:
        """Return the configured model name."""
        return self.client.model

    def _chat(self, messages: list[Message], *, model: str, tools: Sequence[ToolSpec] | None,
              output_schema: dict[str, Any] | None, options: GenerationOptions,
              unload_after: bool, timeout: float | None) -> ChatReply:
        """Send one /api/chat request and normalize the reply."""
        kwargs: dict[str, Any] = {"model": model}
        if tools:
            kwargs["tools"] = self.tool_definitions(tools)
        if ollama_options := _options(options):
            kwargs["options"] = ollama_options
        if output_schema is not None:
            kwargs["format"] = output_schema
        if unload_after:
            kwargs["keep_alive"] = 0
        if timeout is not None:
            kwargs["timeout"] = timeout
        try:
            reply = self.client.chat_once(messages, **kwargs)
        except Exception as error:
            raise map_error(error) from error
        return reply_from_message(reply)

    async def _stream_chat(self, messages: list[Message], *, model: str,
                           options: GenerationOptions,
                           timeout: float | None) -> AsyncIterator[StreamEvent]:
        """Stream one /api/chat request as normalized events.

        Only message.content is used: thinking text and tool_calls are ignored and text is never
        parsed into tool calls. A transport failure after text arrived is StreamInterrupted;
        cancellation is never caught, so the HTTP response is closed and the task stops.
        """
        kwargs: dict[str, Any] = {"model": model}
        if ollama_options := _options(options):
            kwargs["options"] = ollama_options
        if timeout is not None:
            kwargs["timeout"] = timeout
        parts: list[str] = []
        events = self.client.chat_stream(messages, **kwargs)
        try:
            async for event in events:
                if "error" in event:
                    raise stream_error(event)
                message = event.get("message")
                content = message.get("content") if isinstance(message, dict) else None
                if isinstance(content, str) and content:
                    parts.append(content)
                    yield TextDelta(content)
                if event.get("done") is True:
                    reason = event.get("done_reason")
                    usage = Usage(_count(event.get("prompt_eval_count")),
                                  _count(event.get("eval_count")))
                    reply = reply_from_message({"role": "assistant", "content": "".join(parts)})
                    yield StreamEnd(reply, reason if isinstance(reason, str) else None, usage)
                    return
        except ProviderError:
            raise
        except (httpx.TransportError, OSError) as error:
            if not parts:
                raise map_error(error) from error
            raise StreamInterrupted("The connection to Ollama was lost before the answer was "
                                    "complete.") from error
        except Exception as error:
            raise map_error(error) from error
        finally:
            await events.aclose()
        raise StreamInterrupted("Ollama ended the stream before the answer was complete.")

    def ask(self, prompt: str) -> str:
        """Send one prompt with no history and return the answer."""
        try:
            return self.client.chat(prompt)
        except Exception as error:
            raise map_error(error) from error

    def tool_definitions(self, tools: Sequence[ToolSpec]) -> list[dict[str, Any]]:
        """Return the tools in Ollama's /api/chat format."""
        return [tool_definition(spec) for spec in tools]

    def list_models(self) -> list[ModelEntry]:
        """Return the installed models from /api/tags."""
        try:
            entries = self.client.tags().get("models", [])
        except Exception as error:
            raise map_error(error) from error
        if not isinstance(entries, list):
            raise InvalidResponse("Malformed /api/tags response: models is not a list")
        return [ModelEntry(entry["name"], entry.get("digest") or None) for entry in entries
                if isinstance(entry, dict) and isinstance(entry.get("name"), str)]

    def normalize_model_id(self, model: str) -> str:
        """Return Ollama's canonical model name (an untagged name means ':latest')."""
        return normalize_model_id(model)

    def _tag_entries(self) -> list[dict[str, Any]]:
        """Return the /api/tags entries that have a name; raises a ProviderError on failure."""
        try:
            entries = self.client.tags().get("models", [])
        except Exception as error:
            raise map_error(error) from error
        if not isinstance(entries, list):
            raise InvalidResponse("Malformed /api/tags response: models is not a list")
        return [entry for entry in entries
                if isinstance(entry, dict) and isinstance(entry.get("name"), str)
                and entry["name"].strip()]

    def describe_models(self) -> list[ModelDescriptor]:
        """Return the installed models from /api/tags as neutral descriptors."""
        return [descriptor_from_ollama(entry) for entry in self._tag_entries()]

    def describe_model(self, model: str,
                       listed: ModelDescriptor | None = None) -> ModelDescriptor | None:
        """Return one installed model with /api/show details, or None if it is not installed.

        listed is this provider's own description of the model from describe_models() in
        the same session; with it, /api/tags is not asked again. If /api/show fails, the
        /api/tags description is returned without the details.
        """
        wanted = normalize_model_id(model)
        if (listed is None or listed.ref != ModelRef(PROVIDER_ID, wanted)
                or listed.availability is not Availability.AVAILABLE):
            entry = next((item for item in self._tag_entries()
                          if normalize_model_id(item["name"]) == wanted), None)
            if entry is None:
                return None
            listed = descriptor_from_ollama(entry)
        try:
            show = self.client.show(listed.display_name)
        except Exception as error:  # Details are optional; failures other than requests propagate.
            if not isinstance(map_error(error), ProviderError):
                raise
            show = None
        return with_show(listed, show)

    def model_build(self, model: str) -> str | None:
        """Return the installed model's digest from /api/tags, or None if unknown."""
        try:
            entries = self.client.tags().get("models", [])
        except Exception:  # Any failure means identity cannot be confirmed; tools stay off.
            return None
        wanted = {model} if ":" in model else {model, f"{model}:latest"}
        for entry in entries if isinstance(entries, list) else ():
            if isinstance(entry, dict) and entry.get("name") in wanted:
                digest = entry.get("digest")
                return digest if isinstance(digest, str) and digest else None
        return None

    def runtime_context(self, model: str) -> int | None:
        """Return the context length /api/ps reports for the loaded model, if it does."""
        try:
            data = self.client.ps()
        except Exception:  # Unknown is a valid answer; never fail a request over this.
            return None
        for item in data.get("models", []) if isinstance(data, dict) else []:
            if isinstance(item, dict) and model in (item.get("name"), item.get("model")):
                value = item.get("context_length")
                if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                    return value
        return None

    def max_context(self, model: str) -> int | None:
        """Return the model's trained maximum context from /api/show, if reported."""
        try:
            show = self.client.show(model)
        except Exception:  # Optional metadata only.
            return None
        return show_context_length(show)
