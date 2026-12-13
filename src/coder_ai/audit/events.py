"""Typed audit events: a closed catalogue, validation and privacy rules (ADR-021).

Every event is checked against the catalogue before it is stored. Unknown types, actions,
outcomes, resource kinds or metadata keys are rejected, never stored as arbitrary data.

Privacy is by allowlist: an event has only the fields below, and metadata only the keys its
type allows, each with a scalar value. Prompts, answers, file contents, tool input or output,
command arguments, credentials and absolute paths have no field to go in. Free text (error
summaries and metadata strings) is additionally redacted with the context redactor, stripped
of control characters, has absolute paths replaced and is cut to a fixed length.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

SCHEMA_VERSION = 1
MAX_METADATA_BYTES = 2048
MAX_TEXT = 200
MAX_IDENTIFIER = 128
INVALID_IDENTIFIER = "invalid-identifier"
# The store adds these to each event; everything else comes from AuditEvent.payload().
STORE_FIELDS = ("seq", "recorded_at", "prev_hash")


class Category(str, Enum):
    """What area of CODER AI an event belongs to."""

    LIFECYCLE = "lifecycle"
    USER = "user"
    APPROVAL = "approval"
    MODEL = "model"
    TOOL = "tool"
    FILE_GIT = "file_git"
    CONFIG = "config"
    CREDENTIAL = "credential"
    SECURITY = "security"
    AUDIT = "audit"
    POLICY = "policy"


class Importance(str, Enum):
    """How a recording failure is handled (see journal.py)."""

    CRITICAL = "critical"
    NORMAL = "normal"
    DIAGNOSTIC = "diagnostic"


class Outcome(str, Enum):
    """The state an event reports."""

    REQUESTED = "requested"
    ALLOWED = "allowed"
    DENIED = "denied"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    REFUSED = "refused"
    TIMED_OUT = "timed_out"
    DEFERRED = "deferred"  # A policy passed the decision to a person (ADR-022).


class Action(str, Enum):
    """The verb an event records."""

    START = "start"
    STOP = "stop"
    RUN = "run"
    CREATE = "create"
    VERIFY = "verify"
    EXPORT = "export"
    ARCHIVE = "archive"
    RECORD = "record"
    INVOKE = "invoke"
    SWITCH = "switch"
    DOWNLOAD = "download"
    CALL = "call"
    REQUEST = "request"
    DECIDE = "decide"
    APPROVE = "approve"
    REJECT = "reject"
    DELETE = "delete"
    UPDATE = "update"
    SAVE = "save"
    REPLACE = "replace"
    REMOVE = "remove"
    REFUSE = "refuse"
    INSPECT = "inspect"
    RESOLVE = "resolve"


class ActorKind(str, Enum):
    """Who caused an event."""

    USER = "user"
    SYSTEM = "system"
    MODEL = "model"
    COMPONENT = "component"


class ResourceKind(str, Enum):
    """What an event is about."""

    MODEL = "model"
    TOOL = "tool"
    CONFIG = "config"
    CREDENTIAL = "credential"
    CONTEXT = "context"
    PLAN = "plan"
    JOURNAL = "journal"
    COMMAND = "command"
    REPOSITORY = "repository"
    SESSION = "session"
    CHANGESET = "changeset"


class Decision(str, Enum):
    """An approval decision."""

    APPROVED = "approved"
    DENIED = "denied"


class Channel(str, Enum):
    """Where a person made a decision."""

    CLI = "cli"
    TUI = "tui"


# Closed value sets for metadata keys that name a reason or scope.
REFUSAL_REASONS = frozenset({"remote_model", "unconfirmed_locality", "git_safety"})
DELETION_SCOPES = frozenset({"index", "sessions", "session", "all_projects"})
OPERATIONS = frozenset({"chat", "stream", "ask", "setup_check", "status", "diff"})
INTERFACES = frozenset({"tui", "cli"})
STOP_REASONS = frozenset({"cancelled", "limit", "rounds"})
VERIFICATION_STATES = frozenset({"verified", "failed", "unreadable"})
# Task and plan states (agent/schema.py) and the task actions you can take (orchestrator.py).
TASK_ACTION_NAMES = frozenset({"start", "done", "fail", "block", "unblock", "pause", "reopen",
                               "cancel", "remove"})
TASK_STATES = frozenset({"pending", "ready", "in_progress", "blocked", "completed", "failed",
                         "cancelled", "removed"})
PLAN_STATES = frozenset({"draft", "approved", "rejected", "completed", "cancelled"})
RECONCILED_RESULTS = frozenset({"unknown"})
# Policy decisions and reasons (coder_ai.policy.engine; ADR-022). Kept equal by a test.
POLICY_DECISIONS = frozenset({"ask", "deny"})
POLICY_REASONS = frozenset({"read_only", "write_requires_approval", "command_requires_approval",
                            "destructive_requires_confirmation", "no_approver",
                            "egress_gate_unavailable", "external_requires_approval",
                            "unknown_permission", "policy_error"})
TASK_COMPLEXITIES = frozenset({"small", "medium", "large", "unknown"})
ROUTING_OUTCOMES_META = frozenset({"selected", "refused", "no_match"})
ROUTING_ROLES = frozenset({"executor", "reviewer"})
ROUTING_CATEGORIES = frozenset({"implementation", "verification", "review", "research", "general"})
TASK_FAILURE_CATEGORIES = frozenset({
    "provider_unavailable",
    "provider_execution_error",
    "tool_execution_error",
    "timeout",
    "task_cancelled",
    "verification_failure",
    "policy_denial",
    "invalid_plan_state",
    "interrupted_execution",
    "context_overflow",
    "unknown",
})
TASK_RETRY_ACTIONS = frozenset({"retry", "stop"})
TASK_AI_REVIEW_STATUSES = frozenset({"passed", "failed", "refused", "skipped"})
SUPERVISOR_OUTCOMES_META = frozenset({"accept", "needs_user", "halt", "blocked"})
SUPERVISOR_REASONS_META = frozenset({
    "execution_succeeded",
    "execution_failed",
    "execution_cancelled",
    "execution_interrupted",
    "verification_passed",
    "verification_failed",
    "verification_unavailable",
    "verification_not_run",
    "review_passed",
    "review_findings_blocking",
    "review_refused",
    "review_not_run",
    "retry_limit_reached",
    "policy_failure_recorded",
    "task_not_runnable",
    "dependencies_unmet",
})
COORDINATION_MODES = frozenset({"sequential"})
COORD_SKIP_REASONS_META = frozenset({
    "completed",
    "cancelled",
    "blocked",
    "dependency_failed",
    "not_ready",
})
AUTONOMY_LEVELS_META = frozenset({
    "suggest_only",
    "approve_each_action",
    "approve_plan",
    "policy_bounded",
})
TASK_RETRY_REASONS = frozenset({
    "safe_local_retry",
    "not_eligible",
    "retry_limit",
    "retries_disabled",
})

ROUTING_REASONS = frozenset({
    "local_executor_selected",
    "explicit_selection_valid",
    "tool_calling_required",
    "tool_calling_missing",
    "not_execution_task",
    "model_ineligible",
    "model_remote_refused",
    "provider_not_local",
    "reviewer_selected",
    "reviewer_explicit",
    "reviewer_explicit_unverified",
    "no_reviewer_eligible",
    "gemini_not_auto_routed",
    "reviewer_separate_from_executor",
    "no_local_provider",
})


@dataclass(frozen=True)
class EventSpec:
    """One catalogue entry: the fixed category, importance and allowed values of a type.

    metadata maps each allowed key to its type (str, int or bool) or to a frozenset of the
    only strings it may hold.
    """

    type: str
    category: Category
    importance: Importance
    actions: tuple[Action, ...]
    outcomes: frozenset[Outcome]
    metadata: Mapping[str, Any] = field(default_factory=dict)
    resources: frozenset[ResourceKind] = frozenset()


def _spec(type_: str, category: Category, importance: Importance, actions: tuple[Action, ...],
          outcomes: set[Outcome], metadata: Mapping[str, Any] | None = None,
          resources: set[ResourceKind] | None = None) -> EventSpec:
    """Build a catalogue entry."""
    return EventSpec(type_, category, importance, actions, frozenset(outcomes),
                     dict(metadata or {}), frozenset(resources or ()))


O = Outcome
_ACTION_OUTCOMES = {O.REQUESTED, O.SUCCEEDED, O.FAILED}
CATALOGUE: dict[str, EventSpec] = {spec.type: spec for spec in (
    _spec("app.started", Category.LIFECYCLE, Importance.DIAGNOSTIC, (Action.START,),
          {O.SUCCEEDED}, {"interface": INTERFACES}),
    _spec("app.stopped", Category.LIFECYCLE, Importance.DIAGNOSTIC, (Action.STOP,),
          {O.SUCCEEDED}, {"interface": INTERFACES}),
    _spec("cli.command", Category.LIFECYCLE, Importance.DIAGNOSTIC, (Action.RUN,),
          {O.SUCCEEDED, O.FAILED, O.CANCELLED},
          {"command": str, "subcommand": str, "exit_code": int}, {ResourceKind.COMMAND}),
    _spec("journal.verified", Category.AUDIT, Importance.DIAGNOSTIC, (Action.VERIFY,),
          {O.SUCCEEDED, O.FAILED}, {"events": int, "problems": int, "warnings": int},
          {ResourceKind.JOURNAL}),
    _spec("journal.exported", Category.AUDIT, Importance.NORMAL, (Action.EXPORT,),
          {O.SUCCEEDED, O.FAILED}, {"events": int, "head_seq": int}, {ResourceKind.JOURNAL}),
    _spec("journal.archived", Category.AUDIT, Importance.CRITICAL, (Action.ARCHIVE,),
          {O.SUCCEEDED},
          {"previous_journal_id": str, "previous_head_seq": int,
           "previous_verified": VERIFICATION_STATES}, {ResourceKind.JOURNAL}),
    _spec("journal.recording_failed", Category.AUDIT, Importance.DIAGNOSTIC, (Action.RECORD,),
          {O.FAILED},
          {"failed_events": int, "critical_events": int, "error_kind": str, "lost_type": str},
          {ResourceKind.JOURNAL}),
    _spec("journal.reconciled", Category.AUDIT, Importance.CRITICAL, (Action.RESOLVE,),
          {O.SUCCEEDED}, {"reconciled_type": str, "reconciled_seq": int,
                          "result": RECONCILED_RESULTS}, {ResourceKind.JOURNAL}),
    _spec("model.invocation", Category.MODEL, Importance.NORMAL, (Action.INVOKE,),
          {O.REQUESTED, O.SUCCEEDED, O.FAILED, O.CANCELLED, O.TIMED_OUT, O.REFUSED},
          {"operation": OPERATIONS, "tools": bool, "structured": bool, "messages": int,
           "tool_calls": int, "finish_reason": str}, {ResourceKind.MODEL}),
    _spec("model.session_switched", Category.MODEL, Importance.NORMAL, (Action.SWITCH,),
          {O.SUCCEEDED, O.CANCELLED, O.FAILED}, {"previous_model": str}, {ResourceKind.MODEL}),
    _spec("model.download", Category.MODEL, Importance.CRITICAL, (Action.DOWNLOAD,),
          {O.REQUESTED, O.SUCCEEDED, O.FAILED, O.CANCELLED}, {}, {ResourceKind.MODEL}),
    _spec("tool.call", Category.TOOL, Importance.NORMAL, (Action.CALL,),
          {O.REQUESTED, O.SUCCEEDED, O.FAILED, O.DENIED, O.REFUSED, O.TIMED_OUT, O.CANCELLED},
          {"status": str, "truncated": bool, "permission": str}, {ResourceKind.TOOL}),
    _spec("tool.turn_stopped", Category.TOOL, Importance.NORMAL, (Action.STOP,),
          {O.CANCELLED, O.REFUSED}, {"reason": STOP_REASONS}),
    _spec("tool.protected_run", Category.TOOL, Importance.CRITICAL, (Action.RUN,),
          {O.REQUESTED, O.SUCCEEDED, O.FAILED, O.TIMED_OUT, O.CANCELLED},
          {"permission": str, "destructive": bool}, {ResourceKind.TOOL}),
    _spec("policy.allowed", Category.POLICY, Importance.NORMAL, (Action.DECIDE,),
          {O.ALLOWED}, {"reason": POLICY_REASONS, "permission": str, "policy_version": int},
          {ResourceKind.TOOL}),
    _spec("policy.decided", Category.POLICY, Importance.CRITICAL, (Action.DECIDE,),
          {O.DEFERRED, O.DENIED},
          {"decision": POLICY_DECISIONS, "reason": POLICY_REASONS, "permission": str,
           "destructive": bool, "policy_version": int}, {ResourceKind.TOOL}),
    _spec("approval.requested", Category.APPROVAL, Importance.NORMAL, (Action.REQUEST,),
          {O.REQUESTED}, {"permission": str, "destructive": bool}, {ResourceKind.TOOL}),
    _spec("approval.decided", Category.APPROVAL, Importance.CRITICAL, (Action.DECIDE,),
          {O.ALLOWED, O.DENIED}, {"permission": str}, {ResourceKind.TOOL}),
    _spec("plan.created", Category.USER, Importance.NORMAL, (Action.CREATE,),
          {O.SUCCEEDED, O.FAILED}, {"tasks": int}, {ResourceKind.PLAN}),
    _spec("plan.decided", Category.APPROVAL, Importance.CRITICAL, (Action.APPROVE, Action.REJECT),
          {O.ALLOWED, O.DENIED}, {"revision": int}, {ResourceKind.PLAN}),
    _spec("task.state_changed", Category.USER, Importance.NORMAL, (Action.UPDATE,),
          {O.SUCCEEDED, O.FAILED},
          {"task": str, "action": TASK_ACTION_NAMES, "from_status": TASK_STATES,
           "to_status": TASK_STATES, "plan_status": PLAN_STATES, "saved": bool},
          {ResourceKind.PLAN}),
    _spec("plan.deleted", Category.USER, Importance.CRITICAL, (Action.DELETE,),
          _ACTION_OUTCOMES, {"count": int}, {ResourceKind.PLAN}),
    _spec("context.deleted", Category.USER, Importance.CRITICAL, (Action.DELETE,),
          _ACTION_OUTCOMES, {"scope": DELETION_SCOPES, "count": int},
          {ResourceKind.CONTEXT, ResourceKind.SESSION}),
    _spec("config.changed", Category.CONFIG, Importance.CRITICAL, (Action.UPDATE,),
          _ACTION_OUTCOMES, {"key": frozenset({"provider", "ollama.model"}), "value": str},
          {ResourceKind.CONFIG}),
    _spec("config.created", Category.CONFIG, Importance.CRITICAL, (Action.CREATE,),
          _ACTION_OUTCOMES, {"created": bool}, {ResourceKind.CONFIG}),
    _spec("credential.changed", Category.CREDENTIAL, Importance.CRITICAL,
          (Action.SAVE, Action.REPLACE, Action.REMOVE), _ACTION_OUTCOMES, {"backend": str},
          {ResourceKind.CREDENTIAL}),
    _spec("security.refused", Category.SECURITY, Importance.CRITICAL, (Action.REFUSE,),
          {O.REFUSED}, {"reason": REFUSAL_REASONS},
          {ResourceKind.MODEL, ResourceKind.REPOSITORY}),
    _spec("git.inspected", Category.FILE_GIT, Importance.DIAGNOSTIC, (Action.INSPECT,),
          {O.SUCCEEDED, O.FAILED, O.TIMED_OUT}, {"operation": OPERATIONS, "repository": bool,
                                                "truncated": bool}, {ResourceKind.REPOSITORY}),
    _spec("changeset.recorded", Category.FILE_GIT, Importance.NORMAL, (Action.CREATE,),
          {O.SUCCEEDED, O.FAILED}, {"changeset_id": str, "entries": int, "files": int},
          {ResourceKind.CHANGESET}),
    _spec("changeset.rollback", Category.TOOL, Importance.CRITICAL, (Action.RUN,),
          {O.REQUESTED, O.SUCCEEDED, O.FAILED, O.REFUSED, O.TIMED_OUT, O.CANCELLED},
          {"changeset_id": str, "files": int, "conflicts": int}, {ResourceKind.CHANGESET}),
    _spec("task.executed", Category.USER, Importance.CRITICAL, (Action.RUN,),
          {O.SUCCEEDED, O.FAILED, O.CANCELLED},
          {"task": str, "tool_calls": int, "changeset_id": str}, {ResourceKind.PLAN}),
    _spec("task.failure.classified", Category.USER, Importance.NORMAL, (Action.DECIDE,),
          {O.FAILED, O.REFUSED},
          {"task": str, "category": TASK_FAILURE_CATEGORIES, "retryable": bool,
           "tool_calls": int},
          {ResourceKind.PLAN}),
    _spec("task.retry.decided", Category.USER, Importance.NORMAL, (Action.DECIDE,),
          {O.SUCCEEDED, O.REFUSED},
          {"task": str, "action": TASK_RETRY_ACTIONS, "attempt": int,
           "reason": TASK_RETRY_REASONS},
          {ResourceKind.PLAN}),
    _spec("task.review.completed", Category.SECURITY, Importance.NORMAL, (Action.RUN,),
          {O.SUCCEEDED, O.FAILED, O.REFUSED},
          {"task": str, "provider": str, "status": TASK_AI_REVIEW_STATUSES,
           "findings": int, "critical": int, "error": int, "warn": int},
          {ResourceKind.PLAN}),
    _spec("supervisor.evaluated", Category.USER, Importance.NORMAL, (Action.DECIDE,),
          {O.SUCCEEDED, O.FAILED, O.REFUSED},
          {"task": str, "outcome": SUPERVISOR_OUTCOMES_META, "reason": SUPERVISOR_REASONS_META,
           "requires_user": bool, "may_complete": bool, "recommendations": int},
          {ResourceKind.PLAN}),
    _spec("coordination.started", Category.USER, Importance.NORMAL, (Action.REQUEST,),
          {O.REQUESTED},
          {"tasks": int, "mode": COORDINATION_MODES},
          {ResourceKind.PLAN}),
    _spec("coordination.completed", Category.USER, Importance.NORMAL, (Action.RUN,),
          {O.SUCCEEDED, O.FAILED},
          {"attempted": int, "succeeded": int, "failed": int, "stopped": bool},
          {ResourceKind.PLAN}),
    _spec("coordination.task_skipped", Category.USER, Importance.NORMAL, (Action.REFUSE,),
          {O.REFUSED},
          {"task": str, "reason": COORD_SKIP_REASONS_META},
          {ResourceKind.PLAN}),
    _spec("task.verified", Category.USER, Importance.CRITICAL, (Action.VERIFY,),
          {O.SUCCEEDED, O.FAILED, O.CANCELLED, O.REFUSED},
          {"task": str, "checks": int, "passed": int,
           "status": frozenset({"passed", "failed", "unavailable", "cancelled"})},
          {ResourceKind.PLAN}),
    _spec("task.verification_overridden", Category.APPROVAL, Importance.CRITICAL, (Action.APPROVE,),
          {O.SUCCEEDED},
          {"task": str, "note_length": int}, {ResourceKind.PLAN}),
    _spec("egress.requested", Category.SECURITY, Importance.CRITICAL, (Action.REQUEST,),
          {O.REQUESTED, O.SUCCEEDED, O.FAILED, O.CANCELLED, O.REFUSED, O.DENIED},
          {"destination": str, "purpose": str, "categories": int, "content_hash": str, "bytes": int},
          {ResourceKind.MODEL}),
    _spec("egress.decided", Category.APPROVAL, Importance.CRITICAL, (Action.DECIDE,),
          {O.ALLOWED, O.DENIED},
          {"approved": bool, "content_hash": str}, {ResourceKind.MODEL}),
    _spec("egress.transferred", Category.SECURITY, Importance.CRITICAL, (Action.RUN,),
          {O.SUCCEEDED, O.FAILED, O.CANCELLED},
          {"prompt_tokens": int, "completion_tokens": int, "total_tokens": int},
          {ResourceKind.MODEL}),
    _spec("review.requested", Category.SECURITY, Importance.NORMAL, (Action.REQUEST,),
          {O.REQUESTED},
          {"provider": str, "content_hash": str, "bytes": int, "categories": int},
          {ResourceKind.MODEL, ResourceKind.PLAN}),
    _spec("review.completed", Category.SECURITY, Importance.NORMAL, (Action.RUN,),
          {O.SUCCEEDED, O.FAILED, O.CANCELLED, O.REFUSED},
          {"provider": str, "findings": int, "duration_ms": int, "cli_version": str},
          {ResourceKind.MODEL, ResourceKind.PLAN}),
    _spec("routing.decided", Category.MODEL, Importance.NORMAL, (Action.DECIDE,),
          {O.SUCCEEDED, O.REFUSED, O.FAILED},
          {"task": str, "role": ROUTING_ROLES, "category": ROUTING_CATEGORIES,
           "complexity": TASK_COMPLEXITIES, "outcome": ROUTING_OUTCOMES_META,
           "reason": ROUTING_REASONS, "capabilities": int,
           "provider": str, "model": str, "reviewer": str},
          {ResourceKind.PLAN}),
    _spec("autonomy.changed", Category.CONFIG, Importance.CRITICAL, (Action.UPDATE,),
          _ACTION_OUTCOMES,
          {"previous": AUTONOMY_LEVELS_META, "level": AUTONOMY_LEVELS_META, "source": str},
          {ResourceKind.CONFIG}),
    _spec("autonomy.auto_approved", Category.APPROVAL, Importance.NORMAL, (Action.APPROVE,),
          {O.ALLOWED},
          {"tool": str, "permission": str, "destructive": bool, "level": AUTONOMY_LEVELS_META},
          {ResourceKind.TOOL}),
    _spec("task.regression.recorded", Category.USER, Importance.NORMAL, (Action.RECORD,),
          {O.SUCCEEDED, O.FAILED},
          {"task": str, "for_run_id": str, "checks": int, "passed": int, "history_size": int},
          {ResourceKind.PLAN}),
)}
del O

# Identifiers: model names such as "qwen2.5-coder:7b" or "library/model:tag", tool names,
# provider ids. No spaces, quotes, backslashes, control characters or leading "/", "~" or ".".
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]*")
_DRIVE = re.compile(r"^[A-Za-z]:[\\/]")
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}")
_PROJECT_ID = re.compile(r"[0-9a-f]{16}")
_ERROR_KIND = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
# An absolute path: /..., ~..., C:\... or \\server\...; URLs (scheme://host/...) are not
# matched because "/" there follows ":" or another "/".
_ABSOLUTE_PATH = re.compile(r"(?<![\w:/.\\-])(?:~[\w.-]*[/\\]?|/(?=[^\s/])|[A-Za-z]:[\\/]|\\\\)"
                            r"[^\s'\"<>|]*")


def _redact(text: str) -> str:
    """Redact secret-looking values with the context redactor (imported late: no cycles)."""
    from coder_ai.context.privacy import redact_secrets

    return redact_secrets(text)


def safe_text(value: Any, limit: int = MAX_TEXT) -> str:
    """Return text that is safe to store and show: redacted, no controls, no absolute paths.

    Secret-looking values become [REDACTED], absolute paths become [path], control
    characters (including terminal escapes and newlines) are removed or turned into spaces,
    and the result is cut to limit characters. Applying it twice changes nothing.
    """
    text = _redact(str(value))
    text = _CONTROL.sub(" ", text)
    text = _ABSOLUTE_PATH.sub("[path]", text)
    text = " ".join(text.split())
    if len(text) > limit:
        text = text[:limit - 1].rstrip() + "…"
    return text


def is_identifier(value: Any) -> bool:
    """Return True if value may be stored as an identifier (model, tool or provider name)."""
    return (isinstance(value, str) and len(value) <= MAX_IDENTIFIER
            and bool(_IDENTIFIER.fullmatch(value)) and not _DRIVE.match(value)
            and _redact(value) == value)


def identifier(value: Any) -> str:
    """Return value if it is a safe identifier, otherwise a fixed placeholder.

    Used for names that come from users or providers, so an odd name never stops an event
    from being recorded and is never stored as given.
    """
    text = str(value).strip() if value is not None else ""
    return text if is_identifier(text) else INVALID_IDENTIFIER


def is_provider_id(value: Any) -> bool:
    """Return True if value has the form of a provider id (lower-case letters and digits)."""
    return isinstance(value, str) and bool(re.fullmatch(r"[a-z][a-z0-9]*", value))


def project_ref(value: Any) -> str | None:
    """Return value if it is a project ID (the context store's project_id()), else None."""
    return value if isinstance(value, str) and _PROJECT_ID.fullmatch(value) else None


def without_credentials(value: str) -> str:
    """Return a URL-like value with any user:password@ part removed."""
    return re.sub(r"(?i)\b([a-z][a-z0-9+.-]*://)[^\s/@]*@", r"\1", value)


def _require(condition: bool, message: str) -> None:
    """Raise ValueError (an invalid event) unless condition holds."""
    if not condition:
        raise ValueError(message)


def _check_identifier(value: Any, name: str) -> None:
    """Reject a value that is not a safe identifier."""
    _require(is_identifier(value), f"{name} is not a safe identifier.")


@dataclass(frozen=True)
class Actor:
    """Who caused the event: a kind and a fixed identifier such as 'tool_executor'."""

    kind: ActorKind
    id: str

    def __post_init__(self) -> None:
        """Validate the kind and identifier."""
        _require(isinstance(self.kind, ActorKind), "actor.kind is not an ActorKind.")
        _require(isinstance(self.id, str) and bool(_TOKEN.fullmatch(self.id)),
                 "actor.id is not a safe token.")

    def to_dict(self) -> dict[str, str]:
        """Return the stored form."""
        return {"kind": self.kind.value, "id": self.id}


@dataclass(frozen=True)
class Resource:
    """What the event is about: a kind and an identifier, never an absolute path."""

    kind: ResourceKind
    ref: str

    def __post_init__(self) -> None:
        """Validate the kind and reference."""
        _require(isinstance(self.kind, ResourceKind), "resource.kind is not a ResourceKind.")
        _check_identifier(self.ref, "resource.ref")

    def to_dict(self) -> dict[str, str]:
        """Return the stored form."""
        return {"kind": self.kind.value, "ref": self.ref}


@dataclass(frozen=True)
class Approval:
    """A person's decision, and where it was made if known."""

    decision: Decision
    approver: str = "user"
    channel: Channel | None = None

    def __post_init__(self) -> None:
        """Validate the decision, approver and channel."""
        _require(isinstance(self.decision, Decision), "approval.decision is not a Decision.")
        _require(self.approver == "user", "approval.approver must be 'user'.")
        _require(self.channel is None or isinstance(self.channel, Channel),
                 "approval.channel is not a Channel.")

    def to_dict(self) -> dict[str, str]:
        """Return the stored form."""
        data = {"decision": self.decision.value, "approver": self.approver}
        if self.channel is not None:
            data["channel"] = self.channel.value
        return data


@dataclass(frozen=True)
class ProviderIdentity:
    """The provider, model and model build an event concerns."""

    id: str
    model: str | None = None
    build: str | None = None

    def __post_init__(self) -> None:
        """Validate each identifier."""
        _require(is_provider_id(self.id), "provider.id is not a provider id.")
        for name in ("model", "build"):
            value = getattr(self, name)
            if value is not None:
                _check_identifier(value, f"provider.{name}")

    def to_dict(self) -> dict[str, str]:
        """Return the stored form."""
        data = {"id": self.id}
        for name in ("model", "build"):
            if getattr(self, name) is not None:
                data[name] = getattr(self, name)
        return data


@dataclass(frozen=True)
class ErrorSummary:
    """A failure's kind and a short, redacted, sanitized message."""

    kind: str
    message: str | None = None

    def __post_init__(self) -> None:
        """Validate the kind; make the message safe to store."""
        _require(isinstance(self.kind, str) and bool(_ERROR_KIND.fullmatch(self.kind)),
                 "error.kind is not a safe token.")
        if self.message is not None:
            object.__setattr__(self, "message", safe_text(self.message) or None)

    @classmethod
    def of(cls, error: BaseException) -> ErrorSummary:
        """Summarize an exception by its kind attribute or class name, and safe message."""
        kind = getattr(error, "kind", None)
        if not (isinstance(kind, str) and _ERROR_KIND.fullmatch(kind)):
            kind = type(error).__name__
        return cls(kind if _ERROR_KIND.fullmatch(kind) else "error", str(error) or None)

    def to_dict(self) -> dict[str, str]:
        """Return the stored form."""
        data = {"kind": self.kind}
        if self.message:
            data["message"] = self.message
        return data


@dataclass(frozen=True)
class Tokens:
    """Token counts reported for a model request."""

    prompt: int | None = None
    output: int | None = None

    def __post_init__(self) -> None:
        """Accept only non-negative integers or None."""
        for name in ("prompt", "output"):
            value = getattr(self, name)
            _require(value is None or (isinstance(value, int) and not isinstance(value, bool)
                                       and value >= 0), f"tokens.{name} is not a count.")

    def to_dict(self) -> dict[str, int]:
        """Return the stored form, without unknown counts."""
        return {name: getattr(self, name) for name in ("prompt", "output")
                if getattr(self, name) is not None}


def _metadata(spec: EventSpec, metadata: Mapping[str, Any]) -> dict[str, Any]:
    """Return validated, sanitized metadata for the type; reject anything not allowed."""
    _require(isinstance(metadata, Mapping), "metadata must be a mapping.")
    cleaned: dict[str, Any] = {}
    for key, value in metadata.items():
        _require(key in spec.metadata, f"metadata key {key!r} is not allowed for {spec.type}.")
        rule = spec.metadata[key]
        if value is None:
            continue
        if isinstance(rule, frozenset):
            _require(isinstance(value, str) and value in rule,
                     f"metadata {key!r} has a value that is not allowed.")
        elif rule is bool:
            _require(isinstance(value, bool), f"metadata {key!r} must be true or false.")
        elif rule is int:
            _require(isinstance(value, int) and not isinstance(value, bool),
                     f"metadata {key!r} must be an integer.")
        else:
            _require(isinstance(value, str), f"metadata {key!r} must be text.")
            value = safe_text(value)
        cleaned[key] = value
    size = len(json.dumps(cleaned, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False).encode("utf-8"))
    _require(size <= MAX_METADATA_BYTES, f"metadata is larger than {MAX_METADATA_BYTES} bytes.")
    return cleaned


@dataclass(frozen=True)
class AuditEvent:
    """One validated audit event; category and importance come from the catalogue.

    The store adds the sequence number, timestamp and hashes. Construction raises
    ValueError for an unknown type, a value outside the catalogue or unsafe content.
    """

    type: str
    outcome: Outcome
    actor: Actor
    action: Action | None = None
    resource: Resource | None = None
    approval: Approval | None = None
    provider: ProviderIdentity | None = None
    error: ErrorSummary | None = None
    duration_ms: int | None = None
    tokens: Tokens | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)
    correlation_id: str | None = None
    causation_id: str | None = None
    project_id: str | None = None
    event_id: str = field(default_factory=lambda: str(uuid.uuid4()))

    def __post_init__(self) -> None:
        """Validate every field against the catalogue and the privacy rules."""
        spec = CATALOGUE.get(self.type) if isinstance(self.type, str) else None
        _require(spec is not None, f"Unknown audit event type {self.type!r}.")
        _require(isinstance(self.outcome, Outcome), "outcome is not an Outcome.")
        _require(self.outcome in spec.outcomes, f"{self.type} cannot have outcome "
                                                f"{self.outcome.value}.")
        _require(isinstance(self.actor, Actor), "actor is required.")
        if self.action is None:
            object.__setattr__(self, "action", spec.actions[0])
        _require(isinstance(self.action, Action) and self.action in spec.actions,
                 f"{self.type} cannot have this action.")
        for name, kind in (("resource", Resource), ("approval", Approval),
                           ("provider", ProviderIdentity), ("error", ErrorSummary),
                           ("tokens", Tokens)):
            value = getattr(self, name)
            _require(value is None or isinstance(value, kind), f"{name} has the wrong type.")
        if self.resource is not None:
            _require(self.resource.kind in spec.resources,
                     f"{self.type} cannot concern a {self.resource.kind.value}.")
        _require(self.duration_ms is None or (isinstance(self.duration_ms, int)
                                              and not isinstance(self.duration_ms, bool)
                                              and self.duration_ms >= 0),
                 "duration_ms must be a non-negative integer.")
        object.__setattr__(self, "metadata", _metadata(spec, self.metadata))
        for name in ("correlation_id", "causation_id", "event_id"):
            value = getattr(self, name)
            if value is not None:
                pattern = _TOKEN if name == "correlation_id" else _UUID
                _require(isinstance(value, str) and bool(pattern.fullmatch(value)),
                         f"{name} is malformed.")
        _require(self.project_id is None or (isinstance(self.project_id, str)
                                             and bool(_PROJECT_ID.fullmatch(self.project_id))),
                 "project_id is malformed.")

    @property
    def spec(self) -> EventSpec:
        """Return the catalogue entry for this event's type."""
        return CATALOGUE[self.type]

    @property
    def importance(self) -> Importance:
        """Return how a failure to record this event is handled."""
        return self.spec.importance

    def payload(self, run_id: str) -> dict[str, Any]:
        """Return the stored form, without the fields the store adds."""
        spec = self.spec
        data: dict[str, Any] = {
            "schema": SCHEMA_VERSION, "event_id": self.event_id, "run_id": run_id,
            "type": self.type, "category": spec.category.value,
            "importance": spec.importance.value, "actor": self.actor.to_dict(),
            "action": self.action.value, "outcome": self.outcome.value,
        }
        for name in ("resource", "approval", "provider", "error", "tokens"):
            value = getattr(self, name)
            if value is not None:
                data[name] = value.to_dict()
        for name in ("duration_ms", "correlation_id", "causation_id", "project_id"):
            if getattr(self, name) is not None:
                data[name] = getattr(self, name)
        if self.metadata:
            data["metadata"] = dict(self.metadata)
        return data


def _enum(kind: type[Enum], value: Any, name: str) -> Any:
    """Return the enum member for a stored value, or raise ValueError."""
    try:
        return kind(value)
    except ValueError:
        raise ValueError(f"{name} has an unknown value.") from None


def event_from_record(record: Mapping[str, Any]) -> tuple[AuditEvent, str]:
    """Rebuild a stored event and return it with its run id; raise ValueError if invalid.

    The record must be exactly what payload() produces plus the store fields: re-validating
    it and comparing the result detects unknown fields, out-of-catalogue values and content
    that the privacy rules would not have let through.
    """
    _require(isinstance(record, Mapping), "The record is not an object.")
    _require(record.get("schema") == SCHEMA_VERSION, "The record has an unknown schema version.")
    run_id = record.get("run_id")
    _require(isinstance(run_id, str) and bool(_TOKEN.fullmatch(run_id)), "run_id is malformed.")

    def part(name: str, build: Any) -> Any:
        """Rebuild an optional nested object."""
        value = record.get(name)
        if value is None:
            return None
        _require(isinstance(value, Mapping), f"{name} is not an object.")
        return build(value)

    actor = record.get("actor")
    _require(isinstance(actor, Mapping), "actor is not an object.")
    event = AuditEvent(
        type=record.get("type"),
        outcome=_enum(Outcome, record.get("outcome"), "outcome"),
        actor=Actor(_enum(ActorKind, actor.get("kind"), "actor.kind"), actor.get("id")),
        action=_enum(Action, record.get("action"), "action"),
        resource=part("resource", lambda v: Resource(_enum(ResourceKind, v.get("kind"),
                                                           "resource.kind"), v.get("ref"))),
        approval=part("approval", lambda v: Approval(
            _enum(Decision, v.get("decision"), "approval.decision"), v.get("approver"),
            None if v.get("channel") is None else _enum(Channel, v.get("channel"),
                                                        "approval.channel"))),
        provider=part("provider", lambda v: ProviderIdentity(v.get("id"), v.get("model"),
                                                             v.get("build"))),
        error=part("error", lambda v: ErrorSummary(v.get("kind"), v.get("message"))),
        tokens=part("tokens", lambda v: Tokens(v.get("prompt"), v.get("output"))),
        duration_ms=record.get("duration_ms"),
        metadata=record.get("metadata") or {},
        correlation_id=record.get("correlation_id"),
        causation_id=record.get("causation_id"),
        project_id=record.get("project_id"),
        event_id=record.get("event_id"),
    )
    stored = {key: value for key, value in record.items() if key not in STORE_FIELDS}
    _require(event.payload(run_id) == stored, "The record has fields or values that the "
                                              "event schema does not allow.")
    return event, run_id
