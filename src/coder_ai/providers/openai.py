"""OpenAI API adapter (Phase 6.2)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Sequence
from typing import Any

import httpx

from coder_ai.providers.base import (
    ChatProvider,
    ChatReply,
    GenerationOptions,
    InvalidResponse,
    Message,
    ModelEntry,
    ModelNotFound,
    ProviderCapabilities,
    ProviderConfigurationError,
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
from coder_ai.providers.credentials import Secret
from coder_ai.providers.models import Availability, CHAT, ModelDescriptor, ModelRef, NATIVE_TOOL_CALLING
from coder_ai.tools.schema import ToolCall, ToolSpec

PROVIDER_ID = "openai"
PROVIDER_NAME = "OpenAI"
DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MODEL = "gpt-4o-mini"
CAPABILITIES = ProviderCapabilities(
    chat=True,
    structured_output=True,
    native_tool_calling=True,
    streaming=True,
    model_listing=True,
    model_identity=False,
    context_window_info=False,
)


def map_error(error: Exception) -> Exception:
    """Map httpx/OpenAI failures to ProviderError subclasses."""
    if isinstance(error, ProviderError):
        return error
    if isinstance(error, httpx.HTTPStatusError):
        status = error.response.status_code
        if status == 404:
            mapped: ProviderError = ModelNotFound("The model was not found.")
        elif status in (401, 403):
            mapped = ProviderConfigurationError("OpenAI rejected the API key.")
        else:
            mapped = ProviderError(f"OpenAI request failed ({status}).")
    elif isinstance(error, httpx.ConnectError):
        mapped = ProviderUnavailable(str(error))
    elif isinstance(error, httpx.TimeoutException):
        mapped = ProviderTimeout(str(error))
    elif isinstance(error, (httpx.HTTPError, OSError)):
        mapped = ProviderError(str(error))
    elif isinstance(error, (ValueError, KeyError, TypeError, json.JSONDecodeError)):
        mapped = InvalidResponse(str(error))
    else:
        return error
    mapped.__cause__ = error
    return mapped


def tool_definition(spec: ToolSpec) -> dict[str, Any]:
    """Return one tool in OpenAI chat completions format."""
    return {
        "type": "function",
        "function": {
            "name": spec.name,
            "description": spec.description,
            "parameters": spec.parameters_schema(),
        },
    }


def _parse_arguments(value: object) -> object:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    return value


def parse_tool_calls(message: dict[str, Any]) -> tuple[tuple[ToolCall, ...], str | None]:
    """Parse OpenAI tool_calls only; ignore text."""
    raw = message.get("tool_calls")
    if raw is None or raw == []:
        return (), None
    if not isinstance(raw, list):
        return (), "The reply's tool_calls field was not a list; no tools were run."
    calls: list[ToolCall] = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            calls.append(ToolCall(None, None, index))  # type: ignore[arg-type]
            continue
        function = item.get("function")
        if not isinstance(function, dict):
            calls.append(ToolCall(None, None, index))  # type: ignore[arg-type]
            continue
        calls.append(ToolCall(function.get("name"), _parse_arguments(function.get("arguments")),
                               index))
    return tuple(calls), None


def reply_from_choice(choice: dict[str, Any]) -> ChatReply:
    """Normalize one completion choice."""
    message = choice.get("message")
    if not isinstance(message, dict):
        raise InvalidResponse("OpenAI response choice has no message object.")
    content = message.get("content")
    text = content if isinstance(content, str) else ""
    calls, problem = parse_tool_calls(message)
    history = {
        "role": "assistant",
        "content": text,
        "tool_calls": message.get("tool_calls"),
    }
    return ChatReply(text, calls, problem, history)


def _usage(payload: dict[str, Any]) -> Usage | None:
    raw = payload.get("usage")
    if not isinstance(raw, dict):
        return None
    prompt = raw.get("prompt_tokens")
    completion = raw.get("completion_tokens")
    if not isinstance(prompt, int) or not isinstance(completion, int):
        return None
    return Usage(prompt, completion)


def _request_body(messages: list[Message], *, model: str, tools: Sequence[ToolSpec] | None,
                  output_schema: dict[str, Any] | None, options: GenerationOptions,
                  stream: bool) -> dict[str, Any]:
    body: dict[str, Any] = {"model": model, "messages": messages, "stream": stream}
    if tools:
        body["tools"] = [tool_definition(spec) for spec in tools]
        body["tool_choice"] = "auto"
    if output_schema is not None:
        body["response_format"] = {
            "type": "json_schema",
            "json_schema": {
                "name": "structured_output",
                "strict": True,
                "schema": output_schema,
            },
        }
    if options.temperature is not None:
        body["temperature"] = options.temperature
    if options.max_output_tokens is not None:
        body["max_completion_tokens"] = options.max_output_tokens
    return body


class OpenAIProvider(ChatProvider):
    """Talk to models through the official OpenAI HTTP API."""

    def __init__(
        self,
        api_key: Secret,
        *,
        model: str = DEFAULT_MODEL,
        base_url: str = DEFAULT_BASE_URL,
        client: httpx.Client | None = None,
        async_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._api_key = api_key
        self._model = model.strip() or DEFAULT_MODEL
        endpoint = base_url.rstrip("/")
        headers = {
            "Authorization": f"Bearer {api_key.reveal()}",
            "Content-Type": "application/json",
        }
        self._client = client or httpx.Client(base_url=endpoint, headers=headers, timeout=120.0)
        self._async = async_client or httpx.AsyncClient(base_url=endpoint, headers=headers,
                                                        timeout=120.0)
        self._owns_client = client is None
        self._owns_async = async_client is None
        self._endpoint = endpoint

    def close(self) -> None:
        """Close HTTP clients opened by this provider."""
        if self._owns_client:
            self._client.close()
        if self._owns_async:
            # Async close requires a loop; tests inject clients.
            pass

    @property
    def info(self) -> ProviderInfo:
        return ProviderInfo(PROVIDER_ID, PROVIDER_NAME, self._endpoint, local=False)

    @property
    def capabilities(self) -> ProviderCapabilities:
        return CAPABILITIES

    @property
    def model(self) -> str:
        return self._model

    def _request(self, method: str, path: str, payload: dict[str, Any] | None,
                 *, timeout: float | None) -> dict[str, Any]:
        try:
            response = self._client.request(method, path, json=payload, timeout=timeout)
            response.raise_for_status()
            data = response.json()
        except Exception as error:
            raise map_error(error) from error
        if not isinstance(data, dict):
            raise InvalidResponse("OpenAI response is not a JSON object.")
        return data

    def _chat(self, messages: list[Message], *, model: str, tools: Sequence[ToolSpec] | None,
              output_schema: dict[str, Any] | None, options: GenerationOptions,
              unload_after: bool, timeout: float | None) -> ChatReply:
        del unload_after
        payload = _request_body(messages, model=model, tools=tools, output_schema=output_schema,
                                options=options, stream=False)
        data = self._request("POST", "/chat/completions", payload, timeout=timeout)
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise InvalidResponse("OpenAI response has no choices.")
        choice = choices[0]
        if not isinstance(choice, dict):
            raise InvalidResponse("OpenAI choice is not an object.")
        return reply_from_choice(choice)

    async def _stream_chat(self, messages: list[Message], *, model: str,
                           options: GenerationOptions,
                           timeout: float | None) -> AsyncIterator[StreamEvent]:
        payload = _request_body(messages, model=model, tools=None, output_schema=None,
                                options=options, stream=True)
        parts: list[str] = []
        finish_reason: str | None = None
        usage: Usage | None = None
        try:
            async with self._async.stream("POST", "/chat/completions", json=payload,
                                          timeout=timeout) as response:
                response.raise_for_status()
                async for line in response.aiter_lines():
                    if not line or not line.startswith("data: "):
                        continue
                    chunk = line[6:].strip()
                    if chunk == "[DONE]":
                        break
                    try:
                        event = json.loads(chunk)
                    except json.JSONDecodeError as error:
                        raise InvalidResponse("OpenAI stream returned invalid JSON.") from error
                    if not isinstance(event, dict):
                        continue
                    for choice in event.get("choices") or []:
                        if not isinstance(choice, dict):
                            continue
                        delta = choice.get("delta")
                        if isinstance(delta, dict):
                            content = delta.get("content")
                            if isinstance(content, str) and content:
                                parts.append(content)
                                yield TextDelta(content)
                        reason = choice.get("finish_reason")
                        if isinstance(reason, str):
                            finish_reason = reason
                    parsed_usage = _usage(event)
                    if parsed_usage is not None:
                        usage = parsed_usage
        except ProviderError:
            raise
        except (httpx.TransportError, OSError) as error:
            if not parts:
                raise map_error(error) from error
            raise StreamInterrupted("The connection to OpenAI was lost before the answer was "
                                    "complete.") from error
        except Exception as error:
            raise map_error(error) from error
        reply = reply_from_choice({"message": {"role": "assistant", "content": "".join(parts)}})
        yield StreamEnd(reply, finish_reason, usage)

    def ask(self, prompt: str) -> str:
        reply = self._chat([{"role": "user", "content": prompt}], model=self._model, tools=None,
                           output_schema=None, options=GenerationOptions(), unload_after=False,
                           timeout=None)
        return reply.content

    def tool_definitions(self, tools: Sequence[ToolSpec]) -> list[dict[str, Any]]:
        return [tool_definition(spec) for spec in tools]

    def list_models(self) -> list[ModelEntry]:
        try:
            data = self._request("GET", "/models", None, timeout=30.0)
        except Exception as error:
            raise map_error(error) from error
        entries = data.get("data")
        if not isinstance(entries, list):
            raise InvalidResponse("OpenAI /models response is malformed.")
        models = sorted({
            item["id"]
            for item in entries
            if isinstance(item, dict) and item.get("object") == "model"
            and isinstance(item.get("id"), str) and not item["id"].startswith("ft:")
        })
        return [ModelEntry(name) for name in models]

    def describe_models(self) -> list[ModelDescriptor]:
        return [
            ModelDescriptor(
                ModelRef(PROVIDER_ID, entry.name),
                entry.name,
                remote=True,
                availability=Availability.AVAILABLE,
                reported=frozenset({CHAT, NATIVE_TOOL_CALLING}),
            )
            for entry in self.list_models()
        ]

    def normalize_model_id(self, model: str) -> str:
        return model.strip()