"""Central, controlled tool execution with approvals and per-turn limits."""

import concurrent.futures
import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from coder_ai.tools.permissions import ApprovalRequest, Approver, deny_all
from coder_ai.tools.registry import ToolRegistry
from coder_ai.tools.results import (
    FAILURE_STATUSES,
    STATUS_CANCELLED,
    STATUS_ERROR,
    STATUS_INVALID,
    STATUS_LIMIT,
    STATUS_REJECTED,
    STATUS_SUCCESS,
    STATUS_TIMEOUT,
    ToolResult,
)
from coder_ai.tools.schema import ArgumentError, ToolCall, ToolError, ToolSpec


@dataclass(frozen=True)
class TurnLimits:
    """Safeguards for one assistant turn; internal, not model-controlled."""

    max_tool_calls: int = 10
    max_consecutive_failures: int = 3
    max_identical_calls: int = 1


@dataclass
class TurnState:
    """Counters for the current assistant turn."""

    limits: TurnLimits = field(default_factory=TurnLimits)
    calls: int = 0
    consecutive_failures: int = 0
    seen: dict[str, int] = field(default_factory=dict)
    stop_reason: str | None = None
    cancel: threading.Event = field(default_factory=threading.Event)

    @property
    def stopped(self) -> bool:
        """Return True once a limit or cancellation has ended the turn."""
        return self.stop_reason is not None or self.cancel.is_set()


def _call_key(call: ToolCall) -> str:
    """Return a canonical key for detecting repeated identical calls."""
    try:
        arguments = json.dumps(call.arguments, sort_keys=True, default=str)
    except (TypeError, ValueError):
        arguments = repr(call.arguments)
    return f"{call.name}:{arguments}"


def _limit_output(spec: ToolSpec, content: Any) -> tuple[Any, bool]:
    """Truncate oversized results so the model never receives unbounded output."""
    text = json.dumps(content, ensure_ascii=False, default=str)
    if len(text) <= spec.max_output_chars:
        return content, False
    return {"partial_output": text[: spec.max_output_chars]}, True


def _default_request(spec: ToolSpec, arguments: dict[str, Any]) -> ApprovalRequest:
    """Build the approval prompt for a protected tool."""
    action, target, impact = (spec.describe(arguments) if spec.describe else
                              (spec.description, ", ".join(map(str, arguments.values())) or "-",
                               "Changes may be made on this computer."))
    return ApprovalRequest(spec.name, spec.permission, action, target, dict(arguments),
                           impact, spec.destructive)


class ToolExecutor:
    """Run tool calls only through validation, permission checks and limits."""

    def __init__(self, registry: ToolRegistry, approver: Approver = deny_all) -> None:
        """Store the registry and the approval callback."""
        self.registry = registry
        self.approver = approver
        self._pool = concurrent.futures.ThreadPoolExecutor(max_workers=2,
                                                           thread_name_prefix="coder-tool")

    def execute(self, call: ToolCall, state: TurnState,
                on_start: Callable[[str], None] | None = None) -> ToolResult:
        """Validate, authorize and run one call, updating the turn counters."""
        already_stopped = state.stopped
        result = self._execute(call, state, on_start)
        if already_stopped or result.status == STATUS_CANCELLED:
            return result
        # Every attempt counts, including rejected and repeated calls, so a model
        # cannot loop forever by asking again.
        state.calls += 1
        if result.status in FAILURE_STATUSES or result.status == STATUS_LIMIT:
            state.consecutive_failures += 1
            if state.consecutive_failures >= state.limits.max_consecutive_failures:
                state.stop_reason = (f"Stopped after {state.consecutive_failures} failed tool "
                                     "calls in a row.")
        elif result.ok:
            state.consecutive_failures = 0
        if state.calls >= state.limits.max_tool_calls and state.stop_reason is None:
            state.stop_reason = f"Reached the limit of {state.limits.max_tool_calls} tool calls."
        return result

    def _execute(self, call: ToolCall, state: TurnState,
                 on_start: Callable[[str], None] | None) -> ToolResult:
        """Return the result for one call without touching the counters."""
        name = call.name if isinstance(call.name, str) else "?"
        if state.cancel.is_set():
            return ToolResult(name, STATUS_CANCELLED, error="Cancelled by the user.")
        if state.stop_reason:
            return ToolResult(name, STATUS_LIMIT, error=state.stop_reason)

        spec = self.registry.get(call.name)
        if spec is None:
            return ToolResult(name, STATUS_INVALID, error=f"Unknown tool '{name}'.")
        try:
            arguments = spec.validate_arguments(call.arguments)
        except ArgumentError as error:
            return ToolResult(spec.name, STATUS_INVALID, error=str(error))

        key = _call_key(ToolCall(spec.name, arguments))
        state.seen[key] = state.seen.get(key, 0) + 1
        if state.seen[key] > state.limits.max_identical_calls:
            return ToolResult(spec.name, STATUS_LIMIT,
                              error="This exact call was already made; use its earlier result.")

        if spec.permission.needs_approval:
            if not self.approver(_default_request(spec, arguments)):
                return ToolResult(spec.name, STATUS_REJECTED, error="The user did not approve this action.")
            if state.cancel.is_set():
                return ToolResult(spec.name, STATUS_CANCELLED, error="Cancelled by the user.")
        if on_start is not None:
            on_start(spec.name)
        return self._run(spec, arguments)

    def _run(self, spec: ToolSpec, arguments: dict[str, Any]) -> ToolResult:
        """Run the handler with a timeout and output limit."""
        started = time.perf_counter()
        future = self._pool.submit(spec.handler, arguments)
        try:
            content = future.result(timeout=spec.timeout_seconds)
        except concurrent.futures.TimeoutError:
            future.cancel()
            return ToolResult(spec.name, STATUS_TIMEOUT,
                              error=f"Timed out after {spec.timeout_seconds:g}s.",
                              duration_seconds=round(time.perf_counter() - started, 3))
        except ToolError as error:
            return ToolResult(spec.name, STATUS_ERROR, error=str(error),
                              duration_seconds=round(time.perf_counter() - started, 3))
        except Exception as error:  # A tool bug must not crash the session or leak a trace.
            return ToolResult(spec.name, STATUS_ERROR,
                              error=f"Internal tool error ({type(error).__name__}).",
                              duration_seconds=round(time.perf_counter() - started, 3))
        content, truncated = _limit_output(spec, content)
        return ToolResult(spec.name, STATUS_SUCCESS, content, truncated=truncated,
                          duration_seconds=round(time.perf_counter() - started, 3))

    def close(self) -> None:
        """Release the worker threads."""
        self._pool.shutdown(wait=False, cancel_futures=True)
