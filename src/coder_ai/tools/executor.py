"""Central, controlled tool execution with approvals and per-turn limits."""

import concurrent.futures
import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from coder_ai import audit
from coder_ai.audit import (
    Approval,
    AuditEvent,
    AuditUnavailable,
    Decision,
    Outcome,
    Resource,
    ResourceKind,
)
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


# How each tool result status is recorded in the audit journal.
_OUTCOMES = {
    STATUS_SUCCESS: Outcome.SUCCEEDED,
    STATUS_ERROR: Outcome.FAILED,
    STATUS_INVALID: Outcome.REFUSED,
    STATUS_LIMIT: Outcome.REFUSED,
    STATUS_REJECTED: Outcome.DENIED,
    STATUS_TIMEOUT: Outcome.TIMED_OUT,
    STATUS_CANCELLED: Outcome.CANCELLED,
}
_EXECUTOR = audit.actor("tool_executor")


def _tool_resource(name: Any) -> Resource:
    """Return the audit resource for a tool name (never its arguments)."""
    return Resource(ResourceKind.TOOL, audit.identifier(name))


class ToolExecutor:
    """Run tool calls only through validation, permission checks and limits.

    Every call is recorded in the audit journal: the request, any approval request and
    decision, and the result's status. Tool arguments and output are never recorded. An
    approval is recorded durably before the tool runs; if it cannot be, the tool does not run.
    """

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
        journal = audit.get_journal()
        requested = AuditEvent("tool.call", Outcome.REQUESTED, audit.MODEL,
                               resource=_tool_resource(call.name))
        journal.record(requested)
        result = self._execute(call, state, on_start)
        spec = self.registry.get(call.name) if isinstance(call.name, str) else None
        journal.record(AuditEvent(
            "tool.call", _OUTCOMES.get(result.status, Outcome.FAILED), _EXECUTOR,
            resource=_tool_resource(call.name), causation_id=requested.event_id,
            duration_ms=(int(result.duration_seconds * 1000)
                         if isinstance(result.duration_seconds, (int, float)) else None),
            metadata={"status": result.status, "truncated": bool(result.truncated),
                      "permission": spec.permission.value if spec else None}))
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
            try:
                approved = self._approved(spec, arguments)
            except AuditUnavailable as error:  # Approved, but the approval was not recorded.
                return ToolResult(spec.name, STATUS_REJECTED, error=f"Not run: {error}")
            if not approved:
                return ToolResult(spec.name, STATUS_REJECTED, error="The user did not approve this action.")
            if state.cancel.is_set():
                return ToolResult(spec.name, STATUS_CANCELLED, error="Cancelled by the user.")
        if on_start is not None:
            on_start(spec.name)
        return self._run(spec, arguments)

    def _approved(self, spec: ToolSpec, arguments: dict[str, Any]) -> bool:
        """Ask the approver and record the request and decision; True only if both hold.

        An approval counts only once it is durably recorded (a critical event); if it cannot
        be (journal unavailable, or protected actions blocked), AuditUnavailable is raised so
        the caller can say why the tool did not run. A denial stands even if it cannot be
        recorded; that failure is reported by the journal.
        """
        journal = audit.get_journal()
        resource = _tool_resource(spec.name)
        permission = spec.permission.value
        request = AuditEvent("approval.requested", Outcome.REQUESTED, _EXECUTOR,
                             resource=resource,
                             metadata={"permission": permission, "destructive": spec.destructive})
        journal.record(request)
        approved = bool(self.approver(_default_request(spec, arguments)))
        decision = AuditEvent(
            "approval.decided", Outcome.ALLOWED if approved else Outcome.DENIED, audit.USER,
            resource=resource, causation_id=request.event_id,
            approval=Approval(Decision.APPROVED if approved else Decision.DENIED),
            metadata={"permission": permission})
        if not approved:
            journal.record(decision)
            return False
        journal.require(decision)
        return True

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
