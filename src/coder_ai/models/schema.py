"""Typed Ollama status and model inventory structures; None means unknown."""

from dataclasses import asdict, dataclass, field
from typing import Any

SCHEMA_VERSION = 1

# Overall Ollama states.
STATE_READY = "ready"
STATE_STOPPED = "stopped"
STATE_NOT_INSTALLED = "not_installed"
STATE_UNREACHABLE = "unreachable"
STATE_MISCONFIGURED = "misconfigured"

# Where a metadata value came from.
SOURCE_TAGS = "tags"
SOURCE_SHOW = "show"
SOURCE_INFERRED = "inferred"


@dataclass(frozen=True)
class OllamaStatus:
    """Describe the Ollama installation, endpoint and service separately."""

    state: str
    message: str
    host: str | None
    host_source: str | None
    local: bool | None
    cli_installed: bool
    cli_path: str | None
    cli_version: str | None
    api_reachable: bool
    api_version: str | None
    api_error: str | None
    notes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary."""
        data = asdict(self)
        data["notes"] = list(self.notes)
        return data


@dataclass(frozen=True)
class ModelInfo:
    """Metadata for one model as reported by Ollama; None means not reported."""

    name: str
    model: str
    tag: str
    digest: str | None = None
    size_bytes: int | None = None
    modified_at: str | None = None
    format: str | None = None
    family: str | None = None
    families: tuple[str, ...] = ()
    architecture: str | None = None
    parameter_size: str | None = None
    parameter_count: int | None = None
    quantization_level: str | None = None
    context_length: int | None = None
    embedding_length: int | None = None
    block_count: int | None = None
    head_count: int | None = None
    head_count_kv: int | None = None
    capabilities: tuple[str, ...] | None = None
    remote: bool | None = None
    inspected: bool = False
    inspection_error: str | None = None
    sources: dict[str, str] = field(default_factory=dict)

    def has_capability(self, name: str) -> bool | None:
        """Return whether the model reports a capability, or None if unknown."""
        return None if self.capabilities is None else name in self.capabilities

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary."""
        data = asdict(self)
        data["families"] = list(self.families)
        data["capabilities"] = None if self.capabilities is None else list(self.capabilities)
        return data


@dataclass(frozen=True)
class ModelInventory:
    """All models discovered through the configured Ollama endpoint."""

    status: OllamaStatus
    models: tuple[ModelInfo, ...]
    complete: bool
    errors: tuple[str, ...] = ()
    schema_version: int = SCHEMA_VERSION

    @property
    def count(self) -> int:
        """Return the number of discovered models."""
        return len(self.models)

    def find(self, name: str) -> ModelInfo | None:
        """Return a model by name, treating an untagged name as :latest."""
        wanted = name if ":" in name else f"{name}:latest"
        return next((model for model in self.models if model.name in (name, wanted)), None)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary."""
        return {
            "schema_version": self.schema_version,
            "status": self.status.to_dict(),
            "complete": self.complete,
            "model_count": self.count,
            "models": [model.to_dict() for model in self.models],
            "errors": list(self.errors),
        }
