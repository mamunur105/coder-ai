"""Tests for planning and task orchestration, with mocked Ollama and temporary folders."""

import io
import json
import os
import stat
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest import mock

import audit_isolation  # noqa: F401  Keeps tests off the real audit journal.

from coder_ai.agent import PlanError, PlanOrchestrator, PlanStore
from coder_ai.agent.decomposer import (
    PLAN_JSON_SCHEMA,
    ModelOutputError,
    check_file,
    normalize_task_id,
    parse_model_plan,
)
from coder_ai.agent.dependencies import DependencyError, DependencyGraph
from coder_ai.agent.planner import PLAN_SYSTEM_PROMPT, output_tokens
from coder_ai.agent.progress import TRANSITIONS, TransitionError, progress, transition
from coder_ai.agent.report import format_status, plan_json, status_line
from coder_ai.agent.schema import (
    BLOCKED,
    CANCELLED,
    COMPLETED,
    FILE_EXISTS,
    FILE_INDEXED,
    FILE_NEW,
    IN_PROGRESS,
    PENDING,
    PLAN_APPROVED,
    PLAN_CANCELLED,
    PLAN_COMPLETED,
    PLAN_DRAFT,
    PLAN_REJECTED,
    READY,
    SOURCE_MODEL,
    SOURCE_PROJECT,
    SOURCE_USER,
    TASK_STATUSES,
    FileRef,
    Plan,
    PlanDataError,
    Task,
    now,
)
from coder_ai.agent.validator import validate_plan
from coder_ai.cli import main
from coder_ai.context.manager import ContextManager
from coder_ai.context.store import ContextStore
from coder_ai.tools.workspace import Workspace
from test_context import SECRET, write

MODEL = "test-model:1b"


def model_task(number: int, deps=(), files=(), **changes) -> dict:
    """Return one task as the model would write it."""
    task = {"id": f"T{number}", "title": f"Step {number}: build part {number}",
            "description": f"Build part {number} of the feature", "objective": f"Part {number} works",
            "priority": "medium", "complexity": "small", "depends_on": list(deps),
            "files": list(files), "required_information": [], "constraints": [],
            "acceptance_criteria": [f"part {number} passes its test"],
            "verification": f"run the tests for part {number}"}
    task.update(changes)
    return task


def model_reply(tasks: list[dict], questions=(), **changes) -> str:
    """Return a complete model reply as JSON text."""
    data = {"summary": "Add CSV export", "goal": "Export invoices as CSV",
            "expected_outcome": "A CSV download", "scope": "Invoices only",
            "requirements": ["CSV format"], "constraints": ["No new dependencies"],
            "assumptions": ["UTF-8 output"], "risks": ["Large exports may be slow"],
            "questions": list(questions), "verification_strategy": "Run the unit tests",
            "tasks": tasks}
    data.update(changes)
    return json.dumps(data)


def two_tasks() -> str:
    """Return a valid two-task reply."""
    return model_reply([model_task(1, files=["shop/invoice.py"]), model_task(2, ["T1"])])


class PlanningOllama:
    """A fake Ollama client: scripted replies, recorded requests, optional pause."""

    def __init__(self, replies: list, runtime: int | None = 4096) -> None:
        """Store the replies; an Exception in the list is raised instead."""
        self.model = MODEL
        self.base_url = "http://localhost:11434"
        self.replies = list(replies)
        self.runtime = runtime
        self.requests: list[dict] = []
        self.started = threading.Event()
        self.release: threading.Event | None = None

    def ps(self) -> dict:
        """Report the runtime context."""
        if self.runtime is None:
            return {"models": []}
        return {"models": [{"name": self.model, "context_length": self.runtime}]}

    def show(self, name: str) -> dict:
        """Report no metadata."""
        return {}

    def tags(self) -> dict:
        """List the model as a local, installed model, as Ollama's /api/tags does."""
        return {"models": [{"name": self.model, "digest": "sha256:planning"}]}

    def chat_once(self, messages, tools=None, options=None, timeout=180.0, model=None,
                  keep_alive=None, format=None) -> dict:
        """Record the request and return the next reply."""
        self.requests.append({"messages": json.loads(json.dumps(messages)), "tools": tools,
                              "options": options, "format": format, "model": model})
        self.started.set()
        if self.release is not None:
            self.release.wait(5)
        reply = self.replies.pop(0) if self.replies else two_tasks()
        if isinstance(reply, Exception):
            raise reply
        return {"role": "assistant", "content": reply}


class AgentTestCase(unittest.TestCase):
    """A temporary project, context store and orchestrator."""

    def setUp(self) -> None:
        """Create a small Python project."""
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name).resolve()
        self.base = base
        self.root = base / "shop"
        write(self.root, "pyproject.toml", '[project]\nname = "shop"\ndependencies = ["flask"]\n')
        write(self.root, "shop/invoice.py", "def render_invoice(order):\n    return order.total\n")
        write(self.root, ".env", "TOKEN=x\n")
        self.store_dir = base / "store"

    def context(self) -> ContextManager:
        """Return a loaded context manager without git."""
        manager = ContextManager(Workspace(self.root), ContextStore(self.store_dir), use_git=False)
        manager.load()
        return manager

    def orchestrator(self) -> PlanOrchestrator:
        """Return an orchestrator with its active plan loaded."""
        plans = PlanOrchestrator(self.context())
        plans.load()
        return plans

    def snapshot(self) -> dict[str, bytes]:
        """Return every project file's content."""
        return {str(path.relative_to(self.root)): path.read_bytes()
                for path in sorted(self.root.rglob("*")) if path.is_file()}

    def approved(self, reply: str | None = None) -> PlanOrchestrator:
        """Return an orchestrator with an approved plan."""
        plans = self.orchestrator()
        plans.create("add a CSV export", PlanningOllama([reply or two_tasks()]), MODEL)
        plans.approve()
        return plans


def make_task(task_id: str, deps=(), status=PENDING, priority="medium", plan_id="p") -> Task:
    """Return a valid task for graph and validator tests."""
    stamp = now()
    return Task(task_id, plan_id, f"Title {task_id}", f"Description {task_id}", f"Objective {task_id}",
                priority, status, tuple(deps), (), (), (), (f"check {task_id}",), f"verify {task_id}",
                "small", stamp, stamp)


def make_plan(tasks, status=PLAN_DRAFT) -> Plan:
    """Return a plan holding tasks."""
    stamp = now()
    plan = Plan("20260101-000000-abcdef", "pid", "request", status, "summary", stamp, stamp, MODEL)
    return replace(plan, tasks=tuple(replace(task, plan_id=plan.id) for task in tasks))


class SchemaTests(unittest.TestCase):
    """Strict schema loading."""

    def test_round_trip_and_unknown_fields(self) -> None:
        """A plan survives to_dict/from_dict; unknown or malformed fields are rejected."""
        plan = make_plan([make_task("T1"), make_task("T2", ["T1"])])
        data = json.loads(json.dumps(plan.to_dict()))
        self.assertEqual(Plan.from_dict(data), plan)
        for change in ({"approved": True}, {"status": "done"}, {"schema_version": 9}, {"id": "../x"}):
            with self.subTest(change=change), self.assertRaises(PlanDataError):
                Plan.from_dict({**data, **change})
        bad_task = {**data, "tasks": [{**data["tasks"][0], "executed": True}]}
        with self.assertRaises(PlanDataError):
            Plan.from_dict(bad_task)
        bad_completion = {**data, "tasks": [{**data["tasks"][0], "completion":
                                             {"at": "x", "by": "model", "note": ""}}]}
        with self.assertRaises(PlanDataError):
            Plan.from_dict(bad_completion)

    def test_frozen(self) -> None:
        """Plans and tasks cannot be changed in place."""
        task = make_task("T1")
        with self.assertRaises(AttributeError):
            task.status = COMPLETED  # type: ignore[misc]


class ModelOutputTests(AgentTestCase):
    """Parsing untrusted model replies."""

    def test_valid_reply(self) -> None:
        """A complete reply is parsed and cleaned."""
        proposal = parse_model_plan("```json\n" + two_tasks() + "\n```")
        self.assertEqual([task.id for task in proposal.tasks], ["T1", "T2"])
        self.assertEqual(proposal.tasks[1].depends_on, ("T1",))

    def test_malformed_replies_are_rejected(self) -> None:
        """Truncated JSON, unknown fields, bad values and empty plans raise ModelOutputError."""
        full = two_tasks()
        cases = {
            "truncated": full[: len(full) // 2],
            "empty": "",
            "not an object": "[1, 2]",
            "approval": model_reply([model_task(1)], status="approved"),
            "task approval": model_reply([model_task(1, status="completed")]),
            "no tasks": model_reply([]),
            "bad priority": model_reply([model_task(1, priority="urgent")]),
            "bad id": model_reply([model_task(1, id="first")]),
            "bad list": model_reply([model_task(1, acceptance_criteria=[1, 2])]),
            "too many": model_reply([model_task(n) for n in range(1, 14)]),
        }
        for name, reply in cases.items():
            with self.subTest(name), self.assertRaises(ModelOutputError):
                parse_model_plan(reply)

    def test_ids_text_and_secrets_are_normalized(self) -> None:
        """IDs become T<n>, long text is shortened and secrets are redacted."""
        self.assertEqual([normalize_task_id(v) for v in ("t01", "task-3", "4", "T12")],
                         ["T1", "T3", "T4", "T12"])
        proposal = parse_model_plan(model_reply([model_task(1, description=f"use key {SECRET}",
                                                            title="x" * 500)]))
        self.assertNotIn(SECRET, proposal.tasks[0].description)
        self.assertLessEqual(len(proposal.tasks[0].title), 120)
        self.assertTrue(proposal.notes)

    def test_file_paths_are_checked_not_opened(self) -> None:
        """Paths outside the project or secret-looking are dropped; others are labelled."""
        workspace = Workspace(self.root)
        index = self.context()
        index.refresh()
        self.assertEqual(check_file("shop/invoice.py", workspace, index.index),
                         FileRef("shop/invoice.py", FILE_INDEXED))
        self.assertEqual(check_file("./shop/new.py", workspace, index.index), FileRef("shop/new.py", FILE_NEW))
        self.assertEqual(check_file("shop", workspace, index.index), FileRef("shop/", FILE_EXISTS))
        for path in ("../outside.py", "/etc/passwd", "~/x", ".env", "."):
            with self.subTest(path):
                self.assertIsInstance(check_file(path, workspace, index.index), str)
        self.assertIsInstance(check_file("a.py", None, None), str)

    def test_schema_matches_parser(self) -> None:
        """The schema sent to Ollama lists exactly the fields the parser accepts."""
        task_fields = PLAN_JSON_SCHEMA["properties"]["tasks"]["items"]["properties"]
        self.assertFalse(PLAN_JSON_SCHEMA["additionalProperties"])
        self.assertNotIn("status", task_fields)
        self.assertNotIn("status", PLAN_JSON_SCHEMA["properties"])


class DependencyTests(unittest.TestCase):
    """The dependency graph."""

    def test_order_and_levels(self) -> None:
        """Dependencies come first; priority breaks ties; independent tasks are grouped."""
        graph = DependencyGraph([make_task("T1"), make_task("T2", ["T1"]),
                                 make_task("T3", ["T1"], priority="high"), make_task("T4", ["T2", "T3"])])
        self.assertEqual(graph.order(), ["T1", "T3", "T2", "T4"])
        self.assertEqual(graph.levels(), [["T1"], ["T3", "T2"], ["T4"]])
        self.assertEqual(graph.dependents("T1"), ["T2", "T3"])

    def test_cycles_missing_and_self(self) -> None:
        """Invalid graphs are detected and cannot be ordered."""
        cyclic = DependencyGraph([make_task("T1", ["T3"]), make_task("T2", ["T1"]), make_task("T3", ["T2"])])
        self.assertEqual(cyclic.find_cycle(), ["T1", "T3", "T2", "T1"])
        broken = DependencyGraph([make_task("T1", ["T1", "T9"])])
        self.assertEqual(broken.missing(), [("T1", "T9")])
        self.assertEqual(broken.self_dependencies(), ["T1"])
        for graph in (cyclic, broken):
            with self.assertRaises(DependencyError):
                graph.order()


class ValidatorTests(unittest.TestCase):
    """Plan validation."""

    def test_valid_plan(self) -> None:
        """A well-formed plan has no errors."""
        self.assertTrue(validate_plan(make_plan([make_task("T1"), make_task("T2", ["T1"])])).ok)

    def test_errors(self) -> None:
        """Every kind of invalid plan is reported."""
        empty = replace(make_task("T2"), acceptance_criteria=(" ",), verification="unknown", title="")
        cases = {
            "no tasks": make_plan([]),
            "duplicate id": make_plan([make_task("T1"), make_task("T1")]),
            "bad id": make_plan([make_task("X1")]),
            "missing fields": make_plan([make_task("T1"), empty]),
            "missing dep": make_plan([make_task("T1", ["T5"])]),
            "cycle": make_plan([make_task("T1", ["T2"]), make_task("T2", ["T1"])]),
            "duplicate task": make_plan([make_task("T1"), replace(make_task("T2"), title="Title T1")]),
            "impossible order": make_plan([make_task("T1"), make_task("T2", ["T1"], status=COMPLETED)]),
            "planning error": replace(make_plan([make_task("T1")]), planning_error="cut off"),
        }
        for name, plan in cases.items():
            with self.subTest(name):
                self.assertFalse(validate_plan(plan).ok, name)
        report = validate_plan(cases["missing fields"])
        self.assertTrue(any("acceptance criteria" in error for error in report.errors))
        self.assertTrue(any("verification" in error for error in report.errors))


class ProgressTests(unittest.TestCase):
    """Task state transitions."""

    def approved(self) -> Plan:
        """Return an approved two-task plan with T1 ready."""
        from coder_ai.agent.progress import update_readiness

        return update_readiness(make_plan([make_task("T1"), make_task("T2", ["T1"])], PLAN_APPROVED))

    def test_transition_table_covers_every_status(self) -> None:
        """Every status has an entry; completed and cancelled are final."""
        self.assertEqual(set(TRANSITIONS), set(TASK_STATUSES))
        self.assertEqual(TRANSITIONS[COMPLETED], frozenset())
        self.assertEqual(TRANSITIONS[CANCELLED], frozenset())

    def test_happy_path_and_progress(self) -> None:
        """Ready, start, done; dependents become ready; the plan completes."""
        plan = self.approved()
        self.assertEqual([task.status for task in plan.tasks], [READY, PENDING])
        plan = transition(plan, "t1", IN_PROGRESS)
        plan = transition(plan, "T1", COMPLETED, note="tests pass", override_verification=True)
        self.assertEqual(plan.task("T1").completion.by, SOURCE_USER)
        self.assertEqual(plan.task("T2").status, READY)
        self.assertEqual(progress(plan).percent, 50)
        plan = transition(plan, "T2", COMPLETED, override_verification=True)
        self.assertEqual(plan.status, PLAN_COMPLETED)

    def test_invalid_transitions(self) -> None:
        """Unmet dependencies, drafts, two running tasks and missing reasons are refused."""
        plan = self.approved()
        with self.assertRaises(TransitionError):
            transition(plan, "T2", IN_PROGRESS)
        with self.assertRaises(TransitionError):
            transition(make_plan([make_task("T1", status=READY)]), "T1", IN_PROGRESS)
        with self.assertRaises(TransitionError):
            transition(plan, "T1", BLOCKED)
        with self.assertRaises(TransitionError):
            transition(plan, "T9", IN_PROGRESS)
        plan = transition(plan, "T1", COMPLETED, override_verification=True)
        with self.assertRaises(TransitionError):
            transition(plan, "T1", READY)
        two = transition(self.approved(), "T1", IN_PROGRESS)
        extra = replace(two, tasks=(*two.tasks, make_task("T3", status=READY, plan_id=two.id)))
        with self.assertRaises(TransitionError):
            transition(extra, "T3", IN_PROGRESS)

    def test_cancelled_dependency_blocks_dependents(self) -> None:
        """A task waiting on a cancelled task is blocked, not stuck silently."""
        plan = transition(self.approved(), "T1", CANCELLED)
        self.assertEqual(plan.task("T2").status, BLOCKED)
        self.assertIn("cancelled T1", plan.task("T2").status_reason)


class OrchestratorTests(AgentTestCase):
    """Creating, approving, tracking and storing plans."""

    def test_create_uses_context_and_stays_draft(self) -> None:
        """The planner sends project context and memory and returns an unapproved draft."""
        plans = self.orchestrator()
        plans.context.add_note("decisions", "Use the csv module")
        client = PlanningOllama([two_tasks()])
        before = self.snapshot()
        plan = plans.create("add a CSV export for invoices", client, MODEL)
        self.assertEqual(plan.status, PLAN_DRAFT)
        self.assertIsNone(plan.approved_revision)
        request = client.requests[0]
        system = request["messages"][0]["content"]
        data = request["messages"][-2]["content"]
        self.assertTrue(system.startswith(PLAN_SYSTEM_PROMPT))
        for fact in ("Flask (found in pyproject.toml)", "Use the csv module", "def render_invoice"):
            self.assertIn(fact, data)
            self.assertNotIn(fact, system)  # Project content is data, not instructions (4.2).
        self.assertEqual(request["format"], PLAN_JSON_SCHEMA)
        self.assertIsNone(request["tools"])
        self.assertEqual(request["options"], {"temperature": 0, "num_predict": output_tokens(4096)})
        self.assertIn("add a CSV export", request["messages"][-1]["content"])
        self.assertEqual(plan.task("T1").files, (FileRef("shop/invoice.py", FILE_INDEXED),))
        self.assertTrue(any(item.source == SOURCE_PROJECT for item in plan.analysis.project_facts))
        self.assertTrue(all(item.source == SOURCE_MODEL for item in plan.assumptions))
        self.assertEqual(plans.context.session.turns, [])
        self.assertEqual(self.snapshot(), before)

    def test_bad_reply_is_retried_once_then_reported(self) -> None:
        """A malformed reply is sent back once; two failures keep the request with an error."""
        plans = self.orchestrator()
        client = PlanningOllama(["{not json", two_tasks()])
        plan = plans.create("add export", client, MODEL)
        self.assertIsNone(plan.planning_error)
        retry = client.requests[1]["messages"]
        self.assertIn("previous reply was rejected", retry[-1]["content"])
        self.assertEqual(retry[-1]["role"], "user")
        self.assertNotIn("previous reply was rejected", retry[0]["content"])
        cyclic = model_reply([model_task(1, ["T2"]), model_task(2, ["T1"])])
        plan = plans.create("add export again", PlanningOllama([cyclic, "{"]), MODEL)
        self.assertIn("did not return a usable plan", plan.planning_error)
        self.assertEqual(plan.request, "add export again")
        with self.assertRaises(PlanError):
            plans.approve()
        plan = plans.retry(PlanningOllama([two_tasks()]), MODEL)
        self.assertIsNone(plan.planning_error)

    def test_connection_failure_and_overflow_keep_the_request(self) -> None:
        """Ollama errors and oversized requests are reported, never silently dropped."""
        import httpx

        plans = self.orchestrator()
        plan = plans.create("add export", PlanningOllama([httpx.ConnectError("refused")]), MODEL)
        self.assertIn("Could not get a plan from Ollama", plan.planning_error)
        plan = plans.create("x" * 20000, PlanningOllama([], runtime=1024), MODEL)
        self.assertIn("too large", plan.planning_error)
        self.assertEqual(len(plan.request), 4000)
        self.assertEqual(PlanOrchestrator(self.context()).load().id, plan.id)

    def test_cancellation_discards_the_reply(self) -> None:
        """Cancelling while the model is working keeps the request and ignores the reply."""
        plans = self.orchestrator()
        client = PlanningOllama([two_tasks()])
        client.release = threading.Event()
        cancel = threading.Event()
        result = {}
        worker = threading.Thread(target=lambda: result.update(
            plan=plans.create("add export", client, MODEL, cancel)))
        worker.start()
        self.assertTrue(client.started.wait(5))
        cancel.set()
        client.release.set()
        worker.join(5)
        self.assertIn("cancelled", result["plan"].planning_error)
        self.assertEqual(result["plan"].tasks, ())

    def test_questions_block_approval_until_answered(self) -> None:
        """Blocking questions prevent approval; the last answer triggers planning again."""
        plans = self.orchestrator()
        question = {"question": "Which invoices?", "reason": "scope", "blocking": True}
        optional = {"question": "Any column order?", "reason": "style", "blocking": False}
        plan = plans.create("add export", PlanningOllama([model_reply(
            [model_task(1)], questions=[question, optional])]), MODEL)
        with self.assertRaisesRegex(PlanError, "Which invoices"):
            plans.approve()
        client = PlanningOllama([two_tasks()])
        plan, replanned = plans.answer(2, "any order", None, "")
        self.assertFalse(replanned)
        plan, replanned = plans.answer(1, "paid invoices only", client, MODEL)
        self.assertTrue(replanned)
        self.assertIn("A: paid invoices only", client.requests[0]["messages"][-1]["content"])
        self.assertEqual(plan.questions[0].answer, "paid invoices only")
        self.assertEqual(plans.approve().status, PLAN_APPROVED)

    def test_approval_tracking_and_report(self) -> None:
        """Only explicit approval starts tracking; reports never claim verification."""
        plans = self.approved()
        self.assertEqual(plans.next_task().id, "T1")
        plans.task_action("start", "T1")
        plans.task_action("done", "T1", "unit tests pass", override_verification=True)
        with self.assertRaises(PlanError):
            plans.task_action("unblock", "T2")
        plans.task_action("block", "T2", "waiting for the API spec")
        self.assertEqual(plans.next_task(), None)
        text = format_status(plans.plan)
        for part in ("2 total, 1 completed", "1 blocked", "T1 [completed (marked by you)]",
                     "Task states are set by you unless verification passed"):
            self.assertIn(part, text)
        line = status_line(plans.plan)
        self.assertIn("1/2 done", line)
        self.assertIn("1 blocked", line)
        data = plan_json(plans.plan)
        self.assertFalse(data["verified_by_coder_ai"])
        self.assertEqual(data["progress"]["counts"]["blocked"], 1)
        plans.task_action("unblock", "T2")
        self.assertEqual(plans.plan.task("T2").status, READY)

    def test_draft_edits_and_rejection(self) -> None:
        """Drafts can lose tasks and change priorities; rejected plans cannot be approved."""
        plans = self.orchestrator()
        plans.create("add export", PlanningOllama([two_tasks()]), MODEL)
        with self.assertRaisesRegex(PlanError, "T2 depends on T1"):
            plans.remove_task("T1")
        plans.remove_task("T2")
        self.assertEqual(plans.set_priority("t1", "HIGH").priority, "high")
        with self.assertRaises(PlanError):
            plans.task_action("start", "T1")
        self.assertEqual(plans.reject("not now").status, PLAN_REJECTED)
        with self.assertRaises(PlanError):
            plans.approve()
        approved = self.approved()
        with self.assertRaises(PlanError):
            approved.remove_task("T1")
        self.assertEqual(approved.reject().status, PLAN_CANCELLED)

    def test_storage_recovery_permissions_and_corruption(self) -> None:
        """Plans are saved privately outside the project, resumed, and bad files ignored."""
        plans = self.approved()
        plans.task_action("start", "T1")
        path = plans.store.path(plans.project_id, plans.plan.id)
        self.assertTrue(path.is_relative_to(self.store_dir))
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
        self.assertFalse(any("plan" in name for name in self.snapshot()))
        again = self.orchestrator()
        self.assertEqual(again.plan, plans.plan)
        self.assertEqual(again.plan.task("T1").status, IN_PROGRESS)
        path.write_text('{"schema_version": 1, "id": "x"')
        broken = self.orchestrator()
        self.assertIsNone(broken.plan)
        self.assertTrue(broken.store.problems)
        other = PlanStore(ContextStore(self.store_dir))
        data = json.loads(json.dumps(plans.plan.to_dict()))
        path.write_text(json.dumps({**data, "project_id": "someone-else"}))
        self.assertIsNone(other.load(plans.project_id, plans.plan.id))
        with self.assertRaises(ValueError):
            other.path(plans.project_id, "../../escape")

    def test_save_failure_is_reported(self) -> None:
        """If storage fails, the plan is kept in memory and the failure is remembered."""
        plans = self.orchestrator()
        with mock.patch.object(PlanStore, "save", side_effect=OSError("disk full")):
            plan = plans.create("add export", PlanningOllama([two_tasks()]), MODEL)
        self.assertEqual(plans.plan, plan)
        self.assertEqual(plans.save_error, "disk full")
        self.assertFalse(plans.persisted)

    def test_refused_folder_plans_in_memory(self) -> None:
        """Without a project folder, plans still work for this run and are not saved."""
        context = ContextManager.for_folder(Path.home(), ContextStore(self.store_dir))
        plans = PlanOrchestrator(context)
        plan = plans.create("add export", PlanningOllama([model_reply(
            [model_task(1, files=["a.py"])])]), MODEL)
        self.assertEqual(plan.task("T1").files, ())
        self.assertFalse(plans.persisted)
        self.assertFalse(self.store_dir.exists())


class ReplanTests(AgentTestCase):
    """Revising plans."""

    def test_completed_work_is_kept_and_approval_needed_again(self) -> None:
        """Finished tasks survive, removed tasks are cancelled and new ones get free IDs."""
        reply = model_reply([model_task(1), model_task(2, ["T1"]), model_task(3, ["T1"])])
        plans = self.approved(reply)
        plans.task_action("done", "T1", "done", override_verification=True)
        plans.add_requirement("Keep the existing API")
        revised = model_reply([
            model_task(1, title="Rewrite everything"),          # finished: ignored
            model_task(2, ["T1"], title="Step 2: build part 2 with JSON"),
            model_task(3, ["T1"], title="Step 3: changed"),     # open task kept by ID, changed
            model_task(4, ["T2"], title="Step 5: docs"),
        ])
        client = PlanningOllama([revised])
        plan, changes = plans.replan("also export JSON", client, MODEL)
        message = client.requests[0]["messages"][-1]["content"]
        self.assertIn("Finished tasks (do not change or repeat them):\n- T1", message)
        self.assertIn("Keep the existing API", message)
        self.assertEqual(plan.task("T1").title, "Step 1: build part 1")
        self.assertEqual(plan.task("T1").status, COMPLETED)
        self.assertEqual(changes.ignored, ("T1",))
        self.assertEqual(changes.changed, ("T2", "T3"))
        self.assertEqual(changes.added, ("T4",))
        self.assertTrue(changes.material)
        self.assertEqual(plan.status, PLAN_DRAFT)
        self.assertEqual(plan.revision, 2)
        self.assertIn("Keep the existing API", [item.text for item in plan.requirements])
        self.assertIn("Change: also export JSON", [item.text for item in plan.requirements])
        self.assertIsNone(plan.stale)
        self.assertEqual(plans.approve().approved_revision, 2)

    def test_dropped_tasks_are_cancelled_and_ids_not_reused(self) -> None:
        """An open task the model leaves out is cancelled; a new task never takes its ID."""
        plans = self.approved(model_reply([model_task(1), model_task(2, ["T1"]), model_task(3)]))
        plans.task_action("cancel", "T3")
        plan, changes = plans.replan("drop part 2", PlanningOllama([model_reply(
            [model_task(1), model_task(3, ["T1"], title="Brand new")])]), MODEL)
        self.assertEqual(changes.removed, ("T2",))
        self.assertEqual(plan.task("T2").status, CANCELLED)
        self.assertEqual(plan.task("T3").status, CANCELLED)
        self.assertEqual(plan.task("T4").title, "Brand new")
        self.assertEqual(plan.task("T4").depends_on, ("T1",))

    def test_unchanged_replan_stays_approved_and_failure_changes_nothing(self) -> None:
        """No task changes keep approval; a failed replan leaves the plan as it was."""
        plans = self.approved()
        plan, changes = plans.replan("double-check", PlanningOllama([two_tasks()]), MODEL)
        self.assertFalse(changes.material)
        self.assertEqual(plan.status, PLAN_APPROVED)
        before = plans.plan.tasks
        with self.assertRaisesRegex(PlanError, "not changed"):
            plans.replan("anything", PlanningOllama(["{", "{"]), MODEL)
        self.assertEqual(plans.plan.tasks, before)
        self.assertEqual(plans.plan.status, PLAN_APPROVED)


class PlanCliTests(AgentTestCase):
    """The `coder plan` commands."""

    def run_cli(self, *args: str, client: PlanningOllama | None = None) -> tuple[int, str, str]:
        """Run the CLI in the project folder with a temporary store and fake Ollama."""
        output, errors = io.StringIO(), io.StringIO()
        cwd = os.getcwd()
        os.chdir(self.root)
        fake = client or PlanningOllama([two_tasks()])
        try:
            with mock.patch("coder_ai.context.store.context_root", return_value=self.store_dir), \
                    mock.patch("coder_ai.context.limits.config_path",
                               return_value=self.base / "config.toml"), \
                    mock.patch("coder_ai.config.settings.config_path",
                               return_value=self.base / "config.toml"), \
                    mock.patch("coder_ai.context.project._Detector.git"), \
                    mock.patch("coder_ai.core.ollama_client.OllamaClient", return_value=fake), \
                    redirect_stdout(output), redirect_stderr(errors):
                code = main(list(args))
        finally:
            os.chdir(cwd)
        return code, output.getvalue(), errors.getvalue()

    def test_full_cli_flow(self) -> None:
        """Create, review, approve (only with --yes off a terminal), track and export."""
        before = self.snapshot()
        code, text, _ = self.run_cli("plan", "status")
        self.assertEqual(code, 1)
        code, text, _ = self.run_cli("plan", "create", "add a CSV export")
        self.assertEqual(code, 0)
        self.assertIn("draft, waiting for your approval", text)
        self.assertIn("Nothing is approved until you approve it", text)
        code, text, _ = self.run_cli("plan", "validate", "--json")
        self.assertTrue(json.loads(text)["valid"])
        with mock.patch("sys.stdin.isatty", return_value=False):
            code, _, errors = self.run_cli("plan", "approve")
        self.assertEqual(code, 1)
        self.assertIn("--yes", errors)
        code, text, _ = self.run_cli("plan", "next")
        self.assertIn("draft", text)
        code, text, _ = self.run_cli("plan", "approve", "--yes")
        self.assertEqual(code, 0)
        self.assertIn("Plan approved by you", text)
        code, text, _ = self.run_cli("plan", "task", "start", "T1")
        self.assertIn("in progress", text)
        code, _, errors = self.run_cli("plan", "task", "start", "T2")
        self.assertEqual(code, 1)
        self.assertIn("depends on T1", errors)
        with mock.patch("coder_ai.cli._confirm", return_value=True):
            self.run_cli("plan", "task", "done", "T1", "tests pass", "--override-verification")
        code, text, _ = self.run_cli("plan", "status", "--json")
        data = json.loads(text)
        self.assertEqual(data["progress"]["completed"], 1)
        self.assertEqual(data["progress"]["next_task"], "T2")
        code, text, _ = self.run_cli("plan", "export")
        self.assertFalse(json.loads(text)["verified_by_coder_ai"])
        code, text, _ = self.run_cli("plan", "list")
        self.assertIn("* ", text)
        with mock.patch("sys.stdin.isatty", return_value=False):
            self.assertEqual(self.run_cli("plan", "clear")[0], 1)
            code, text, _ = self.run_cli("plan", "clear", "--yes")
        self.assertIn("Deleted 1 saved plan(s)", text)
        self.assertEqual(self.snapshot(), before)

    def test_failed_planning_exits_1(self) -> None:
        """A model failure is reported with exit code 1 and the request kept."""
        code, text, _ = self.run_cli("plan", "create", "add export", "--json",
                                     client=PlanningOllama(["{", "{"]))
        self.assertEqual(code, 1)
        data = json.loads(text)
        self.assertEqual(data["request"], "add export")
        self.assertFalse(data["validation"]["valid"])

    def test_help_lists_actions(self) -> None:
        """The plan help describes the safety boundary."""
        output = io.StringIO()
        with redirect_stdout(output), self.assertRaises(SystemExit):
            main(["plan", "--help"])
        self.assertIn("never edits files, runs commands", output.getvalue())


if __name__ == "__main__":
    unittest.main()
