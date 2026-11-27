"""Test whether a model makes genuine structured tool calls; nothing is executed."""

import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from coder_ai.core.ollama_client import OllamaClient
from coder_ai.tools.permissions import PermissionLevel
from coder_ai.tools.schema import ArgumentError, ParamSpec, ToolSpec

PROTOCOL_VERSION = 2

VERIFIED = "verified"
TEXT_ONLY = "text_only"
NOT_OBSERVED = "not_observed"
FAILED = "failed"
STATUSES = (VERIFIED, TEXT_ONLY, NOT_OBSERVED, FAILED)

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
TEST_OPTIONS = {"temperature": 0, "num_predict": 96}
TEXT_CALL_MARKERS = ("<tool_call>", '"name"', "```", "function_call", "tool_calls")


@dataclass(frozen=True)
class ValidationResult:
    """The outcome of one model's structured tool-call test."""

    model: str
    status: str
    reason: str
    attempts: tuple[str, ...] = field(default_factory=tuple)
    duration_seconds: float = 0.0
    protocol: int = PROTOCOL_VERSION


def classify_reply(message: object) -> tuple[str, str]:
    """Classify one /api/chat reply; only message.tool_calls can count."""
    if not isinstance(message, dict):
        return ATTEMPT_INVALID, "The reply was not a message object."
    calls = message.get("tool_calls")
    if calls not in (None, []):
        if not isinstance(calls, list):
            return ATTEMPT_INVALID, "tool_calls was not a list."
        for call in calls:
            function = call.get("function") if isinstance(call, dict) else None
            if not isinstance(function, dict):
                return ATTEMPT_INVALID, "A tool call had no function object."
            if function.get("name") != TEST_TOOL.name:
                return ATTEMPT_INVALID, f"The model called an unknown tool {function.get('name')!r}."
            try:
                TEST_TOOL.validate_arguments(function.get("arguments"))
            except ArgumentError as error:
                return ATTEMPT_INVALID, f"The tool call had invalid arguments: {error}"
        return ATTEMPT_STRUCTURED, "A structured tool call passed schema validation."

    content = message.get("content")
    text = content if isinstance(content, str) else ""
    if TEST_TOOL.name in text or any(marker in text for marker in TEXT_CALL_MARKERS):
        return ATTEMPT_TEXT, "The model wrote the tool call as ordinary text."
    return ATTEMPT_NO_CALL, "The model answered without calling the tool."


def _request_error(error: Exception, model: str) -> str:
    """Describe a failed validation request."""
    if isinstance(error, httpx.HTTPStatusError) and error.response.status_code == 404:
        return f"Ollama does not have the model {model}."
    if isinstance(error, httpx.ConnectError):
        return "Cannot connect to Ollama."
    if isinstance(error, httpx.TimeoutException):
        return "The model did not answer in time."
    return f"The request failed: {error}"


def validate_tool_calling(client: OllamaClient, model: str,
                          keep_alive: str | int | None = None) -> ValidationResult:
    """Return the model's structured tool-call status.

    Every prompt must produce a genuine, schema-valid structured call for
    'verified'. A single call written as text gives 'text_only'.
    """
    return _validate(client, model, keep_alive)


def _validate(client: OllamaClient, model: str, keep_alive: str | int | None) -> ValidationResult:
    """Run each test prompt and stop as soon as the outcome is clear."""
    started = time.perf_counter()
    attempts: list[str] = []

    def finish(status: str, reason: str) -> ValidationResult:
        """Build the result with the attempts so far."""
        return ValidationResult(model, status, reason, tuple(attempts),
                                round(time.perf_counter() - started, 2))

    for messages in TEST_PROMPTS:
        try:
            reply = client.chat_once([dict(item) for item in messages], tools=[TEST_TOOL.to_ollama()],
                                     options=TEST_OPTIONS, model=model, keep_alive=keep_alive)
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
            attempts.append(ATTEMPT_ERROR)
            return finish(FAILED, _request_error(error, model))

        outcome, detail = classify_reply(reply)
        attempts.append(outcome)
        if outcome == ATTEMPT_INVALID:
            return finish(FAILED, detail)
        if outcome == ATTEMPT_TEXT:
            return finish(TEXT_ONLY, "The model wrote a tool call as plain text instead of using "
                                     "Ollama's structured tool-call interface.")

    passed = attempts.count(ATTEMPT_STRUCTURED)
    if passed == len(TEST_PROMPTS):
        return finish(VERIFIED, f"Made a valid structured tool call in all {passed} test prompts.")
    if passed:
        return finish(NOT_OBSERVED, f"Made a structured tool call in only {passed} of "
                                    f"{len(TEST_PROMPTS)} test prompts, which is not reliable.")
    return finish(NOT_OBSERVED, "The model did not call the test tool.")
