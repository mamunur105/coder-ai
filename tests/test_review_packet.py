"""Review packet builder tests."""

import unittest
from pathlib import Path
from unittest import mock

from coder_ai.agent.schema import Plan, Task, SOURCE_MODEL, now
from coder_ai.review.build import packet_for_task


def _minimal_task(task_id: str = "T1") -> Task:
    stamp = now()
    return Task(
        id=task_id,
        plan_id="p1",
        title="Add feature",
        description="Do the thing",
        objective="obj",
        priority="medium",
        status="in_progress",
        depends_on=(),
        files=(),
        required_information=(),
        constraints=(),
        acceptance_criteria=("It works",),
        verification="run:pytest",
        complexity="small",
        created_at=stamp,
        updated_at=stamp,
        source=SOURCE_MODEL,
    )


class ReviewPacketBuildTests(unittest.TestCase):
    def test_packet_includes_task_and_git_sections(self) -> None:
        plan = Plan(
            id="p1",
            project_id="proj",
            summary="s",
            status="approved",
            request="r",
            model="test",
            created_at=now(),
            updated_at=now(),
            tasks=(_minimal_task(),),
        )
        with mock.patch("coder_ai.review.build.SafeGit") as safe_git:
            instance = safe_git.return_value
            instance.status.return_value = None
            instance.diff_summary.return_value = None
            packet = packet_for_task(plan, "T1", Path("/tmp/project"))
        self.assertIn("Add feature", packet.text())
        self.assertIn("It works", packet.text())
        self.assertIn("run:pytest", packet.text())


if __name__ == "__main__":
    unittest.main()