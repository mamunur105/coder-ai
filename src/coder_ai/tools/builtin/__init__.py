"""Built-in tools: read-only project inspection, plus file writes that need approval."""

from coder_ai.tools.builtin.commands import command_tool_specs
from coder_ai.tools.builtin.files import file_tool_specs
from coder_ai.tools.builtin.project import project_tool_specs
from coder_ai.tools.builtin.writes import write_tool_specs
from coder_ai.tools.registry import ToolRegistry
from coder_ai.tools.workspace import Workspace


def builtin_registry(workspace: Workspace) -> ToolRegistry:
    """Return a registry with every built-in tool for this workspace."""
    from coder_ai.tools.builtin.changesets import changeset_tool_specs

    registry = ToolRegistry()
    for spec in [*file_tool_specs(workspace), *project_tool_specs(workspace),
                 *write_tool_specs(workspace), *changeset_tool_specs(workspace),
                 *command_tool_specs(workspace)]:
        registry.register(spec)
    return registry
