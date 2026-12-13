"""Tests for /plan commands in the Textual UI, with mocked Ollama."""

import threading
import unittest

import audit_isolation  # noqa: F401  Keeps tests off the real audit journal.

from coder_ai.config.settings import Settings
from coder_ai.tools.capability import CAP_VERIFIED
from coder_ai.ui.app import CoderApp
from test_agent import PlanningOllama, model_reply, model_task, two_tasks
from test_context_ui import MODEL, ContextUITestCase
from test_tool_ui import FixedGate


class PlanUITests(ContextUITestCase):
    """Planning from the terminal UI."""

    def plan_app(self, client: PlanningOllama, gate: FixedGate | None = None) -> CoderApp:
        """Return an app whose Ollama client is the planning fake."""
        app = self.app(client, gate)
        return app

    def plan_status(self, app: CoderApp) -> str:
        """Return the plan status line text."""
        return str(app.query_one("#plan-status").render())

    async def test_create_approve_and_track(self) -> None:
        """A plan is drafted in the background, approved only by command, then tracked."""
        client = PlanningOllama([two_tasks()])
        app = self.plan_app(client)
        async with app.run_test() as pilot:
            await self.ready(pilot)
            self.assertFalse(app.query_one("#plan-status").display)
            await self.send(pilot, "/plan create add a CSV export")
            await self.wait_for(pilot, lambda: "Tasks (2):" in self.log_text(app))
            await self.wait_for(pilot, lambda: app._plan_cancel is None)
            self.assertFalse(app.query_one("#prompt").disabled)
            self.assertIn("draft, waiting for your approval", self.plan_status(app))
            await self.send(pilot, "/plan start T1")
            await pilot.pause()
            self.assertIn("can only change after you approve", self.log_text(app))
            for command in ("/plan approve", "/plan start T1", "/plan done T1 tests pass",
                            "/plan status"):
                await self.send(pilot, command)
                await pilot.pause()
            text = self.log_text(app)
            status = self.plan_status(app)
        self.assertIn("Plan approved by you", text)
        self.assertIn("cannot be marked done: verification", text)
        self.assertIn("0/2 done", status)
        self.assertIn("next: T1", status)
        self.assertEqual(app.context.session.turns, [])
        self.assertIsNone(client.requests[0]["tools"])

    async def test_plan_is_resumed(self) -> None:
        """A restarted app shows the saved active plan."""
        app = self.plan_app(PlanningOllama([two_tasks()]))
        async with app.run_test() as pilot:
            await self.ready(pilot)
            await self.send(pilot, "/plan create add export")
            await self.wait_for(pilot, lambda: app._plan_cancel is None and app.plans.plan is not None
                                and app.plans.plan.tasks != ())
        again = self.plan_app(PlanningOllama([]))
        async with again.run_test() as pilot:
            await self.wait_for(pilot, lambda: "Active plan: Add CSV export" in self.log_text(again))
            self.assertTrue(again.query_one("#plan-status").display)

    async def test_escape_cancels_planning(self) -> None:
        """Esc discards the model's reply and keeps the request."""
        client = PlanningOllama([two_tasks()])
        client.release = threading.Event()
        app = self.plan_app(client)
        async with app.run_test() as pilot:
            await self.ready(pilot)
            await self.send(pilot, "/plan create add export")
            await self.wait_for(pilot, client.started.is_set)
            await pilot.press("escape")
            client.release.set()
            await self.wait_for(pilot, lambda: app._plan_cancel is None)
            text = self.log_text(app)
        self.assertIn("Cancelling planning", text)
        self.assertIn("Planning did not finish: Planning was cancelled", text)
        self.assertEqual(app.plans.plan.request, "add export")
        self.assertEqual(app.plans.plan.tasks, ())

    async def test_errors_and_help(self) -> None:
        """Bad commands are explained without contacting the model."""
        client = PlanningOllama([])
        app = self.plan_app(client)
        async with app.run_test() as pilot:
            await self.ready(pilot)
            for command in ("/plan", "/plan approve", "/plan replan x", "/plan bogus", "/plan help",
                            "/plan create"):
                await self.send(pilot, command)
                await pilot.pause()
            text = self.log_text(app)
        for part in ("No active plan", "Unknown plan action 'bogus'", "Plan commands (nothing is "
                     "executed)", "Usage: /plan create TEXT"):
            self.assertIn(part, text)
        self.assertEqual(client.requests, [])

    async def test_verified_tools_are_not_used_for_planning(self) -> None:
        """Even with tool calling verified, planning sends no tools and runs nothing."""
        client = PlanningOllama([model_reply([model_task(1)])])
        app = self.plan_app(client, FixedGate(CAP_VERIFIED))
        async with app.run_test() as pilot:
            await self.ready(pilot)
            await self.wait_for(pilot, lambda: app.capability is not None)
            await self.send(pilot, "/plan create add export")
            await self.wait_for(pilot, lambda: app._plan_cancel is None and bool(client.requests))
        self.assertTrue(app.tools_active())
        self.assertEqual(len(client.requests), 1)
        self.assertIsNone(client.requests[0]["tools"])

    async def test_plan_run_requires_tools(self) -> None:
        """Task execution in the UI refuses when tools are not verified."""
        client = PlanningOllama([two_tasks()])
        app = self.plan_app(client)
        async with app.run_test() as pilot:
            await self.ready(pilot)
            await self.send(pilot, "/plan create add export")
            await self.wait_for(pilot, lambda: app.plans.plan is not None and app.plans.plan.tasks)
            await self.send(pilot, "/plan approve")
            await pilot.pause()
            await self.send(pilot, "/plan run T1")
            await pilot.pause()
            self.assertIn("Project tools are not available", self.log_text(app))

    async def test_no_context_means_no_plan_commands(self) -> None:
        """Without a context manager, /plan is sent as a normal prompt (unchanged behaviour)."""
        app = CoderApp(Settings(model=MODEL))
        self.assertIsNone(app.plans)


if __name__ == "__main__":
    unittest.main()
