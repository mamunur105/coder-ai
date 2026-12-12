"""Tool definitions and strict argument validation."""

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from coder_ai.tools.permissions import PermissionLevel

NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
PARAM_TYPES: dict[str, type] = {"string": str, "integer": int, "boolean": bool}


class ToolDefinitionError(ValueError):
    """Raised when a tool definition itself is invalid."""


class ArgumentError(ValueError):
    """Raised when tool-call arguments do not match the tool's schema."""


class ToolError(Exception):
    """Raised by a tool for an expected, explainable failure."""


class ToolTimeout(ToolError):
    """Raised when a tool stops its work because a time limit was reached."""


@dataclass(frozen=True)
class ParamSpec:
    """One tool parameter; only simple JSON types are allowed."""

    name: str
    type: str
    description: str
    required: bool = False
    default: Any = None
    minimum: int | None = None
    maximum: int | None = None
    max_length: int | None = None
    enum: tuple[str, ...] | None = None

    def check_definition(self) -> None:
        """Reject malformed parameter definitions."""
        if not NAME_PATTERN.match(self.name):
            raise ToolDefinitionError(f"Invalid parameter name {self.name!r}.")
        if self.type not in PARAM_TYPES:
            raise ToolDefinitionError(f"Parameter {self.name!r} has unsupported type {self.type!r}.")
        if not self.description.strip():
            raise ToolDefinitionError(f"Parameter {self.name!r} needs a description.")
        if self.required and self.default is not None:
            raise ToolDefinitionError(f"Required parameter {self.name!r} cannot have a default.")
        if self.default is not None:
            self.validate(self.default)

    def validate(self, value: Any) -> Any:
        """Return the value if it matches this parameter, else raise ArgumentError."""
        expected = PARAM_TYPES[self.type]
        # bool is a subclass of int, so it must be excluded from integers explicitly.
        if not isinstance(value, expected) or (expected is int and isinstance(value, bool)):
            raise ArgumentError(f"'{self.name}' must be a {self.type}.")
        if isinstance(value, int) and not isinstance(value, bool):
            if self.minimum is not None and value < self.minimum:
                raise ArgumentError(f"'{self.name}' must be at least {self.minimum}.")
            if self.maximum is not None and value > self.maximum:
                raise ArgumentError(f"'{self.name}' must be at most {self.maximum}.")
        if isinstance(value, str):
            if self.max_length is not None and len(value) > self.max_length:
                raise ArgumentError(f"'{self.name}' must be at most {self.max_length} characters.")
            if "\x00" in value:
                raise ArgumentError(f"'{self.name}' must not contain NUL characters.")
            if self.enum is not None and value not in self.enum:
                raise ArgumentError(f"'{self.name}' must be one of: {', '.join(self.enum)}.")
        return value

    def to_json_schema(self) -> dict[str, Any]:
        """Return this parameter as a JSON Schema property."""
        schema: dict[str, Any] = {"type": self.type, "description": self.description}
        if self.enum:
            schema["enum"] = list(self.enum)
        if self.minimum is not None:
            schema["minimum"] = self.minimum
        if self.maximum is not None:
            schema["maximum"] = self.maximum
        return schema


ToolHandler = Callable[[dict[str, Any]], Any]
Describer = Callable[[dict[str, Any]], "tuple[str, str, str]"]
# Called after schema validation and only for an Ask decision, before the approval is
# bound to the arguments. It may add trusted facts (such as the file's current hash) and
# must raise ToolError, without writing, when the call cannot be performed.
Preparer = Callable[[dict[str, Any]], None]


@dataclass(frozen=True)
class ToolSpec:
    """A tool: name, purpose, schema, permission level, limits and handler."""

    name: str
    description: str
    permission: PermissionLevel
    handler: ToolHandler
    params: tuple[ParamSpec, ...] = ()
    destructive: bool = False
    timeout_seconds: float = 10.0
    max_output_chars: int = 20_000
    describe: Describer | None = field(default=None, compare=False)
    prepare: Preparer | None = field(default=None, compare=False)

    def check_definition(self) -> None:
        """Reject malformed tool definitions before registration."""
        if not NAME_PATTERN.match(self.name):
            raise ToolDefinitionError(f"Invalid tool name {self.name!r}.")
        if not self.description.strip():
            raise ToolDefinitionError(f"Tool {self.name!r} needs a description.")
        if not isinstance(self.permission, PermissionLevel):
            raise ToolDefinitionError(f"Tool {self.name!r} has an invalid permission level.")
        if self.destructive and self.permission is PermissionLevel.READ_ONLY:
            raise ToolDefinitionError(f"Destructive tool {self.name!r} cannot be read-only.")
        if self.timeout_seconds <= 0 or self.max_output_chars <= 0:
            raise ToolDefinitionError(f"Tool {self.name!r} needs positive limits.")
        names = [param.name for param in self.params]
        if len(names) != len(set(names)):
            raise ToolDefinitionError(f"Tool {self.name!r} has duplicate parameters.")
        for param in self.params:
            param.check_definition()

    def validate_arguments(self, arguments: object) -> dict[str, Any]:
        """Return validated arguments with defaults, or raise ArgumentError."""
        if not isinstance(arguments, Mapping):
            raise ArgumentError("Arguments must be an object.")
        known = {param.name: param for param in self.params}
        unknown = sorted(set(arguments) - set(known))
        if unknown:
            raise ArgumentError(f"Unknown argument(s): {', '.join(map(str, unknown))}.")
        validated: dict[str, Any] = {}
        for param in self.params:
            if param.name in arguments:
                validated[param.name] = param.validate(arguments[param.name])
            elif param.required:
                raise ArgumentError(f"Missing required argument '{param.name}'.")
            elif param.default is not None:
                validated[param.name] = param.default
        return validated

    def parameters_schema(self) -> dict[str, Any]:
        """Return the arguments as a JSON Schema object; providers wrap it in their own format."""
        return {
            "type": "object",
            "properties": {param.name: param.to_json_schema() for param in self.params},
            "required": [param.name for param in self.params if param.required],
        }


@dataclass(frozen=True)
class ToolCall:
    """One structured tool call taken from a provider's structured tool-call field."""

    name: str
    arguments: Any
    index: int = 0
