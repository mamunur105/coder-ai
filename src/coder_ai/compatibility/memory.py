"""Conservative memory planning for running a model on the detected hardware.

All constants are planning assumptions, documented in the README. They are
deliberately cautious and do not predict exact runtime memory use.
"""

import re

from coder_ai.compatibility.schema import (
    EXEC_CPU,
    EXEC_DEDICATED_GPU,
    EXEC_PARTIAL_GPU,
    EXEC_UNIFIED_GPU,
    EXEC_UNKNOWN,
    MemoryEstimate,
)
from coder_ai.hardware.models import GPU_DISCRETE, GPU_UNAVAILABLE, HardwareProfile
from coder_ai.models.schema import ModelInfo

GIB = 1024**3
MIB = 1024**2

# Context CODER AI plans for. Ollama's runtime context is configurable and is
# usually far smaller than a model's trained maximum.
PLANNING_CONTEXT_TOKENS = 8192
# Memory kept free for the OS and other apps: the larger of these two.
OS_RESERVE_MIN_BYTES = 4 * GIB
OS_RESERVE_FRACTION = 0.25
# Share of unified memory macOS typically lets the GPU use (an approximation).
UNIFIED_GPU_FRACTION = 0.65
# Share of dedicated VRAM treated as usable (drivers and display need some).
VRAM_USABLE_FRACTION = 0.90
# Below this, nothing can run: total memory minus a bare-minimum OS share.
HARD_RESERVE_BYTES = 2 * GIB
# Runtime buffers allowance: the larger of these two.
OVERHEAD_MIN_BYTES = 512 * MIB
OVERHEAD_FRACTION = 0.10
# Fallback KV-cache allowance when architecture details are missing.
KV_FALLBACK_MIN_BYTES = 512 * MIB
KV_FALLBACK_FRACTION = 0.15
KV_BYTES_PER_VALUE = 2  # f16 cache

# Approximate bits per weight for common GGUF quantizations (llama.cpp figures).
BITS_PER_WEIGHT = {
    "F32": 32.0, "F16": 16.0, "BF16": 16.0, "Q8_0": 8.5, "Q6_K": 6.56,
    "Q5_K_M": 5.69, "Q5_K_S": 5.54, "Q5_1": 6.0, "Q5_0": 5.5,
    "Q4_K_M": 4.85, "Q4_K_S": 4.58, "Q4_1": 5.0, "Q4_0": 4.5, "IQ4_XS": 4.25,
    "Q3_K_L": 4.27, "Q3_K_M": 3.91, "Q3_K_S": 3.5, "Q2_K": 3.35,
}


def parse_parameter_size(text: str | None) -> int | None:
    """Convert sizes such as '7.6B' or '500M' into a parameter count."""
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([KMBT])\s*", text or "", re.IGNORECASE)
    if not match:
        return None
    scale = {"K": 1e3, "M": 1e6, "B": 1e9, "T": 1e12}[match.group(2).upper()]
    return int(float(match.group(1)) * scale)


def parameter_count(model: ModelInfo) -> int | None:
    """Return the reported parameter count, or one parsed from parameter_size."""
    return model.parameter_count or parse_parameter_size(model.parameter_size)


def _weights(model: ModelInfo) -> tuple[int | None, str | None]:
    """Return model weight bytes and how they were obtained."""
    if model.size_bytes:
        if model.sources.get("size_bytes") == "catalog":
            return model.size_bytes, "approximate size from CODER AI's model catalog"
        return model.size_bytes, "model size reported by Ollama"
    params = parameter_count(model)
    bits = BITS_PER_WEIGHT.get((model.quantization_level or "").upper())
    if params and bits:
        return int(params * bits / 8), "estimated from parameter count and quantization"
    return None, None


def _context_tokens(model: ModelInfo) -> int:
    """Return the planning context, capped by the model's maximum if known."""
    if model.context_length:
        return min(PLANNING_CONTEXT_TOKENS, model.context_length)
    return PLANNING_CONTEXT_TOKENS


def _kv_cache(model: ModelInfo, weights: int, tokens: int) -> tuple[int, str]:
    """Return KV-cache bytes from architecture data, or a cautious allowance."""
    layers, heads, kv_heads, width = (model.block_count, model.head_count,
                                      model.head_count_kv, model.embedding_length)
    if layers and heads and kv_heads and width:
        head_dim = width // heads
        size = 2 * layers * tokens * kv_heads * head_dim * KV_BYTES_PER_VALUE
        return size, f"computed for {tokens} tokens from the model's architecture"
    allowance = max(KV_FALLBACK_MIN_BYTES, int(weights * KV_FALLBACK_FRACTION))
    return allowance, "rough allowance (architecture details not reported)"


def _budget(profile: HardwareProfile, required: int) -> tuple[int | None, str | None, int | None, str]:
    """Return (budget, description, hard limit, execution path) for the hardware."""
    total = profile.memory.total_bytes
    if total is None:
        return None, None, None, EXEC_UNKNOWN

    reserve = max(OS_RESERVE_MIN_BYTES, int(total * OS_RESERVE_FRACTION))
    ram_budget = max(total - reserve, 0)
    hard_limit = max(total - HARD_RESERVE_BYTES, 0)
    total_gib = f"{total / GIB:.1f} GiB"

    if any(gpu.unified_memory for gpu in profile.gpus):
        budget = min(int(total * UNIFIED_GPU_FRACTION), ram_budget)
        return (budget, f"about {UNIFIED_GPU_FRACTION:.0%} of {total_gib} unified memory "
                        "usable by the GPU", hard_limit, EXEC_UNIFIED_GPU)

    vram = max((gpu.vram_bytes for gpu in profile.gpus
                if gpu.kind == GPU_DISCRETE and gpu.vram_bytes), default=None)
    if vram:
        vram_budget = int(vram * VRAM_USABLE_FRACTION)
        if required <= vram_budget:
            return (vram_budget, f"{VRAM_USABLE_FRACTION:.0%} of {vram / GIB:.1f} GiB "
                                 "dedicated VRAM", hard_limit + vram, EXEC_DEDICATED_GPU)
        return (vram_budget + ram_budget,
                f"{vram / GIB:.1f} GiB VRAM plus system memory after a "
                f"{reserve / GIB:.1f} GiB reserve", hard_limit + vram, EXEC_PARTIAL_GPU)

    execution = EXEC_UNKNOWN if profile.gpu_detection == GPU_UNAVAILABLE else EXEC_CPU
    return (ram_budget, f"{total_gib} system memory minus a {reserve / GIB:.1f} GiB reserve "
                        "for the OS and apps", hard_limit, execution)


def estimate_memory(model: ModelInfo, profile: HardwareProfile) -> MemoryEstimate:
    """Estimate the memory a model needs and the memory the hardware can offer."""
    tokens = _context_tokens(model)
    weights, weights_source = _weights(model)
    if weights is None:
        _, budget_source, hard_limit, execution = _budget(profile, 0)
        return MemoryEstimate(None, None, None, None, None, None, tokens, None,
                              budget_source, hard_limit, execution, None, None)

    kv, kv_source = _kv_cache(model, weights, tokens)
    overhead = max(OVERHEAD_MIN_BYTES, int(weights * OVERHEAD_FRACTION))
    required = weights + kv + overhead
    budget, budget_source, hard_limit, execution = _budget(profile, required)
    fits = None if budget is None else required <= budget
    ratio = None if not budget else round(required / budget, 3)
    return MemoryEstimate(weights, weights_source, kv, kv_source, overhead, required, tokens,
                          budget, budget_source, hard_limit, execution, fits, ratio)
