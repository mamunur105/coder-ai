"""Typed compatibility assessments and recommendations; None means unknown."""

from dataclasses import asdict, dataclass, field
from typing import Any

SCHEMA_VERSION = 1

COMPATIBLE = "compatible"
COMPATIBLE_WITH_LIMITATIONS = "compatible_with_limitations"
NOT_RECOMMENDED = "not_recommended"
UNSUPPORTED = "unsupported"
CLASSIFICATIONS = (COMPATIBLE, COMPATIBLE_WITH_LIMITATIONS, NOT_RECOMMENDED, UNSUPPORTED)
SUITABLE = (COMPATIBLE, COMPATIBLE_WITH_LIMITATIONS)

CONFIDENCE_HIGH, CONFIDENCE_MEDIUM, CONFIDENCE_LOW = "high", "medium", "low"

# How the model would run.
EXEC_UNIFIED_GPU = "unified_gpu"
EXEC_DEDICATED_GPU = "dedicated_gpu"
EXEC_PARTIAL_GPU = "partial_gpu"
EXEC_CPU = "cpu"
EXEC_UNKNOWN = "unknown"


@dataclass(frozen=True)
class MemoryEstimate:
    """A conservative planning estimate of memory need versus memory budget."""

    weights_bytes: int | None
    weights_source: str | None
    kv_cache_bytes: int | None
    kv_cache_source: str | None
    overhead_bytes: int | None
    required_bytes: int | None
    context_tokens: int
    budget_bytes: int | None
    budget_source: str | None
    hard_limit_bytes: int | None
    execution: str
    fits: bool | None
    usage_ratio: float | None


@dataclass(frozen=True)
class Assessment:
    """How well one installed model suits CODER AI on the detected hardware."""

    model: str
    classification: str
    summary: str
    reasons: tuple[str, ...]
    limitations: tuple[str, ...]
    unknowns: tuple[str, ...]
    hardware_facts: dict[str, Any]
    model_facts: dict[str, Any]
    memory: MemoryEstimate
    tool_support: bool | None
    coding_specialized: bool
    confidence: str
    assessable: bool

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary."""
        data = asdict(self)
        for key in ("reasons", "limitations", "unknowns"):
            data[key] = list(data[key])
        return data


@dataclass(frozen=True)
class Recommendation:
    """The best installed model for CODER AI, with alternatives and rejections."""

    recommended: Assessment | None
    rationale: tuple[str, ...]
    alternatives: tuple[Assessment, ...]
    rejected: tuple[Assessment, ...]
    message: str

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary using model names for references."""
        return {
            "recommended": self.recommended.model if self.recommended else None,
            "classification": self.recommended.classification if self.recommended else None,
            "confidence": self.recommended.confidence if self.recommended else None,
            "rationale": list(self.rationale),
            "limitations": list(self.recommended.limitations) if self.recommended else [],
            "alternatives": [item.model for item in self.alternatives],
            "not_recommended": [item.model for item in self.rejected],
            "message": self.message,
        }


@dataclass(frozen=True)
class CompatibilityReport:
    """Assessments of every installed model plus the recommendation."""

    assessments: tuple[Assessment, ...]
    recommendation: Recommendation
    ollama: dict[str, Any] = field(default_factory=dict)
    catalog: str = "not included"
    schema_version: int = SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable, deterministic dictionary."""
        return {
            "schema_version": self.schema_version,
            "ollama": self.ollama,
            "assessments": [item.to_dict() for item in self.assessments],
            "recommendation": self.recommendation.to_dict(),
            "catalog": self.catalog,
            "disclaimer": DISCLAIMER,
        }


DISCLAIMER = (
    "Memory figures are conservative planning estimates, not runtime guarantees. "
    "Actual use depends on the context size, other running apps and Ollama's settings."
)
