"""Allowlisted project commands that need approval before they run (Phase 4.5)."""

from typing import Any

from coder_ai.tools.permissions import PermissionLevel
from coder_ai.tools.safe_command import plan_command, run_planned
from coder_ai.tools.schema import ParamSpec, ToolSpec
from coder_ai.tools.workspace import Workspace

_COMMAND_IDS = ("pytest", "python_version")
COMMAND_PARAM = ParamSpec(
    "command", "string", "Which allowlisted command to run.",
    required=True, enum=_COMMAND_IDS)
PATH_PARAM = ParamSpec(
    "path", "string",
    "Folder or file to pass to pytest, relative to the project (default: whole project).",
    default=".", max_length=1024)


class CommandTools:
    """Handler for run_project_command."""

    def __init__(self, workspace: Workspace) -> None:
        """Bind to one workspace."""
        self.workspace = workspace

    def prepare(self, arguments: dict[str, Any]) -> None:
        """Resolve the command and check the executable exists; do not run it."""
        plan_command(self.workspace, arguments)

    def describe(self, arguments: dict[str, Any]) -> tuple[str, str, str]:
        """Describe the exact argv for the approval dialog."""
        plan = plan_command(self.workspace, arguments)
        impact = (f"Runs only this argv in the project folder, without a shell. "
                  f"Timeout: {plan.timeout_seconds:g}s. Output is capped.\n{plan.summary}")
        return "Run an allowlisted command", self.workspace.root.name, impact

    def run_project_command(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """Run the command after approval."""
        return run_planned(self.workspace, plan_command(self.workspace, arguments))


def command_tool_specs(workspace: Workspace) -> list[ToolSpec]:
    """Return the allowlisted command tool definitions."""
    tools = CommandTools(workspace)
    command = PermissionLevel.COMMAND_REQUIRES_APPROVAL
    return [
        ToolSpec(
            "run_project_command",
            "Run one allowlisted command in the project folder (pytest or python_version). "
            "No shell. Needs your approval for that exact argv. Refuses unknown commands and "
            "programs outside the restricted PATH.",
            command, tools.run_project_command,
            (COMMAND_PARAM, PATH_PARAM),
            describe=tools.describe, prepare=tools.prepare,
            timeout_seconds=125.0, max_output_chars=24_000),
    ]