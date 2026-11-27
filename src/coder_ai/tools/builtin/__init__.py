"""Built-in tools; all are read-only in this version."""

from coder_ai.tools.builtin.files import file_tool_specs
from coder_ai.tools.builtin.project import project_tool_specs
from coder_ai.tools.registry import ToolRegistry
from coder_ai.tools.workspace import Workspace


def builtin_registry(workspace: Workspace) -> ToolRegistry:
    """Return a registry with every built-in tool for this workspace."""
    registry = ToolRegistry()
    for spec in [*file_tool_specs(workspace), *project_tool_specs(workspace)]:
        registry.register(spec)
    return registry
