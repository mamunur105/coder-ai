"""Format a HardwareProfile as readable text."""

from coder_ai.hardware.models import (
    GPU_NONE_FOUND,
    GPU_UNAVAILABLE,
    CPUInfo,
    GPUInfo,
    HardwareProfile,
    MemoryInfo,
)

UNKNOWN = "unknown"


def format_bytes(value: int | None) -> str:
    """Format a byte count in GiB (or MiB below 1 GiB), or 'unknown'."""
    if value is None:
        return UNKNOWN
    if value < 1024**3:
        return f"{value / 1024**2:.0f} MiB"
    return f"{value / 1024**3:.1f} GiB"


def describe_cpu(cpu: CPUInfo) -> str:
    """Return the CPU model with its vendor, if known."""
    if cpu.model and cpu.vendor and cpu.vendor not in cpu.model:
        return f"{cpu.model} ({cpu.vendor})"
    return cpu.model or cpu.vendor or UNKNOWN


def describe_cores(cpu: CPUInfo) -> str:
    """Return physical and logical core counts."""
    physical = cpu.physical_cores if cpu.physical_cores is not None else UNKNOWN
    logical = cpu.logical_cores if cpu.logical_cores is not None else UNKNOWN
    return f"{physical} physical, {logical} logical"


def describe_memory(memory: MemoryInfo) -> str:
    """Return total and available memory."""
    text = f"{format_bytes(memory.total_bytes)} total"
    if memory.available_bytes is not None:
        estimate = " (estimate)" if "estimate" in (memory.source or "") else ""
        text += f", {format_bytes(memory.available_bytes)} available{estimate}"
    return text


def describe_gpu(gpu: GPUInfo) -> str:
    """Return a one-line summary of a GPU."""
    parts = [gpu.kind]
    if gpu.cores is not None:
        parts.append(f"{gpu.cores} GPU cores")
    if gpu.acceleration:
        parts.append(gpu.acceleration)
    name = gpu.model or (f"{gpu.vendor} GPU" if gpu.vendor else "GPU (model unknown)")
    return f"{name}: {', '.join(parts)}"


def describe_gpu_memory(gpu: GPUInfo) -> str:
    """Return VRAM or unified memory information for a GPU."""
    if gpu.unified_memory:
        return (f"unified memory, shared with the CPU "
                f"({format_bytes(gpu.unified_memory_bytes)} total)")
    if gpu.vram_bytes is not None:
        return f"{format_bytes(gpu.vram_bytes)} dedicated VRAM"
    return "dedicated VRAM unknown"


def gpu_lines(profile: HardwareProfile) -> list[tuple[str, str]]:
    """Return labelled lines describing GPUs or why none are listed."""
    if profile.gpu_detection == GPU_UNAVAILABLE:
        return [("GPU", "could not be detected (see notes)")]
    if profile.gpu_detection == GPU_NONE_FOUND or not profile.gpus:
        return [("GPU", "none found")]

    lines = []
    for index, gpu in enumerate(profile.gpus, start=1):
        suffix = f" {index}" if len(profile.gpus) > 1 else ""
        lines.append((f"GPU{suffix}", describe_gpu(gpu)))
        lines.append((f"GPU memory{suffix}", describe_gpu_memory(gpu)))
    return lines


def format_profile(profile: HardwareProfile) -> str:
    """Return the full hardware profile as aligned text."""
    os_info, runtime, storage = profile.os, profile.runtime, profile.storage
    os_text = " ".join(part for part in (os_info.name, os_info.version) if part) or UNKNOWN
    if os_info.kernel:
        os_text += f" (kernel {os_info.kernel})"
    architecture = os_info.architecture or UNKNOWN
    if os_info.translated:
        architecture += f" (Python is running emulated as {os_info.machine})"

    if storage.free_bytes is None:
        storage_text = f"free space unknown at {storage.path}"
    else:
        storage_text = (f"{format_bytes(storage.free_bytes)} free of "
                        f"{format_bytes(storage.total_bytes)} at {storage.path}")
        if not storage.exists:
            storage_text += f" (not created yet; measured at {storage.measured_path})"

    rows = [
        ("Operating system", os_text),
        ("Architecture", architecture),
        ("CPU", describe_cpu(profile.cpu)),
        ("CPU cores", describe_cores(profile.cpu)),
        ("Memory", describe_memory(profile.memory)),
        *gpu_lines(profile),
        ("Model storage", storage_text),
        ("Python", f"{runtime.python_version} ({runtime.python_implementation}) "
                   f"{runtime.python_executable}"),
        ("CODER AI", runtime.package_location),
    ]
    width = max(len(label) for label, _ in rows)
    lines = [f"{label:<{width}}  {value}" for label, value in rows]
    if profile.notes:
        lines.append("")
        lines.append("Notes:")
        lines.extend(f"  - {note}" for note in profile.notes)
    return "\n".join(lines)
