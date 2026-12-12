"""Phase 5.2: task execution engine (ADR-028)."""

import threading
import unittest
import unittest.mock

import audit_isolation  # noqa: F401

from coder_ai import audit
from coder_ai.agent.runner import heal_interrupted_executions
from coder_ai.agent.schema import (
    EXEC_CANCELLED,
    EXEC_FAILED,
    EXEC_INTERRUPTED,
    EXEC_SUCCEEDED,
    IN_PROGRESS,
)
from coder_ai.agent import PlanError
from coder_ai.changesets.store import ChangesetStore
from coder_ai.providers.ollama import OllamaProvider
from coder_ai.tools.builtin import builtin_registry
from coder_ai.tools.capability import CAP_VERIFIED, Capability
from coder_ai.tools.results import STATUS_SUCCESS
from test_agent import AgentTestCase, PlanningOllama, model_reply, model_task, two_tasks
from test_tool_ui import FixedGate
from test_tools import ScriptedClient, reply, tool_call


class TaskExecutionTests(AgentTestCase):
    """Run approved tasks through the executor."""

    def setUp(self) -> None:
        super().setUp()
        self.changeset_home = self.base / "changesets"
        self.changeset_home.mkdir(exist_ok=True)
        self._patch = unittest.mock.patch(
            "coder_ai.changesets.store.changesets_root", return_value=self.changeset_home)
        self._patch.start()
        self.addCleanup(self._patch.stop)
        from coder_ai.tools.safe_command import CommandPlan

        self._cmd_patch = unittest.mock.patch(
            "coder_ai.agent.verification.run_planned",
            return_value={"command": "pytest", "exit_code": 0, "stdout": "", "stderr": "",
                          "output_truncated": False, "timed_out": False})
        self._plan_patch = unittest.mock.patch(
            "coder_ai.agent.verification.plan_command",
            return_value=CommandPlan("pytest", ("pytest", "-q"), "pytest", False, 30.0))
        self._cmd_patch.start()
        self._plan_patch.start()
        self.addCleanup(self._cmd_patch.stop)
        self.addCleanup(self._plan_patch.stop)

    def _capability(self) -> Capability:
        return Capability("test-model:1b", CAP_VERIFIED, "test", "verified for tests")

    def test_run_task_uses_tools_and_records_execution(self) -> None:
        """An approved ready task runs with tools and stores execution metadata."""
        plans = self.approved()
        client = ScriptedClient([
            reply(calls=[tool_call("list_files", path="shop")]),
            reply("Listed files for the task."),
        ], "test-model:1b")
        provider = OllamaProvider(client)
        registry = builtin_registry(plans.context.workspace)
        result = plans.run_task(
            "T1", provider, "test-model:1b", registry, lambda _request: True, self._capability(),
            verify=False)
        self.assertEqual(result.execution.status, EXEC_SUCCEEDED)
        self.assertEqual(result.execution.tool_calls, 1)
        self.assertTrue(result.execution.changeset_id.startswith("task-"))
        task = plans.plan.task("T1")
        assert task is not None
        self.assertEqual(task.status, IN_PROGRESS)
        self.assertEqual(task.execution.status, EXEC_SUCCEEDED)

    def test_changeset_linked_to_task(self) -> None:
        """Writes during a task run share one changeset with plan/task metadata."""
        plans = self.approved()
        client = ScriptedClient([
            reply(calls=[tool_call("create_file", path="shop/task_out.txt", content="task output")]),
            reply("created"),
        ])
        provider = OllamaProvider(client)
        registry = builtin_registry(plans.context.workspace)
        result = plans.run_task(
            "T1", provider, "test-model:1b", registry, lambda _request: True, self._capability())
        self.assertEqual(result.execution.status, EXEC_SUCCEEDED)
        self.assertGreaterEqual(result.execution.tool_calls, 1)
        self.assertTrue((self.root / "shop" / "task_out.txt").is_file())
        store = ChangesetStore(self.root, root=self.changeset_home)
        cs = store.load(result.execution.changeset_id)
        self.assertEqual(cs.task_id, "T1")
        self.assertEqual(cs.plan_id, plans.plan.id)

    def test_task_changeset_rolls_back(self) -> None:
        """Task writes rollback through the shared changeset id."""
        from coder_ai.tools.executor import ToolExecutor, TurnState
        from coder_ai.tools.schema import ToolCall

        plans = self.approved()
        client = ScriptedClient([
            reply(calls=[tool_call("create_file", path="shop/from_task.txt", content="ai")]),
            reply("done"),
        ], "test-model:1b")
        provider = OllamaProvider(client)
        registry = builtin_registry(plans.context.workspace)
        result = plans.run_task(
            "T1", provider, "test-model:1b", registry, lambda _request: True, self._capability())
        path = self.root / "shop" / "from_task.txt"
        self.assertTrue(path.is_file())
        executor = ToolExecutor(registry, lambda _request: True)
        self.addCleanup(executor.close)
        rolled = executor.execute(
            ToolCall("rollback_changeset", {"changeset_id": result.execution.changeset_id}),
            TurnState())
        self.assertEqual(rolled.status, STATUS_SUCCESS)
        self.assertFalse(path.exists())

    def test_draft_plan_refuses_run(self) -> None:
        """Tasks cannot run before plan approval."""
        plans = self.orchestrator()
        plans.create("work", PlanningOllama([two_tasks()]), "test-model:1b")
        registry = builtin_registry(plans.context.workspace)
        with self.assertRaises(PlanError) as caught:
            plans.run_task("T1", PlanningOllama([]), "m", registry, lambda _: True,
                           self._capability())
        self.assertIn("approve", str(caught.exception).lower())

    def test_cancel_stops_run(self) -> None:
        """Cancellation ends a task run before the model can finish a second round."""
        plans = self.approved()
        cancel = threading.Event()
        release = threading.Event()

        class PausingClient(ScriptedClient):
            """Block on the first model call until release so cancel can fire."""

            def __init__(self) -> None:
                super().__init__([
                    reply(calls=[tool_call("list_files", path="shop")]),
                    reply("Would have continued."),
                ], "test-model:1b")
                self.started = threading.Event()

            def chat_once(self, messages, tools=None, options=None, timeout=180.0, model=None,
                          keep_alive=None):
                self.started.set()
                if not self.requests:
                    release.wait(5)
                return super().chat_once(messages, tools, options, timeout, model, keep_alive)

        client = PausingClient()
        provider = OllamaProvider(client)

        def _cancel_soon() -> None:
            client.started.wait(5)
            cancel.set()
            release.set()

        threading.Thread(target=_cancel_soon, daemon=True).start()
        registry = builtin_registry(plans.context.workspace)
        result = plans.run_task(
            "T1", provider, "test-model:1b", registry, lambda _: True, self._capability(),
            cancel=cancel)
        self.assertIn(result.execution.status, (EXEC_CANCELLED, EXEC_FAILED))

    def test_interrupted_run_requires_recover(self) -> None:
        """A stale running record blocks until --recover."""
        from coder_ai.agent.schema import EXEC_RUNNING, TaskExecution, now
        from dataclasses import replace

        plans = self.approved()
        task = plans.plan.task("T1")
        assert task is not None
        execution = TaskExecution("abc", "task-x", now(), None, EXEC_RUNNING, 0, "Running…")
        plan = replace(plans.plan, tasks=tuple(
            replace(task, execution=execution) if t.id == task.id else t for t in plans.plan.tasks))
        plans._save(plan)
        registry = builtin_registry(plans.context.workspace)
        with self.assertRaises(Exception):
            plans.run_task("T1", PlanningOllama([]), "m", registry, lambda _: True,
                           self._capability())
        healed = heal_interrupted_executions(plans.plan)
        self.assertEqual(healed.task("T1").execution.status, EXEC_INTERRUPTED)

if __name__ == "__main__":
    unittest.main()