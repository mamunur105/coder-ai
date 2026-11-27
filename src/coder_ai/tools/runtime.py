"""Bundle the workspace, tools and capability gate for the terminal UI."""

from pathlib import Path

from coder_ai.core.ollama_client import OllamaClient
from coder_ai.tools.builtin import builtin_registry
from coder_ai.tools.capability import CapabilityGate
from coder_ai.tools.executor import ToolExecutor, TurnLimits
from coder_ai.tools.permissions import Approver, deny_all
from coder_ai.tools.registry import ToolRegistry
from coder_ai.tools.session import ToolSession
from coder_ai.tools.workspace import Workspace, WorkspaceError


class ToolRuntime:
    """Everything the UI needs to run tools in one project folder."""

    def __init__(self, workspace: Workspace | None, gate: CapabilityGate,
                 registry: ToolRegistry | None = None, limits: TurnLimits | None = None,
                 unavailable_reason: str | None = None) -> None:
        """Store the workspace (None if refused), the gate and the tools."""
        self.workspace = workspace
        self.gate = gate
        self.registry = registry or (builtin_registry(workspace) if workspace else ToolRegistry())
        self.limits = limits or TurnLimits()
        self.unavailable_reason = unavailable_reason

    @classmethod
    def for_folder(cls, folder: Path, gate: CapabilityGate | None = None) -> "ToolRuntime":
        """Create a runtime for a project folder, or a disabled one if it is refused."""
        gate = gate or CapabilityGate()
        try:
            return cls(Workspace(folder), gate)
        except WorkspaceError as error:
            return cls(None, gate, unavailable_reason=str(error))

    def session(self, client: OllamaClient, model: str, approver: Approver = deny_all) -> ToolSession:
        """Return a tool session for one turn."""
        return ToolSession(client, model, self.registry, ToolExecutor(self.registry, approver),
                           self.limits)
