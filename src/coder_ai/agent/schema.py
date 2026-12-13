"""Typed, immutable plan and task records, strictly validated when loaded from storage."""

import re
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any

from coder_ai.context.memory import SESSION_ID

PLAN_VERSION = 1
PLAN_ID = SESSION_ID
TASK_ID = re.compile(r"^T[1-9]\d{0,2}$")

PLAN_DRAFT = "draft"
PLAN_APPROVED = "approved"
PLAN_REJECTED = "rejected"
PLAN_COMPLETED = "completed"
PLAN_CANCELLED = "cancelled"
PLAN_STATUSES = (PLAN_DRAFT, PLAN_APPROVED, PLAN_REJECTED, PLAN_COMPLETED, PLAN_CANCELLED)

PENDING = "pending"
READY = "ready"
IN_PROGRESS = "in_progress"
BLOCKED = "blocked"
COMPLETED = "completed"
FAILED = "failed"
CANCELLED = "cancelled"
TASK_STATUSES = (PENDING, READY, IN_PROGRESS, BLOCKED, COMPLETED, FAILED, CANCELLED)

EXEC_RUNNING = "running"
EXEC_SUCCEEDED = "succeeded"
EXEC_FAILED = "failed"
EXEC_CANCELLED = "cancelled"
EXEC_INTERRUPTED = "interrupted"
EXEC_STATUSES = (EXEC_RUNNING, EXEC_SUCCEEDED, EXEC_FAILED, EXEC_CANCELLED, EXEC_INTERRUPTED)

VERIF_RUNNING = "running"
VERIF_PASSED = "passed"
VERIF_FAILED = "failed"
VERIF_UNAVAILABLE = "unavailable"
VERIF_CANCELLED = "cancelled"
VERIF_STATUSES = (VERIF_RUNNING, VERIF_PASSED, VERIF_FAILED, VERIF_UNAVAILABLE, VERIF_CANCELLED)

PRIORITIES = ("high", "medium", "low")
COMPLEXITIES = ("small", "medium", "large", "unknown")
UNKNOWN = "unknown"

# Where a piece of information came from.
SOURCE_USER = "user"        # you said it: a request, requirement or answer
SOURCE_PROJECT = "project"  # found in the project index by CODER AI
SOURCE_MODEL = "model"      # proposed by the local model; not confirmed
SOURCE_VERIFICATION = "verification"  # deterministic checks passed (Phase 5.3)
SOURCE_UNKNOWN = "unknown"
SOURCES = (SOURCE_USER, SOURCE_PROJECT, SOURCE_MODEL, SOURCE_VERIFICATION, SOURCE_UNKNOWN)
SOURCE_LABELS = {SOURCE_USER: "from you", SOURCE_PROJECT: "project fact",
                 SOURCE_MODEL: "model proposal, not confirmed", SOURCE_UNKNOWN: "unknown"}

# What CODER AI knows about a file a task mentions. Files are never opened while planning.
FILE_INDEXED = "indexed"    # in the project index
FILE_EXISTS = "exists"      # exists, but is not in the index (ignored or skipped)
FILE_NEW = "new"            # does not exist yet; the plan proposes it
FILE_STATES = (FILE_INDEXED, FILE_EXISTS, FILE_NEW)


class PlanDataError(ValueError):
    """Raised when stored or generated plan data does not match the schema."""


def now() -> str:
    """Return the current UTC time as an ISO 8601 string."""
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def _object(data: Any, name: str, required: tuple[str, ...], optional: tuple[str, ...] = ()) -> dict:
    """Return data as a dict with exactly the allowed keys, raising PlanDataError otherwise."""
    if not isinstance(data, dict):
        raise PlanDataError(f"{name} must be an object")
    unknown = set(data) - set(required) - set(optional)
    if unknown:
        raise PlanDataError(f"{name} has unknown field(s): {', '.join(sorted(map(str, unknown)))}")
    missing = [key for key in required if key not in data]
    if missing:
        raise PlanDataError(f"{name} is missing: {', '.join(missing)}")
    return data


def _text(value: Any, name: str, allow_none: bool = False) -> str | None:
    """Return a string value, raising PlanDataError for anything else."""
    if value is None and allow_none:
        return None
    if not isinstance(value, str):
        raise PlanDataError(f"{name} must be text")
    return value


def _texts(value: Any, name: str) -> tuple[str, ...]:
    """Return a tuple of strings."""
    if not isinstance(value, list | tuple) or not all(isinstance(item, str) for item in value):
        raise PlanDataError(f"{name} must be a list of text")
    return tuple(value)


def _choice(value: Any, name: str, choices: tuple[str, ...]) -> str:
    """Return a value that must be one of choices."""
    if value not in choices:
        raise PlanDataError(f"{name} must be one of {', '.join(choices)}, not {value!r}")
    return value


def _int(value: Any, name: str, allow_none: bool = False) -> int | None:
    """Return a non-negative integer."""
    if value is None and allow_none:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise PlanDataError(f"{name} must be a whole number")
    return value


def _list(value: Any, name: str) -> list:
    """Return a list value."""
    if not isinstance(value, list | tuple):
        raise PlanDataError(f"{name} must be a list")
    return list(value)


@dataclass(frozen=True)
class Item:
    """A requirement, constraint, assumption or fact, with where it came from."""

    text: str
    source: str

    def describe(self) -> str:
        """Return the text with its source."""
        return f"{self.text} ({SOURCE_LABELS[self.source]})"

    @classmethod
    def from_dict(cls, data: Any) -> "Item":
        """Rebuild from stored data."""
        data = _object(data, "item", ("text", "source"))
        return cls(_text(data["text"], "item text"), _choice(data["source"], "item source", SOURCES))


@dataclass(frozen=True)
class FileRef:
    """A project file a task mentions, and what is known about it (it was not opened)."""

    path: str
    state: str

    def describe(self) -> str:
        """Return the path with its state."""
        label = {FILE_INDEXED: "in the project", FILE_EXISTS: "exists, not indexed",
                 FILE_NEW: "new file"}[self.state]
        return f"{self.path} ({label})"

    @classmethod
    def from_dict(cls, data: Any) -> "FileRef":
        """Rebuild from stored data."""
        data = _object(data, "file", ("path", "state"))
        return cls(_text(data["path"], "file path"), _choice(data["state"], "file state", FILE_STATES))


@dataclass(frozen=True)
class Question:
    """Something the plan needs from you; blocking questions prevent approval."""

    number: int
    text: str
    reason: str
    blocking: bool
    answer: str | None = None

    @property
    def open(self) -> bool:
        """Return True if not answered yet."""
        return self.answer is None

    @classmethod
    def from_dict(cls, data: Any) -> "Question":
        """Rebuild from stored data."""
        data = _object(data, "question", ("number", "text", "reason", "blocking"), ("answer",))
        if not isinstance(data["blocking"], bool):
            raise PlanDataError("question blocking must be true or false")
        return cls(_int(data["number"], "question number"), _text(data["text"], "question"),
                   _text(data["reason"], "question reason"), data["blocking"],
                   _text(data.get("answer"), "answer", allow_none=True))


@dataclass(frozen=True)
class TaskFailureRecord:
    """One classified failure on a task (Phase 7.2); no message body."""

    at: str
    category: str
    retryable: bool
    run_id: str

    @classmethod
    def from_dict(cls, data: Any) -> "TaskFailureRecord":
        """Rebuild from stored data."""
        data = _object(data, "failure", ("at", "category", "retryable", "run_id"))
        if not isinstance(data["retryable"], bool):
            raise PlanDataError("failure retryable must be true or false")
        return cls(
            _text(data["at"], "at"),
            _text(data["category"], "category"),
            data["retryable"],
            _text(data["run_id"], "run_id"),
        )


@dataclass(frozen=True)
class TaskRetryState:
    """Automatic retry counters for one task (Phase 7.2)."""

    retries_used: int
    last_failure_category: str | None
    last_failure_at: str | None

    @classmethod
    def from_dict(cls, data: Any) -> "TaskRetryState":
        """Rebuild from stored data."""
        data = _object(data, "retry_state", ("retries_used",), ("last_failure_category",
                                                                 "last_failure_at"))
        return cls(
            _int(data["retries_used"], "retries_used"),
            _text(data.get("last_failure_category"), "last_failure_category", allow_none=True),
            _text(data.get("last_failure_at"), "last_failure_at", allow_none=True),
        )


@dataclass(frozen=True)
class TaskExecution:
    """One tool-driven attempt to carry out a task (Phase 5.2)."""

    run_id: str
    changeset_id: str
    started_at: str
    ended_at: str | None
    status: str
    tool_calls: int
    summary: str

    @classmethod
    def from_dict(cls, data: Any) -> "TaskExecution":
        """Rebuild from stored data."""
        data = _object(data, "execution", ("run_id", "changeset_id", "started_at", "ended_at",
                                           "status", "tool_calls", "summary"))
        return cls(
            _text(data["run_id"], "run_id"),
            _text(data["changeset_id"], "changeset_id"),
            _text(data["started_at"], "started_at"),
            _text(data.get("ended_at"), "ended_at", allow_none=True),
            _choice(data["status"], "execution status", EXEC_STATUSES),
            _int(data["tool_calls"], "tool_calls"),
            _text(data["summary"], "execution summary"),
        )


@dataclass(frozen=True)
class VerificationCheckResult:
    """One allowlisted command run during verification."""

    command_id: str
    exit_code: int | None
    timed_out: bool
    cancelled: bool
    passed: bool

    @classmethod
    def from_dict(cls, data: Any) -> "VerificationCheckResult":
        """Rebuild from stored data."""
        data = _object(data, "verification_check", ("command_id", "exit_code", "timed_out",
                                                     "cancelled", "passed"))
        exit_code = data.get("exit_code")
        if exit_code is not None and (not isinstance(exit_code, int) or isinstance(exit_code, bool)):
            raise PlanDataError("exit_code must be a whole number or null")
        for flag in ("timed_out", "cancelled", "passed"):
            if not isinstance(data[flag], bool):
                raise PlanDataError(f"{flag} must be true or false")
        return cls(
            _text(data["command_id"], "command_id"),
            exit_code,
            data["timed_out"],
            data["cancelled"],
            data["passed"],
        )


@dataclass(frozen=True)
class TaskVerification:
    """Deterministic verification for one task attempt (Phase 5.3)."""

    started_at: str
    ended_at: str | None
    status: str
    checks: tuple[VerificationCheckResult, ...]
    summary: str
    overridden: bool
    override_note: str | None
    for_run_id: str = ""

    @classmethod
    def from_dict(cls, data: Any) -> "TaskVerification":
        """Rebuild from stored data."""
        data = _object(
            data, "verification",
            ("started_at", "ended_at", "status", "checks", "summary", "overridden"),
            ("override_note", "for_run_id"),
        )
        if not isinstance(data["overridden"], bool):
            raise PlanDataError("verification overridden must be true or false")
        return cls(
            _text(data["started_at"], "started_at"),
            _text(data.get("ended_at"), "ended_at", allow_none=True),
            _choice(data["status"], "verification status", VERIF_STATUSES),
            tuple(VerificationCheckResult.from_dict(item) for item in _list(data["checks"], "checks")),
            _text(data["summary"], "verification summary"),
            data["overridden"],
            _text(data.get("override_note"), "override_note", allow_none=True),
            _text(data.get("for_run_id", ""), "for_run_id"),
        )


@dataclass(frozen=True)
class StoredReviewFinding:
    """One AI reviewer finding stored on a task (proposals only)."""

    finding_id: str
    severity: str
    category: str
    title: str
    explanation: str
    file: str | None = None
    line: int | None = None
    evidence: str | None = None
    remediation: str | None = None
    confidence: str | None = None

    @classmethod
    def from_dict(cls, data: Any) -> "StoredReviewFinding":
        """Rebuild from stored data."""
        data = _object(
            data, "ai_finding",
            ("finding_id", "severity", "category", "title", "explanation"),
            ("file", "line", "evidence", "remediation", "confidence"),
        )
        line = data.get("line")
        if line is not None and (not isinstance(line, int) or line < 0):
            raise PlanDataError("ai_finding line must be a non-negative integer or omitted")
        return cls(
            _text(data["finding_id"], "finding_id"),
            _text(data["severity"], "severity"),
            _text(data["category"], "category"),
            _text(data["title"], "title"),
            _text(data["explanation"], "explanation"),
            _text(data.get("file"), "file", allow_none=True),
            line,
            _text(data.get("evidence"), "evidence", allow_none=True),
            _text(data.get("remediation"), "remediation", allow_none=True),
            _text(data.get("confidence"), "confidence", allow_none=True),
        )


@dataclass(frozen=True)
class TaskAiReview:
    """External AI review outcome for one task (Phase 8.1)."""

    started_at: str
    ended_at: str | None
    status: str
    provider_id: str
    findings: tuple[StoredReviewFinding, ...]
    summary: str

    @classmethod
    def from_dict(cls, data: Any) -> "TaskAiReview":
        """Rebuild from stored data."""
        data = _object(
            data, "ai_review",
            ("started_at", "ended_at", "status", "provider_id", "findings", "summary"),
        )
        return cls(
            _text(data["started_at"], "started_at"),
            _text(data.get("ended_at"), "ended_at", allow_none=True),
            _text(data["status"], "status"),
            _text(data["provider_id"], "provider_id"),
            tuple(StoredReviewFinding.from_dict(item) for item in _list(data["findings"], "findings")),
            _text(data["summary"], "summary"),
        )


AI_REVIEW_STATUSES = ("passed", "failed", "refused", "skipped")

SUPERVISOR_RECORD_OUTCOMES = ("accept", "needs_user", "halt", "blocked")


@dataclass(frozen=True)
class TaskSupervisorRecord:
    """Latest supervisor evaluation stored on a task (Phase 8.2)."""

    at: str
    outcome: str
    primary_reason: str
    requires_user: bool
    may_mark_complete: bool

    @classmethod
    def from_dict(cls, data: Any) -> "TaskSupervisorRecord":
        """Rebuild from stored data."""
        data = _object(
            data, "supervisor",
            ("at", "outcome", "primary_reason", "requires_user", "may_mark_complete"),
        )
        if not isinstance(data["requires_user"], bool):
            raise PlanDataError("supervisor requires_user must be true or false")
        if not isinstance(data["may_mark_complete"], bool):
            raise PlanDataError("supervisor may_mark_complete must be true or false")
        return cls(
            _text(data["at"], "at"),
            _text(data["outcome"], "outcome"),
            _text(data["primary_reason"], "primary_reason"),
            data["requires_user"],
            data["may_mark_complete"],
        )


@dataclass(frozen=True)
class Completion:
    """Who marked a task done, when, and their note."""

    at: str
    by: str
    note: str

    @classmethod
    def from_dict(cls, data: Any) -> "Completion":
        """Rebuild from stored data."""
        data = _object(data, "completion", ("at", "by", "note"))
        return cls(_text(data["at"], "completed at"),
                   _choice(data["by"], "completed by", (SOURCE_USER, SOURCE_VERIFICATION)),
                   _text(data["note"], "completion note"))


@dataclass(frozen=True)
class Task:
    """One small, verifiable step of a plan."""

    id: str
    plan_id: str
    title: str
    description: str
    objective: str
    priority: str
    status: str
    depends_on: tuple[str, ...]
    files: tuple[FileRef, ...]
    required_information: tuple[str, ...]
    constraints: tuple[str, ...]
    acceptance_criteria: tuple[str, ...]
    verification: str
    complexity: str
    created_at: str
    updated_at: str
    status_reason: str | None = None
    completion: Completion | None = None
    source: str = SOURCE_MODEL
    revision: int = 1
    execution: TaskExecution | None = None
    verification_record: TaskVerification | None = None
    verification_history: tuple[TaskVerification, ...] = ()
    failure_history: tuple[TaskFailureRecord, ...] = ()
    retry_state: TaskRetryState | None = None
    ai_review: TaskAiReview | None = None
    supervisor: TaskSupervisorRecord | None = None

    @property
    def number(self) -> int:
        """Return the numeric part of the ID, for sorting."""
        return int(self.id[1:])

    @classmethod
    def from_dict(cls, data: Any) -> "Task":
        """Rebuild from stored data, rejecting unknown fields and bad values."""
        names = ("id", "plan_id", "title", "description", "objective", "priority", "status",
                 "depends_on", "files", "required_information", "constraints",
                 "acceptance_criteria", "verification", "complexity", "created_at", "updated_at")
        data = _object(data, "task", names,
                       ("status_reason", "completion", "source", "revision", "execution",
                        "verification_record", "verification_history", "failure_history",
                        "retry_state", "ai_review", "supervisor"))
        task_id = _text(data["id"], "task id")
        if not TASK_ID.match(task_id):
            raise PlanDataError(f"invalid task id {task_id!r}")
        completion = data.get("completion")
        return cls(
            id=task_id, plan_id=_text(data["plan_id"], "plan id"),
            title=_text(data["title"], "title"), description=_text(data["description"], "description"),
            objective=_text(data["objective"], "objective"),
            priority=_choice(data["priority"], "priority", PRIORITIES),
            status=_choice(data["status"], "status", TASK_STATUSES),
            depends_on=_texts(data["depends_on"], "depends_on"),
            files=tuple(FileRef.from_dict(item) for item in _list(data["files"], "files")),
            required_information=_texts(data["required_information"], "required_information"),
            constraints=_texts(data["constraints"], "constraints"),
            acceptance_criteria=_texts(data["acceptance_criteria"], "acceptance_criteria"),
            verification=_text(data["verification"], "verification"),
            complexity=_choice(data["complexity"], "complexity", COMPLEXITIES),
            created_at=_text(data["created_at"], "created_at"),
            updated_at=_text(data["updated_at"], "updated_at"),
            status_reason=_text(data.get("status_reason"), "status_reason", allow_none=True),
            completion=Completion.from_dict(completion) if completion is not None else None,
            source=_choice(data.get("source", SOURCE_MODEL), "task source", SOURCES),
            revision=_int(data.get("revision", 1), "task revision"),
            execution=TaskExecution.from_dict(data["execution"])
            if data.get("execution") is not None else None,
            verification_record=TaskVerification.from_dict(data["verification_record"])
            if data.get("verification_record") is not None else None,
            verification_history=tuple(
                TaskVerification.from_dict(item)
                for item in _list(data.get("verification_history") or [], "verification_history")
            ),
            failure_history=tuple(
                TaskFailureRecord.from_dict(item)
                for item in _list(data.get("failure_history") or [], "failure_history")
            ),
            retry_state=TaskRetryState.from_dict(data["retry_state"])
            if data.get("retry_state") is not None else None,
            ai_review=TaskAiReview.from_dict(data["ai_review"])
            if data.get("ai_review") is not None else None,
            supervisor=TaskSupervisorRecord.from_dict(data["supervisor"])
            if data.get("supervisor") is not None else None,
        )


@dataclass(frozen=True)
class Analysis:
    """What the request asks for, as the plan understands it."""

    goal: str = UNKNOWN
    expected_outcome: str = UNKNOWN
    scope: str = UNKNOWN
    project_facts: tuple[Item, ...] = ()
    risks: tuple[str, ...] = ()
    verification_strategy: str = UNKNOWN

    @classmethod
    def from_dict(cls, data: Any) -> "Analysis":
        """Rebuild from stored data."""
        data = _object(data, "analysis", ("goal", "expected_outcome", "scope", "project_facts",
                                          "risks", "verification_strategy"))
        return cls(_text(data["goal"], "goal"), _text(data["expected_outcome"], "expected_outcome"),
                   _text(data["scope"], "scope"),
                   tuple(Item.from_dict(item) for item in _list(data["project_facts"], "project_facts")),
                   _texts(data["risks"], "risks"),
                   _text(data["verification_strategy"], "verification_strategy"))


@dataclass(frozen=True)
class Event:
    """One entry in a plan's history."""

    at: str
    kind: str
    detail: str
    revision: int

    @classmethod
    def from_dict(cls, data: Any) -> "Event":
        """Rebuild from stored data."""
        data = _object(data, "event", ("at", "kind", "detail", "revision"))
        return cls(_text(data["at"], "event time"), _text(data["kind"], "event kind"),
                   _text(data["detail"], "event detail"), _int(data["revision"], "event revision"))


@dataclass(frozen=True)
class Plan:
    """A development plan: the request, its analysis, tasks, progress and history."""

    id: str
    project_id: str
    request: str
    status: str
    summary: str
    created_at: str
    updated_at: str
    model: str
    revision: int = 1
    analysis: Analysis = field(default_factory=Analysis)
    requirements: tuple[Item, ...] = ()
    constraints: tuple[Item, ...] = ()
    assumptions: tuple[Item, ...] = ()
    questions: tuple[Question, ...] = ()
    tasks: tuple[Task, ...] = ()
    history: tuple[Event, ...] = ()
    approved_revision: int | None = None
    planning_error: str | None = None
    stale: str | None = None

    def task(self, task_id: str) -> Task | None:
        """Return a task by ID (case-insensitive), or None."""
        wanted = task_id.strip().upper()
        return next((task for task in self.tasks if task.id == wanted), None)

    @property
    def open_questions(self) -> tuple[Question, ...]:
        """Return unanswered questions."""
        return tuple(question for question in self.questions if question.open)

    @property
    def blocking_questions(self) -> tuple[Question, ...]:
        """Return unanswered questions that prevent approval."""
        return tuple(question for question in self.open_questions if question.blocking)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible dictionary."""
        return {"schema_version": PLAN_VERSION, **asdict(self)}

    @classmethod
    def from_dict(cls, data: Any) -> "Plan":
        """Rebuild a stored plan, raising PlanDataError on any malformed or unknown field."""
        names = ("schema_version", "id", "project_id", "request", "status", "summary",
                 "created_at", "updated_at", "model", "revision", "analysis", "requirements",
                 "constraints", "assumptions", "questions", "tasks", "history",
                 "approved_revision", "planning_error", "stale")
        data = _object(data, "plan", names)
        if data["schema_version"] != PLAN_VERSION:
            raise PlanDataError(f"unsupported plan schema version {data['schema_version']!r}")
        plan_id = _text(data["id"], "plan id")
        if not PLAN_ID.match(plan_id):
            raise PlanDataError(f"invalid plan id {plan_id!r}")

        def items(key: str) -> tuple[Item, ...]:
            """Return a list of items."""
            return tuple(Item.from_dict(item) for item in _list(data[key], key))

        return cls(
            id=plan_id, project_id=_text(data["project_id"], "project id"),
            request=_text(data["request"], "request"),
            status=_choice(data["status"], "plan status", PLAN_STATUSES),
            summary=_text(data["summary"], "summary"),
            created_at=_text(data["created_at"], "created_at"),
            updated_at=_text(data["updated_at"], "updated_at"),
            model=_text(data["model"], "model"), revision=_int(data["revision"], "revision"),
            analysis=Analysis.from_dict(data["analysis"]),
            requirements=items("requirements"), constraints=items("constraints"),
            assumptions=items("assumptions"),
            questions=tuple(Question.from_dict(item) for item in _list(data["questions"], "questions")),
            tasks=tuple(Task.from_dict(item) for item in _list(data["tasks"], "tasks")),
            history=tuple(Event.from_dict(item) for item in _list(data["history"], "history")),
            approved_revision=_int(data["approved_revision"], "approved_revision", allow_none=True),
            planning_error=_text(data["planning_error"], "planning_error", allow_none=True),
            stale=_text(data["stale"], "stale", allow_none=True),
        )
