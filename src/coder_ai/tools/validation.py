"""Test whether a model makes genuine structured tool calls; nothing is executed."""

import time
from dataclasses import dataclass, field
from typing import Any

from coder_ai.providers.base import (
    ChatProvider,
    ChatReply,
    GenerationOptions,
    ModelNotFound,
    ProviderError,
    ProviderTimeout,
    ProviderUnavailable,
)
from coder_ai.providers.registry import as_provider
from coder_ai.tools.permissions import PermissionLevel
from coder_ai.tools.schema import ArgumentError, ParamSpec, ToolSpec

PROTOCOL_VERSION = 2

VERIFIED = "verified"
TEXT_ONLY = "text_only"
NOT_OBSERVED = "not_observed"
FAILED = "failed"
# Results of a real test; only these are saved.
STATUSES = (VERIFIED, TEXT_ONLY, NOT_OBSERVED, FAILED)
# The provider has no native tool-call interface, so no model was tested.
UNSUPPORTED = "unsupported"

# Outcomes of a single attempt.
ATTEMPT_STRUCTURED = "structured"
ATTEMPT_INVALID = "invalid_structured"
ATTEMPT_TEXT = "text_call"
ATTEMPT_NO_CALL = "no_call"
ATTEMPT_ERROR = "error"


def _never_run(arguments: dict[str, Any]) -> None:
    """The test tool's handler. Validation never calls it."""
    raise RuntimeError("The validation tool must never be executed.")


TEST_TOOL = ToolSpec(
    name="report_ready",
    description="Report that the assistant is ready.",
    permission=PermissionLevel.READ_ONLY,
    handler=_never_run,
    params=(ParamSpec("status", "string", "A short readiness status, such as ok.",
                      required=True, max_length=50),),
)

# Different harmless phrasings, so one lucky reply cannot pass the test.
TEST_PROMPTS: tuple[tuple[dict[str, str], ...], ...] = (
    ({"role": "user",
      "content": "Call the report_ready tool with status set to ok. Do not reply with text."},),
    ({"role": "system", "content": "You are a helpful assistant. Use the provided tools when they help."},
     {"role": "user", "content": "Please report that you are ready, with status ok."}),
    ({"role": "user", "content": "Are you ready? Report it using the available tool."},),
)
TEST_OPTIONS = GenerationOptions(temperature=0, max_output_tokens=96)
TEXT_CALL_MARKERS = ("<tool_call>", '"name"', "```", "function_call", "tool_calls")


def text_only_reason(reply: ChatReply, provider_name: str) -> str:
    """Explain a text_only result without weakening the structured-call requirement."""
    base = (f"The model wrote a tool call as plain text instead of using "
            f"{provider_name}'s structured tool-call interface.")
    text = reply.content.strip()
    if text.startswith("{") and '"name"' in text and "arguments" in text and not reply.tool_calls:
        return (f"{base} The server's /api/chat reply had JSON in message.content but no "
                "message.tool_calls field, so CODER AI cannot treat it as a structured call.")
    return base


@dataclass(frozen=True)
class ValidationResult:
    """The outcome of one model's structured tool-call test."""

    model: str
    status: str
    reason: str
    attempts: tuple[str, ...] = field(default_factory=tuple)
    duration_seconds: float = 0.0
    protocol: int = PROTOCOL_VERSION


def classify_reply(reply: ChatReply) -> tuple[str, str]:
    """Classify one normalized reply; only its structured tool calls can count."""
    if reply.tool_call_problem:
        return ATTEMPT_INVALID, reply.tool_call_problem
    if reply.tool_calls:
        for call in reply.tool_calls:
            if call.name is None:
                return ATTEMPT_INVALID, "A tool call had no function name."
            if call.name != TEST_TOOL.name:
                return ATTEMPT_INVALID, f"The model called an unknown tool {call.name!r}."
            try:
                TEST_TOOL.validate_arguments(call.arguments)
            except ArgumentError as error:
                return ATTEMPT_INVALID, f"The tool call had invalid arguments: {error}"
        return ATTEMPT_STRUCTURED, "A structured tool call passed schema validation."

    text = reply.content
    if TEST_TOOL.name in text or any(marker in text for marker in TEXT_CALL_MARKERS):
        return ATTEMPT_TEXT, "The model wrote the tool call as ordinary text."
    return ATTEMPT_NO_CALL, "The model answered without calling the tool."


def _request_error(error: ProviderError, model: str, provider: str) -> str:
    """Describe a failed validation request."""
    if isinstance(error, ModelNotFound):
        return f"{provider} does not have the model {model}."
    if isinstance(error, ProviderUnavailable):
        return f"Cannot connect to {provider}."
    if isinstance(error, ProviderTimeout):
        return "The model did not answer in time."
    return f"The request failed: {error}"


def validate_tool_calling(provider: ChatProvider, model: str,
                          unload_after: bool = False) -> ValidationResult:
    """Return the model's structured tool-call status.

    Every prompt must produce a genuine, schema-valid structured call for 'verified'. A single
    call written as text gives 'text_only'. A provider without native tool calling gives
    'unsupported' without sending anything. unload_after asks the provider to unload the model
    after each test request.
    """
    provider = as_provider(provider)
    if not provider.capabilities.native_tool_calling:
        return ValidationResult(model, UNSUPPORTED, f"{provider.info.name} does not support native "
                                                    "structured tool calling, so it was not tested.")
    return _validate(provider, model, unload_after)


def _validate(provider: ChatProvider, model: str, unload_after: bool) -> ValidationResult:
    """Run each test prompt and stop as soon as the outcome is clear."""
    started = time.perf_counter()
    attempts: list[str] = []

    def finish(status: str, reason: str) -> ValidationResult:
        """Build the result with the attempts so far."""
        return ValidationResult(model, status, reason, tuple(attempts),
                                round(time.perf_counter() - started, 2))

    for messages in TEST_PROMPTS:
        try:
            reply = provider.chat([dict(item) for item in messages], tools=[TEST_TOOL],
                                  options=TEST_OPTIONS, model=model, unload_after=unload_after)
        except ProviderError as error:
            attempts.append(ATTEMPT_ERROR)
            return finish(FAILED, _request_error(error, model, provider.info.name))

        outcome, detail = classify_reply(reply)
        attempts.append(outcome)
        if outcome == ATTEMPT_INVALID:
            return finish(FAILED, detail)
        if outcome == ATTEMPT_TEXT:
            return finish(TEXT_ONLY, text_only_reason(reply, provider.info.name))

    passed = attempts.count(ATTEMPT_STRUCTURED)
    if passed == len(TEST_PROMPTS):
        return finish(VERIFIED, f"Made a valid structured tool call in all {passed} test prompts.")
    if passed:
        return finish(NOT_OBSERVED, f"Made a structured tool call in only {passed} of "
                                    f"{len(TEST_PROMPTS)} test prompts, which is not reliable.")
    return finish(NOT_OBSERVED, "The model did not call the test tool.")
