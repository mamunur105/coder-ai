"""Structured tool results and their Ollama conversation messages."""

import json
from dataclasses import dataclass
from typing import Any

from coder_ai.untrusted import neutralize

STATUS_SUCCESS = "success"
STATUS_ERROR = "error"
STATUS_INVALID = "invalid"
STATUS_REJECTED = "rejected"
STATUS_TIMEOUT = "timeout"
STATUS_LIMIT = "limit"
STATUS_CANCELLED = "cancelled"
FAILURE_STATUSES = (STATUS_ERROR, STATUS_INVALID, STATUS_TIMEOUT)


@dataclass(frozen=True)
class ToolResult:
    """The outcome of one tool call; content is JSON-serializable."""

    tool: str
    status: str
    content: Any = None
    error: str | None = None
    truncated: bool = False
    duration_seconds: float = 0.0

    @property
    def ok(self) -> bool:
        """Return True if the tool ran and succeeded."""
        return self.status == STATUS_SUCCESS

    @property
    def executed(self) -> bool:
        """Return True if the tool's handler actually ran."""
        return self.status in (STATUS_SUCCESS, STATUS_ERROR, STATUS_TIMEOUT)

    def payload(self) -> dict[str, Any]:
        """Return the data sent back to the model."""
        data: dict[str, Any] = {"status": self.status}
        if self.content is not None:
            data["result"] = self.content
        if self.error:
            data["error"] = self.error
        if self.truncated:
            data["truncated"] = True
        return data

    def to_message(self) -> dict[str, Any]:
        """Return the result as a 'tool' role message for the conversation.

        Tool output is untrusted data: chat-template control tokens in it are neutralized
        (Phase 4.2). The JSON stays valid because neutralizing adds no quote or backslash.
        """
        return {"role": "tool", "tool_name": self.tool,
                "content": neutralize(json.dumps(self.payload(), ensure_ascii=False))}
