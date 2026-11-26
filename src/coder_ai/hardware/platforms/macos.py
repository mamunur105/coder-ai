"""Detect hardware on macOS with sysctl, vm_stat and system_profiler."""

import json
import re

from coder_ai.hardware.models import (
    GPU_DETECTED,
    GPU_DISCRETE,
    GPU_INTEGRATED,
    GPU_NONE_FOUND,
    GPU_UNAVAILABLE,
    GPU_UNKNOWN,
    CPUInfo,
    GPUInfo,
    MemoryInfo,
)
from coder_ai.hardware.platforms.common import (
    normalize_architecture,
    normalize_vendor,
    parse_int,
    parse_size,
)
from coder_ai.hardware.probe import Probe

_BUS_KINDS = {
    "spdisplays_builtin": GPU_INTEGRATED,
    "spdisplays_pcie_device": GPU_DISCRETE,
}


def _sysctl(probe: Probe, name: str, quiet: bool = False) -> str | None:
    """Return a sysctl value, or None if the key is unavailable."""
    output = probe.run("sysctl", "-n", name, quiet=quiet)
    return output.strip() if output and output.strip() else None


def os_version(probe: Probe) -> str | None:
    """Return the macOS product version, such as 15.1."""
    output = probe.run("sw_vers", "-productVersion")
    return output.strip() if output and output.strip() else None


def hardware_architecture(probe: Probe, machine: str | None) -> tuple[str | None, bool | None]:
    """Return the hardware architecture and whether Python runs under Rosetta."""
    # hw.optional.arm64 exists only on Apple Silicon, even for Rosetta processes.
    if _sysctl(probe, "hw.optional.arm64", quiet=True) == "1":
        translated = _sysctl(probe, "sysctl.proc_translated", quiet=True) == "1"
        return "arm64", translated
    return normalize_architecture(machine), False


def detect_cpu(probe: Probe, architecture: str | None) -> CPUInfo:
    """Return CPU vendor, model and core counts."""
    model = _sysctl(probe, "machdep.cpu.brand_string")
    if architecture == "arm64":
        vendor = "Apple"
    else:
        vendor = normalize_vendor(_sysctl(probe, "machdep.cpu.vendor", quiet=True))

    return CPUInfo(
        vendor=vendor,
        model=model,
        architecture=architecture,
        physical_cores=parse_int(_sysctl(probe, "hw.physicalcpu")),
        logical_cores=parse_int(_sysctl(probe, "hw.logicalcpu")),
    )


def _vm_stat_available(output: str | None) -> int | None:
    """Estimate reclaimable memory from free, inactive and speculative pages."""
    if not output:
        return None
    page = re.search(r"page size of (\d+) bytes", output)
    pages: dict[str, int] = {}
    for name in ("free", "inactive", "speculative"):
        match = re.search(rf"^Pages {name}:\s+(\d+)\.", output, re.MULTILINE)
        if match:
            pages[name] = int(match.group(1))
    if not page or len(pages) != 3:
        return None
    return sum(pages.values()) * int(page.group(1))


def detect_memory(probe: Probe) -> MemoryInfo:
    """Return total memory and an estimate of available memory."""
    total = parse_int(_sysctl(probe, "hw.memsize"))
    available = _vm_stat_available(probe.run("vm_stat"))
    used = total - available if total is not None and available is not None else None
    return MemoryInfo(
        total_bytes=total,
        available_bytes=available,
        used_bytes=used,
        source="sysctl hw.memsize; vm_stat free+inactive+speculative pages (estimate)",
    )


def _metal_version(value: object) -> str | None:
    """Turn 'spdisplays_metal3' into 'Metal 3'."""
    match = re.search(r"metal(\d+)", str(value or ""), re.IGNORECASE)
    return f"Metal {match.group(1)}" if match else None


def _gpu_from_entry(entry: dict[str, object], memory: MemoryInfo) -> GPUInfo:
    """Build a GPUInfo from one system_profiler entry, ignoring display data."""
    vendor_raw = str(entry.get("spdisplays_vendor", "")).replace("sppci_vendor_", "")
    vendor = normalize_vendor(re.sub(r"\s*\(0x[0-9a-f]+\)$", "", vendor_raw, flags=re.I))
    model = entry.get("sppci_model") or entry.get("_name")
    apple = vendor == "Apple"
    kind = GPU_INTEGRATED if apple else _BUS_KINDS.get(str(entry.get("sppci_bus")), GPU_UNKNOWN)
    vram = parse_size(str(entry.get("spdisplays_vram", ""))) if kind == GPU_DISCRETE else None

    return GPUInfo(
        vendor=vendor,
        model=str(model) if model else None,
        kind=kind,
        vram_bytes=vram,
        unified_memory=apple,
        unified_memory_bytes=memory.total_bytes if apple else None,
        cores=parse_int(entry.get("sppci_cores")),
        acceleration=_metal_version(entry.get("spdisplays_mtlgpufamilysupport")),
        source="system_profiler SPDisplaysDataType",
    )


def detect_gpus(probe: Probe, memory: MemoryInfo) -> tuple[tuple[GPUInfo, ...], str]:
    """Return GPUs reported by system_profiler and the detection status."""
    output = probe.run("system_profiler", "SPDisplaysDataType", "-json", timeout=30.0)
    if output is None:
        return (), GPU_UNAVAILABLE
    try:
        entries = json.loads(output).get("SPDisplaysDataType", [])
    except (json.JSONDecodeError, AttributeError) as error:
        probe.note(f"could not parse system_profiler output: {error}")
        return (), GPU_UNAVAILABLE

    gpus = tuple(_gpu_from_entry(entry, memory) for entry in entries if isinstance(entry, dict))
    return gpus, GPU_DETECTED if gpus else GPU_NONE_FOUND
