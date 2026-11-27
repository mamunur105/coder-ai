"""Register tools by unique name and look them up safely."""

from typing import Any

from coder_ai.tools.schema import ToolDefinitionError, ToolSpec


class ToolRegistry:
    """Hold validated tool definitions; names are unique."""

    def __init__(self) -> None:
        """Start with no tools."""
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        """Validate and add a tool, rejecting duplicate names."""
        spec.check_definition()
        if spec.name in self._tools:
            raise ToolDefinitionError(f"A tool named {spec.name!r} is already registered.")
        self._tools[spec.name] = spec

    def get(self, name: object) -> ToolSpec | None:
        """Return the tool with this name, or None for unknown names."""
        return self._tools.get(name) if isinstance(name, str) else None

    def names(self) -> list[str]:
        """Return registered tool names in registration order."""
        return list(self._tools)

    def ollama_definitions(self) -> list[dict[str, Any]]:
        """Return every tool in Ollama's /api/chat format."""
        return [spec.to_ollama() for spec in self._tools.values()]
