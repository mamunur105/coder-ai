"""Extract structured tool calls from an Ollama reply; text is never parsed."""

from typing import Any

from coder_ai.tools.schema import ToolCall


def parse_tool_calls(message: dict[str, Any]) -> tuple[list[ToolCall], str | None]:
    """Return calls from message['tool_calls'] only, plus any format problem.

    The assistant's text content is deliberately ignored: JSON, code blocks or
    instructions written as text are never treated as tool calls.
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
        calls.append(ToolCall(function.get("name"), function.get("arguments"), index))
    return calls, None
