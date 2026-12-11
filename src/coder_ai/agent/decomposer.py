"""Turn the model's JSON reply into validated tasks; nothing in it is trusted or executed."""

import json
import re
from dataclasses import dataclass, field
from typing import Any

from coder_ai.agent.schema import (
    COMPLEXITIES,
    FILE_EXISTS,
    FILE_INDEXED,
    FILE_NEW,
    PENDING,
    PRIORITIES,
    SOURCE_MODEL,
    UNKNOWN,
    FileRef,
    Task,
    now,
)
from coder_ai.context.index import ProjectIndex
from coder_ai.context.privacy import redact_secrets
from coder_ai.tools.workspace import Workspace, WorkspaceError

MAX_MODEL_TASKS = 12
MAX_LIST_ITEMS = 8
MAX_FILES_PER_TASK = 8
MAX_TEXT_CHARS = 400
MAX_SHORT_CHARS = 120
MAX_QUESTIONS = 4

TOP_FIELDS = ("summary", "goal", "expected_outcome", "scope", "requirements", "constraints",
              "assumptions", "risks", "questions", "verification_strategy", "tasks")
TASK_FIELDS = ("id", "title", "description", "objective", "priority", "complexity", "depends_on",
               "files", "required_information", "constraints", "acceptance_criteria",
               "verification")
QUESTION_FIELDS = ("question", "reason", "blocking")
_ID_FORMS = re.compile(r"^(?:t|task)?[\s_-]*0*([1-9]\d{0,2})$", re.IGNORECASE)


def _string_list(maximum: int) -> dict[str, Any]:
    """Return a JSON schema for a short list of strings."""
    return {"type": "array", "items": {"type": "string"}, "maxItems": maximum}


# Sent to the provider as the structured output schema. The reply is still validated here.
PLAN_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": list(TOP_FIELDS),
    "properties": {
        "summary": {"type": "string"},
        "goal": {"type": "string"},
        "expected_outcome": {"type": "string"},
        "scope": {"type": "string"},
        "requirements": _string_list(MAX_LIST_ITEMS),
        "constraints": _string_list(MAX_LIST_ITEMS),
        "assumptions": _string_list(MAX_LIST_ITEMS),
        "risks": _string_list(MAX_LIST_ITEMS),
        "questions": {"type": "array", "maxItems": MAX_QUESTIONS, "items": {
            "type": "object", "additionalProperties": False, "required": list(QUESTION_FIELDS),
            "properties": {"question": {"type": "string"}, "reason": {"type": "string"},
                           "blocking": {"type": "boolean"}}}},
        "verification_strategy": {"type": "string"},
        "tasks": {"type": "array", "minItems": 1, "maxItems": MAX_MODEL_TASKS, "items": {
            "type": "object", "additionalProperties": False, "required": list(TASK_FIELDS),
            "properties": {
                "id": {"type": "string"}, "title": {"type": "string"},
                "description": {"type": "string"}, "objective": {"type": "string"},
                "priority": {"type": "string", "enum": list(PRIORITIES)},
                "complexity": {"type": "string", "enum": list(COMPLEXITIES)},
                "depends_on": _string_list(MAX_MODEL_TASKS),
                "files": _string_list(MAX_FILES_PER_TASK),
                "required_information": _string_list(MAX_LIST_ITEMS),
                "constraints": _string_list(MAX_LIST_ITEMS),
                "acceptance_criteria": _string_list(MAX_LIST_ITEMS),
                "verification": {"type": "string"}}}},
    },
}


class ModelOutputError(ValueError):
    """Raised when the model's reply is not a usable plan."""


@dataclass(frozen=True)
class ModelQuestion:
    """A clarification question proposed by the model."""

    text: str
    reason: str
    blocking: bool


@dataclass(frozen=True)
class ModelTask:
    """A task as proposed by the model, cleaned but not yet checked against the project."""

    id: str
    title: str
    description: str
    objective: str
    priority: str
    complexity: str
    depends_on: tuple[str, ...]
    files: tuple[str, ...]
    required_information: tuple[str, ...]
    constraints: tuple[str, ...]
    acceptance_criteria: tuple[str, ...]
    verification: str


@dataclass(frozen=True)
class ModelPlan:
    """The model's proposal: analysis, questions and tasks. Every value is a proposal."""

    summary: str
    goal: str
    expected_outcome: str
    scope: str
    requirements: tuple[str, ...]
    constraints: tuple[str, ...]
    assumptions: tuple[str, ...]
    risks: tuple[str, ...]
    questions: tuple[ModelQuestion, ...]
    verification_strategy: str
    tasks: tuple[ModelTask, ...]
    notes: tuple[str, ...] = field(default=())


def clean_text(value: str, limit: int = MAX_TEXT_CHARS) -> str:
    """Return text with secrets redacted, whitespace collapsed and length bounded."""
    text = " ".join(redact_secrets(value).split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def normalize_task_id(value: str) -> str:
    """Return T<n> for IDs like 'T1', 't01', 'task-1' or '1'; raise ModelOutputError otherwise."""
    match = _ID_FORMS.match(value.strip()) if isinstance(value, str) else None
    if not match:
        raise ModelOutputError(f"task id {value!r} is not like T1, T2, ...")
    return f"T{int(match.group(1))}"


class _Reader:
    """Read one JSON object strictly, collecting notes about anything shortened."""

    def __init__(self) -> None:
        """Start with no notes."""
        self.notes: list[str] = []

    def keys(self, data: Any, name: str, allowed: tuple[str, ...]) -> dict[str, Any]:
        """Return data as an object, rejecting unknown fields."""
        if not isinstance(data, dict):
            raise ModelOutputError(f"{name} is not a JSON object")
        unknown = sorted(set(data) - set(allowed))
        if unknown:
            raise ModelOutputError(f"{name} has unknown field(s): {', '.join(map(str, unknown))}")
        return data

    def text(self, data: dict, key: str, name: str, limit: int = MAX_TEXT_CHARS) -> str:
        """Return a cleaned string; missing or empty becomes 'unknown'."""
        value = data.get(key, "")
        if value is None:
            value = ""
        if not isinstance(value, str):
            raise ModelOutputError(f"{name} {key} is not text")
        cleaned = clean_text(value, limit)
        if len(" ".join(value.split())) > limit:
            self.notes.append(f"{name} {key} was shortened")
        return cleaned or UNKNOWN

    def texts(self, data: dict, key: str, name: str, maximum: int = MAX_LIST_ITEMS) -> tuple[str, ...]:
        """Return a cleaned list of non-empty strings."""
        values = data.get(key, [])
        if values is None:
            values = []
        if isinstance(values, str):
            values = [values]
        if not isinstance(values, list) or not all(isinstance(item, str) for item in values):
            raise ModelOutputError(f"{name} {key} is not a list of text")
        cleaned = [clean_text(item) for item in values if item.strip()]
        if len(cleaned) > maximum:
            self.notes.append(f"{name} {key}: kept the first {maximum} of {len(cleaned)}")
        return tuple(dict.fromkeys(cleaned[:maximum]))

    def choice(self, data: dict, key: str, name: str, choices: tuple[str, ...], default: str) -> str:
        """Return a value from choices; missing means default, anything else is an error."""
        value = data.get(key) or default
        value = value.strip().lower() if isinstance(value, str) else value
        if value not in choices:
            raise ModelOutputError(f"{name} {key} {value!r} is not one of {', '.join(choices)}")
        return value


def parse_model_plan(reply: str) -> ModelPlan:
    """Parse and check the model's reply; raise ModelOutputError if it is not a usable plan."""
    text = reply.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", text)
    if not text:
        raise ModelOutputError("the reply was empty")
    try:
        data = json.loads(text)
    except ValueError as error:
        raise ModelOutputError(f"the reply was not complete JSON (it may have been cut off): "
                               f"{error}") from error
    reader = _Reader()
    data = reader.keys(data, "plan", TOP_FIELDS)
    tasks_data = data.get("tasks")
    if not isinstance(tasks_data, list) or not tasks_data:
        raise ModelOutputError("the plan has no tasks")
    if len(tasks_data) > MAX_MODEL_TASKS:
        raise ModelOutputError(f"the plan has {len(tasks_data)} tasks; at most {MAX_MODEL_TASKS} "
                               "are allowed")
    tasks = []
    for position, item in enumerate(tasks_data, 1):
        name = f"task {position}"
        item = reader.keys(item, name, TASK_FIELDS)
        tasks.append(ModelTask(
            id=normalize_task_id(item.get("id", str(position))),
            title=reader.text(item, "title", name, MAX_SHORT_CHARS),
            description=reader.text(item, "description", name),
            objective=reader.text(item, "objective", name),
            priority=reader.choice(item, "priority", name, PRIORITIES, "medium"),
            complexity=reader.choice(item, "complexity", name, COMPLEXITIES, UNKNOWN),
            depends_on=tuple(normalize_task_id(dep) for dep in reader.texts(
                item, "depends_on", name, MAX_MODEL_TASKS)),
            files=reader.texts(item, "files", name, MAX_FILES_PER_TASK),
            required_information=reader.texts(item, "required_information", name),
            constraints=reader.texts(item, "constraints", name),
            acceptance_criteria=reader.texts(item, "acceptance_criteria", name),
            verification=reader.text(item, "verification", name),
        ))
    questions = []
    raw_questions = data.get("questions") or []
    if not isinstance(raw_questions, list):
        raise ModelOutputError("questions is not a list")
    for position, item in enumerate(raw_questions[:MAX_QUESTIONS], 1):
        item = reader.keys(item, f"question {position}", QUESTION_FIELDS)
        blocking = item.get("blocking", False)
        if not isinstance(blocking, bool):
            raise ModelOutputError(f"question {position} blocking is not true or false")
        question = reader.text(item, "question", f"question {position}")
        if question != UNKNOWN:
            questions.append(ModelQuestion(question, reader.text(item, "reason", f"question {position}"),
                                           blocking))
    return ModelPlan(
        summary=reader.text(data, "summary", "plan", MAX_SHORT_CHARS * 2),
        goal=reader.text(data, "goal", "plan"),
        expected_outcome=reader.text(data, "expected_outcome", "plan"),
        scope=reader.text(data, "scope", "plan"),
        requirements=reader.texts(data, "requirements", "plan"),
        constraints=reader.texts(data, "constraints", "plan"),
        assumptions=reader.texts(data, "assumptions", "plan"),
        risks=reader.texts(data, "risks", "plan"),
        questions=tuple(questions),
        verification_strategy=reader.text(data, "verification_strategy", "plan"),
        tasks=tuple(tasks), notes=tuple(reader.notes),
    )


def check_file(path: str, workspace: Workspace | None, index: ProjectIndex | None) -> FileRef | str:
    """Return a FileRef for a proposed path, or a reason it was dropped.

    The path is checked against the workspace boundary and the index; the file is not opened.
    """
    candidate = path.strip().strip("`'\"").removeprefix("./")
    if workspace is None:
        return f"{candidate}: no project folder, so the path could not be checked"
    if not candidate or "\x00" in candidate:
        return f"{candidate!r}: not a file path"
    try:
        resolved = workspace.resolve(candidate)
    except WorkspaceError as error:
        return f"{candidate}: {error}"
    if resolved == workspace.root:
        return f"{candidate}: the project folder itself is not a file"
    if workspace.is_sensitive(resolved):
        return f"{candidate}: secret-looking files are never part of a plan"
    relative = workspace.relative(resolved)
    if index is not None and relative in index.entries:
        return FileRef(relative, FILE_INDEXED)
    if resolved.exists() or resolved.is_symlink():
        if resolved.is_dir():
            return FileRef(relative.rstrip("/") + "/", FILE_EXISTS)
        return FileRef(relative, FILE_EXISTS)
    return FileRef(relative, FILE_NEW)


def build_task(proposal: ModelTask, task_id: str, plan_id: str, depends_on: tuple[str, ...],
               workspace: Workspace | None, index: ProjectIndex | None,
               revision: int) -> tuple[Task, list[str]]:
    """Return a pending Task for a proposal, with notes about any files that were dropped."""
    files, notes = [], []
    for path in proposal.files:
        checked = check_file(path, workspace, index)
        if isinstance(checked, FileRef):
            if checked not in files:
                files.append(checked)
        else:
            notes.append(f"{task_id}: dropped file {checked}")
    stamp = now()
    task = Task(
        id=task_id, plan_id=plan_id, title=proposal.title, description=proposal.description,
        objective=proposal.objective, priority=proposal.priority, status=PENDING,
        depends_on=tuple(dict.fromkeys(depends_on)), files=tuple(files),
        required_information=proposal.required_information, constraints=proposal.constraints,
        acceptance_criteria=proposal.acceptance_criteria, verification=proposal.verification,
        complexity=proposal.complexity, created_at=stamp, updated_at=stamp,
        source=SOURCE_MODEL, revision=revision)
    return task, notes


def build_tasks(plan: ModelPlan, plan_id: str, workspace: Workspace | None,
                index: ProjectIndex | None, revision: int = 1) -> tuple[tuple[Task, ...], list[str]]:
    """Return pending tasks for a new plan; duplicate model IDs are an error."""
    ids = [task.id for task in plan.tasks]
    duplicates = sorted({task_id for task_id in ids if ids.count(task_id) > 1})
    if duplicates:
        raise ModelOutputError(f"task id(s) used more than once: {', '.join(duplicates)}")
    tasks, notes = [], []
    for proposal in plan.tasks:
        task, task_notes = build_task(proposal, proposal.id, plan_id, proposal.depends_on,
                                      workspace, index, revision)
        tasks.append(task)
        notes += task_notes
    return tuple(tasks), notes

