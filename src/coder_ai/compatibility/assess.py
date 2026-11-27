"""Classify installed models for CODER AI on the detected hardware."""

from typing import Any

from coder_ai.compatibility.memory import (
    GIB,
    PLANNING_CONTEXT_TOKENS,
    estimate_memory,
    parameter_count,
)
from coder_ai.compatibility.schema import (
    COMPATIBLE,
    COMPATIBLE_WITH_LIMITATIONS,
    CONFIDENCE_HIGH,
    CONFIDENCE_LOW,
    CONFIDENCE_MEDIUM,
    EXEC_CPU,
    EXEC_PARTIAL_GPU,
    EXEC_UNKNOWN,
    NOT_RECOMMENDED,
    UNSUPPORTED,
    Assessment,
    MemoryEstimate,
)
from coder_ai.hardware.models import HardwareProfile
from coder_ai.models.schema import ModelInfo

# Above this share of the budget, memory is considered tight.
TIGHT_USAGE_RATIO = 0.80
# Below this, multi-step agent work tends to be unreliable (a heuristic).
SMALL_MODEL_PARAMETERS = 3_000_000_000
AGGRESSIVE_QUANTIZATIONS = ("Q2_K", "Q3_K_S", "Q3_K_M", "Q3_K_L")
# Name fragments that identify coding-specialized models (inferred, not reported).
CODING_NAME_HINTS = ("coder", "code", "codestral", "devstral", "starcoder")
MIN_LOGICAL_CORES_FOR_CPU = 8


def _gib(value: int | None) -> str:
    """Format bytes as GiB with one decimal, or 'unknown'."""
    return "unknown" if value is None else f"{value / GIB:.1f} GiB"


def is_coding_specialized(model: ModelInfo) -> bool:
    """Return True if the model's name marks it as a coding model (inferred)."""
    base = model.model.lower().rsplit("/", 1)[-1]
    return any(hint in base for hint in CODING_NAME_HINTS)


def hardware_facts(profile: HardwareProfile, memory: MemoryEstimate) -> dict[str, Any]:
    """Return the hardware facts an assessment relied on."""
    gpus = [{"vendor": gpu.vendor, "model": gpu.model, "kind": gpu.kind,
             "vram_bytes": gpu.vram_bytes, "unified_memory": gpu.unified_memory}
            for gpu in profile.gpus]
    return {
        "os": profile.os.name,
        "architecture": profile.os.architecture,
        "cpu": profile.cpu.model,
        "logical_cores": profile.cpu.logical_cores,
        "total_memory_bytes": profile.memory.total_bytes,
        "available_memory_bytes": profile.memory.available_bytes,
        "gpu_detection": profile.gpu_detection,
        "gpus": gpus,
        "execution": memory.execution,
    }


def model_facts(model: ModelInfo) -> dict[str, Any]:
    """Return the model metadata an assessment relied on."""
    return {
        "family": model.family,
        "architecture": model.architecture,
        "parameter_size": model.parameter_size,
        "parameter_count": model.parameter_count,
        "quantization_level": model.quantization_level,
        "size_bytes": model.size_bytes,
        "max_context_length": model.context_length,
        "capabilities": None if model.capabilities is None else list(model.capabilities),
        "remote": model.remote,
    }


class _Findings:
    """Collect reasons, limitations and unknowns while lowering the class."""

    def __init__(self) -> None:
        """Start optimistic; every finding can only make the result worse."""
        self.level = COMPATIBLE
        self.reasons: list[str] = []
        self.limitations: list[str] = []
        self.unknowns: list[str] = []
        self.blocker: str | None = None

    def block(self, text: str) -> None:
        """Record the reason that prevents the model from being suitable."""
        self.reasons.append(text)
        self.blocker = text

    def limit(self, text: str) -> None:
        """Record a limitation and cap the class at compatible_with_limitations."""
        self.limitations.append(text)
        if self.level == COMPATIBLE:
            self.level = COMPATIBLE_WITH_LIMITATIONS

    def advise(self, text: str) -> None:
        """Record a transient condition without changing the class."""
        self.limitations.append(text)

    def unknown(self, text: str, limits: bool = True) -> None:
        """Record missing information; essential gaps also cap the class."""
        self.unknowns.append(text)
        if limits and self.level == COMPATIBLE:
            self.level = COMPATIBLE_WITH_LIMITATIONS


def _confidence(findings: _Findings, memory: MemoryEstimate) -> str:
    """Rate confidence from how much was estimated or unknown."""
    if memory.required_bytes is None or memory.budget_bytes is None or len(findings.unknowns) >= 3:
        return CONFIDENCE_LOW
    if findings.unknowns or memory.weights_source != "model size reported by Ollama":
        return CONFIDENCE_MEDIUM
    return CONFIDENCE_HIGH


def _check_memory(findings: _Findings, memory: MemoryEstimate, profile: HardwareProfile) -> str | None:
    """Apply memory rules; return a blocking class if the model cannot run well."""
    if memory.required_bytes is None:
        findings.unknown("memory need: no model size, or no parameter count with a "
                         "known quantization")
        findings.blocker = "Cannot estimate its memory need from the reported metadata."
        return NOT_RECOMMENDED
    if memory.budget_bytes is None:
        findings.unknown("total system memory")
        findings.blocker = "Cannot assess memory because total system memory is unknown."
        return NOT_RECOMMENDED

    need, budget = _gib(memory.required_bytes), _gib(memory.budget_bytes)
    if memory.hard_limit_bytes is not None and memory.required_bytes > memory.hard_limit_bytes:
        findings.block(f"Needs about {need}, more than this computer can provide.")
        return UNSUPPORTED
    if not memory.fits:
        findings.block(f"Needs about {need}, above the {budget} planning budget "
                       f"({memory.budget_source}); expect swapping or very slow output.")
        return NOT_RECOMMENDED

    findings.reasons.append(f"Needs about {need} of a {budget} budget ({memory.budget_source}).")
    if memory.usage_ratio is not None and memory.usage_ratio > TIGHT_USAGE_RATIO:
        findings.limit(f"Memory is tight: about {memory.usage_ratio:.0%} of the budget.")

    if memory.execution == EXEC_CPU:
        cores = profile.cpu.logical_cores
        findings.limit("No GPU acceleration detected; the model would run on the CPU, which "
                       "is much slower.")
        if cores is not None and cores < MIN_LOGICAL_CORES_FOR_CPU:
            findings.limit(f"Only {cores} CPU threads available for CPU inference.")
    elif memory.execution == EXEC_PARTIAL_GPU:
        findings.limit("Does not fit in GPU memory; part of the model would run from system "
                       "memory, which is slower.")
    elif memory.execution == EXEC_UNKNOWN:
        findings.unknown("GPU information (assessed as CPU-only)")

    available = profile.memory.available_bytes
    if available is None:
        findings.unknown("currently available memory", limits=False)
    elif memory.required_bytes > available:
        # Free memory changes from moment to moment, so it is advice, not a class change.
        findings.advise(f"Right now only about {_gib(available)} is estimated free; other "
                        "apps may need to be closed for it to load quickly.")

    if memory.weights_source != "model size reported by Ollama":
        findings.limit(f"Memory need is estimated ({memory.weights_source}), not measured "
                       "from an installed model.")
    if memory.kv_cache_source and memory.kv_cache_source.startswith("rough"):
        findings.unknown("attention layout (context memory is a rough allowance)")
    return None


def _check_model(findings: _Findings, model: ModelInfo) -> None:
    """Apply capability, context, size and quantization rules."""
    tools = model.has_capability("tools")
    if tools is True:
        findings.reasons.append("Ollama reports tool-calling support (structured calls are verified separately).")
    elif tools is False:
        findings.limit("No tool calling: can chat about code but cannot drive autonomous "
                       "edits, commands or tests.")
    else:
        findings.unknown("tool-calling support (capabilities not reported)")

    if is_coding_specialized(model):
        findings.reasons.append("Coding-specialized model (inferred from its name).")

    if model.context_length is None:
        findings.unknown("maximum context length")
    elif model.context_length < PLANNING_CONTEXT_TOKENS:
        findings.limit(f"Maximum context is only {model.context_length} tokens, limiting how "
                       "much code it can consider at once.")

    params = parameter_count(model)
    if params is None:
        findings.unknown("parameter count")
    elif params < SMALL_MODEL_PARAMETERS:
        findings.limit("Small model; often unreliable for multi-step agent tasks.")

    quant = (model.quantization_level or "").upper()
    if not quant:
        findings.unknown("quantization level", limits=False)
    elif quant in AGGRESSIVE_QUANTIZATIONS:
        findings.limit(f"Aggressive {quant} quantization can noticeably reduce code quality.")


def _summary(classification: str, findings: _Findings) -> str:
    """Return a one-sentence explanation of the classification."""
    if classification == COMPATIBLE:
        return "Runs comfortably on this hardware and supports agentic coding."
    if classification == COMPATIBLE_WITH_LIMITATIONS:
        first = findings.limitations[0] if findings.limitations else f"Unknown: {findings.unknowns[0]}."
        return f"Usable with limitations. {first}"
    detail = findings.blocker or "Insufficient information."
    if classification == NOT_RECOMMENDED:
        return f"Not recommended. {detail}"
    return f"Unsupported. {detail}"


def assess_model(model: ModelInfo, profile: HardwareProfile) -> Assessment:
    """Assess one model; missing information never improves the result."""
    findings = _Findings()
    memory = estimate_memory(model, profile)
    blocking: str | None = None

    if model.remote:
        findings.block("Ollama Cloud model: runs remotely, and CODER AI only uses "
                       "local models.")
        blocking = UNSUPPORTED
    elif model.capabilities is not None and "completion" not in model.capabilities:
        findings.block("Does not support text generation (for example, an "
                       "embedding model).")
        blocking = UNSUPPORTED
    else:
        if model.capabilities is None:
            findings.unknown("whether the model supports text generation")
        blocking = _check_memory(findings, memory, profile)
        _check_model(findings, model)

    classification = blocking or findings.level
    return Assessment(
        model=model.name,
        classification=classification,
        summary=_summary(classification, findings),
        reasons=tuple(findings.reasons),
        limitations=tuple(findings.limitations),
        unknowns=tuple(findings.unknowns),
        hardware_facts=hardware_facts(profile, memory),
        model_facts=model_facts(model),
        memory=memory,
        tool_support=model.has_capability("tools"),
        coding_specialized=is_coding_specialized(model),
        confidence=_confidence(findings, memory),
        assessable=memory.required_bytes is not None and memory.budget_bytes is not None,
    )
