"""Typed hardware profile structures; None always means unknown."""

from dataclasses import asdict, dataclass, field
from typing import Any

SCHEMA_VERSION = 1

# GPU detection outcomes.
GPU_DETECTED = "detected"
GPU_NONE_FOUND = "none_found"
GPU_UNAVAILABLE = "unavailable"

# GPU kinds. "unknown" is used whenever the kind cannot be confirmed.
GPU_INTEGRATED = "integrated"
GPU_DISCRETE = "discrete"
GPU_UNKNOWN = "unknown"


@dataclass(frozen=True)
class OSInfo:
    """Describe the operating system and hardware architecture."""

    name: str | None
    version: str | None
    kernel: str | None
    architecture: str | None
    machine: str | None
    translated: bool | None


@dataclass(frozen=True)
class CPUInfo:
    """Describe the processor."""

    vendor: str | None
    model: str | None
    architecture: str | None
    physical_cores: int | None
    logical_cores: int | None


@dataclass(frozen=True)
class MemoryInfo:
    """Describe system memory in bytes and how it was measured."""

    total_bytes: int | None
    available_bytes: int | None
    used_bytes: int | None
    source: str | None


@dataclass(frozen=True)
class GPUInfo:
    """Describe one GPU; vram_bytes is dedicated memory only."""

    vendor: str | None
    model: str | None
    kind: str
    vram_bytes: int | None
    unified_memory: bool
    unified_memory_bytes: int | None
    cores: int | None
    acceleration: str | None
    source: str


@dataclass(frozen=True)
class StorageInfo:
    """Describe free space where Ollama stores models."""

    path: str
    exists: bool
    measured_path: str | None
    total_bytes: int | None
    free_bytes: int | None


@dataclass(frozen=True)
class RuntimeInfo:
    """Describe the Python runtime running CODER AI."""

    python_version: str
    python_implementation: str
    python_executable: str
    package_location: str
    virtual_environment: bool


@dataclass(frozen=True)
class HardwareProfile:
    """Collect every detected hardware and runtime fact."""

    os: OSInfo
    cpu: CPUInfo
    memory: MemoryInfo
    gpus: tuple[GPUInfo, ...]
    gpu_detection: str
    storage: StorageInfo
    runtime: RuntimeInfo
    notes: tuple[str, ...] = field(default_factory=tuple)
    schema_version: int = SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary of the profile."""
        data = asdict(self)
        data["gpus"] = list(data["gpus"])
        data["notes"] = list(data["notes"])
        return data
