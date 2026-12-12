"""Central, controlled tool execution with policy decisions, approvals and per-turn limits."""

import concurrent.futures
import json
import threading
import time
from contextlib import nullcontext
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from coder_ai import audit, policy
from coder_ai.audit import Decision as ApprovalDecision
from coder_ai.audit import (
    Approval,
    AuditEvent,
    AuditUnavailable,
    Outcome,
    Resource,
    ResourceKind,
)
from coder_ai.policy import ApprovalGrant, Decision, GrantError, PolicyRequest
from coder_ai.tools.commit import COMMIT_LOCK_WAIT, WriteAborted, commit_gate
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
from coder_ai.tools.schema import ArgumentError, ToolCall, ToolError, ToolSpec, ToolTimeout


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
# How a protected run's result is recorded as the outcome of its critical intent.
_RUN_OUTCOMES = {
    STATUS_SUCCESS: Outcome.SUCCEEDED,
    STATUS_ERROR: Outcome.FAILED,
    STATUS_TIMEOUT: Outcome.TIMED_OUT,
    STATUS_CANCELLED: Outcome.CANCELLED,
}
_EXECUTOR = audit.actor("tool_executor")
_POLICY = audit.actor("policy_engine")


def _tool_resource(name: Any) -> Resource:
    """Return the audit resource for a tool name (never its arguments)."""
    return Resource(ResourceKind.TOOL, audit.identifier(name))


class ToolExecutor:
    """Run tool calls only through validation, the policy engine, approvals and limits.

    Every call is recorded in the audit journal: the request, the policy decision, any
    approval request and decision, and the result's status. Tool arguments and output are
    never recorded. The policy engine (ADR-022) allows read-only tools, asks a person for
    write and command tools, and denies everything else, including every protected tool when
    nobody can approve. An Ask decision, the approval and the protected run's intent are each
    recorded durably before the tool runs; if any of them cannot be, the tool does not run.
    """

    def __init__(self, registry: ToolRegistry, approver: Approver | None = deny_all) -> None:
        """Store the registry and the approval callback (deny_all or None: nobody can approve)."""
        self.registry = registry
        self.approver_available = approver is not None and approver is not deny_all
        self.approver: Approver = approver if approver is not None else deny_all
        self._rules = policy.decide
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

        decision = self._decide(spec)
        if decision.outcome is policy.Outcome.ALLOW:
            self._record_allowed(spec, decision)
            if on_start is not None:
                on_start(spec.name)
            return self._run(spec, arguments)
        if decision.outcome is not policy.Outcome.ASK:
            self._record_denied(spec, decision)
            return ToolResult(spec.name, STATUS_REJECTED, error=decision.message)

        if spec.prepare is not None:
            try:
                spec.prepare(arguments)
            except ToolError as error:  # Illegal path or impossible edit: do not ask.
                return ToolResult(spec.name, STATUS_REJECTED, error=str(error))
        try:
            asked = self._record_ask(spec, decision)
            grant, cause, problem = self._approved(spec, arguments, asked)
        except AuditUnavailable as error:  # Not recorded, so not asked or not run.
            return ToolResult(spec.name, STATUS_REJECTED, error=f"Not run: {error}")
        if grant is None:
            return ToolResult(spec.name, STATUS_REJECTED,
                              error=problem or "The user did not approve this action.")
        if state.cancel.is_set():
            return ToolResult(spec.name, STATUS_CANCELLED, error="Cancelled by the user.")
        return self._run_protected(spec, arguments, grant, cause, on_start)

    def _decide(self, spec: ToolSpec) -> Decision:
        """Ask the policy engine about this tool; any failure is a policy_error denial.

        Only the registered definition and whether a person can approve are inputs; the
        model's arguments are not.
        """
        permission = getattr(spec.permission, "value", None)
        request = PolicyRequest(spec.name, permission, spec.destructive,
                                self.approver_available)
        return policy.evaluate(request, self._rules)

    @staticmethod
    def _policy_metadata(spec: ToolSpec, decision: Decision) -> dict[str, Any]:
        """Return the allowlisted metadata of a policy event (never arguments)."""
        return {"reason": decision.reason.value,
                "permission": getattr(spec.permission, "value", None),
                "policy_version": policy.POLICY_VERSION}

    def _record_allowed(self, spec: ToolSpec, decision: Decision) -> None:
        """Record an Allow decision as a normal event; a failure is reported, not fatal."""
        audit.get_journal().record(AuditEvent(
            "policy.allowed", Outcome.ALLOWED, _POLICY, resource=_tool_resource(spec.name),
            metadata=self._policy_metadata(spec, decision)))

    def _record_denied(self, spec: ToolSpec, decision: Decision) -> None:
        """Record a Deny decision as a critical event; the denial stands even if unrecorded."""
        audit.get_journal().record(AuditEvent(
            "policy.decided", Outcome.DENIED, _POLICY, resource=_tool_resource(spec.name),
            metadata={**self._policy_metadata(spec, decision), "decision": "deny",
                      "destructive": spec.destructive}))

    def _record_ask(self, spec: ToolSpec, decision: Decision) -> AuditEvent:
        """Durably record an Ask decision before anyone is asked; raise AuditUnavailable.

        The write is refused while any protected action is unresolved, so the person is not
        asked about an action that could not run anyway.
        """
        event = AuditEvent(
            "policy.decided", Outcome.DEFERRED, _POLICY, resource=_tool_resource(spec.name),
            metadata={**self._policy_metadata(spec, decision), "decision": "ask",
                      "destructive": spec.destructive})
        audit.get_journal().require(event)
        return event

    def _approved(self, spec: ToolSpec, arguments: dict[str, Any],
                  asked: AuditEvent) -> tuple[ApprovalGrant | None, str | None, str | None]:
        """Ask the approver and record the request and decision.

        Returns (grant, decision event ID, problem). A grant is returned only for an
        explicit approval (True) that was durably recorded (a critical event); if it cannot
        be, AuditUnavailable is raised. A denial stands even if it cannot be recorded; that
        failure is reported by the journal. An approver that fails counts as no approval and
        is not recorded as a person's decision.
        """
        journal = audit.get_journal()
        resource = _tool_resource(spec.name)
        permission = spec.permission.value
        try:
            fingerprint = policy.action_fingerprint(spec.name, permission, spec.destructive,
                                                    arguments)
        except (TypeError, ValueError):
            return None, None, policy.message(policy.Reason.POLICY_ERROR)
        request = AuditEvent("approval.requested", Outcome.REQUESTED, _EXECUTOR,
                             resource=resource, causation_id=asked.event_id,
                             metadata={"permission": permission, "destructive": spec.destructive})
        journal.record(request)
        try:
            view = _default_request(spec, arguments)
        except ToolError as error:  # The file changed, or the preview itself is impossible.
            return None, None, str(error)
        try:
            approved = self.approver(view) is True
        except Exception:  # A broken dialog must never count as an approval.
            return None, None, "Not run: the approval could not be obtained."
        decision = AuditEvent(
            "approval.decided", Outcome.ALLOWED if approved else Outcome.DENIED, audit.USER,
            resource=resource, causation_id=request.event_id,
            approval=Approval(ApprovalDecision.APPROVED if approved else ApprovalDecision.DENIED),
            metadata={"permission": permission})
        if not approved:
            journal.record(decision)
            return None, None, None
        journal.require(decision)
        return ApprovalGrant(fingerprint), decision.event_id, None

    def _run_protected(self, spec: ToolSpec, arguments: dict[str, Any], grant: ApprovalGrant,
                       cause: str | None, on_start: Callable[[str], None] | None) -> ToolResult:
        """Run an approved protected call inside a critical intent (ADR-022, P10/P11).

        The grant must match the exact call and is used once. The intent is recorded with
        require() before the handler starts, and the outcome afterwards; if the process dies
        in between, the intent stays unresolved and blocks protected actions everywhere
        until `coder audit resolve`.
        """
        exact = dict(arguments)
        try:
            grant.consume(policy.action_fingerprint(spec.name, spec.permission.value,
                                                    spec.destructive, exact))
        except (GrantError, TypeError, ValueError):
            failed = Decision(policy.Outcome.DENY, policy.Reason.POLICY_ERROR)
            self._record_denied(spec, failed)
            return ToolResult(spec.name, STATUS_REJECTED, error=failed.message)
        intent = AuditEvent("tool.protected_run", Outcome.REQUESTED, _EXECUTOR,
                            resource=_tool_resource(spec.name), causation_id=cause,
                            metadata={"permission": spec.permission.value,
                                      "destructive": spec.destructive})
        try:
            with audit.get_journal().critical(intent) as action:
                if on_start is not None:
                    on_start(spec.name)
                result = self._run(spec, exact)
                action.set_outcome(_RUN_OUTCOMES.get(result.status, Outcome.FAILED))
        except AuditUnavailable as error:  # The intent was not recorded; nothing ran.
            return ToolResult(spec.name, STATUS_REJECTED, error=f"Not run: {error}")
        return result

    def _run(self, spec: ToolSpec, arguments: dict[str, Any]) -> ToolResult:
        """Run the handler with a timeout and output limit.

        The worker receives a commit gate. On timeout the gate is closed under its lock,
        so a file publish that has not started does not start (ADR-022, Phase 4.3). A
        publish already inside the lock is waited for and, if it finishes, reported as
        its real result rather than as a timeout.
        """
        started = time.perf_counter()
        lock = threading.Lock()
        abort = threading.Event()

        correlation_id = audit.current_correlation_id()
        from coder_ai.changesets.context import clear_task_scope, current_task_scope, task_scope
        scope = current_task_scope()

        def invoke() -> Any:
            """Run the handler with this call's commit gate installed."""
            token = commit_gate.set((lock, abort))
            scope_token = None
            try:
                def _call() -> Any:
                    return spec.handler(arguments)

                if correlation_id is None and scope is None:
                    return _call()
                with audit.correlation(correlation_id) if correlation_id else nullcontext():
                    if scope is not None:
                        scope_token = task_scope(scope.plan_id, scope.task_id, scope.run_id)
                    return _call()
            finally:
                if scope_token is not None:
                    clear_task_scope(scope_token)
                commit_gate.reset(token)

        future = self._pool.submit(invoke)
        try:
            content = future.result(timeout=spec.timeout_seconds)
        except concurrent.futures.TimeoutError:
            future.cancel()
            content = self._after_timeout(spec, future, lock, abort, started)
            if isinstance(content, ToolResult):
                return content
        except (WriteAborted, ToolTimeout) as error:
            return ToolResult(spec.name, STATUS_TIMEOUT, error=str(error),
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

    def _after_timeout(self, spec: ToolSpec, future: concurrent.futures.Future[Any],
                       lock: threading.Lock, abort: threading.Event,
                       started: float) -> Any:
        """Close the commit gate and return a ToolResult, or the handler's value if it finished.

        A value is returned only when the handler completed despite the wait, which means
        its publish held the lock and finished. Otherwise the result is a timeout.
        """
        acquired = lock.acquire(timeout=COMMIT_LOCK_WAIT)
        try:
            abort.set()
        finally:
            if acquired:
                lock.release()
        try:
            return future.result(timeout=0.2 if acquired else COMMIT_LOCK_WAIT)
        except concurrent.futures.TimeoutError:
            return ToolResult(spec.name, STATUS_TIMEOUT,
                              error=f"Timed out after {spec.timeout_seconds:g}s.",
                              duration_seconds=round(time.perf_counter() - started, 3))
        except (WriteAborted, ToolTimeout) as error:
            return ToolResult(spec.name, STATUS_TIMEOUT, error=str(error),
                              duration_seconds=round(time.perf_counter() - started, 3))
        except ToolError as error:
            return ToolResult(spec.name, STATUS_ERROR, error=str(error),
                              duration_seconds=round(time.perf_counter() - started, 3))
        except Exception as error:
            return ToolResult(spec.name, STATUS_ERROR,
                              error=f"Internal tool error ({type(error).__name__}).",
                              duration_seconds=round(time.perf_counter() - started, 3))

    def close(self) -> None:
        """Release the worker threads."""
        self._pool.shutdown(wait=False, cancel_futures=True)
