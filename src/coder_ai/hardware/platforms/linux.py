"""Detect hardware on Linux with /proc, /sys, nvidia-smi and lspci."""

import re
import shlex
from pathlib import PurePosixPath

from coder_ai.hardware.models import (
    GPU_DETECTED,
    GPU_DISCRETE,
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
)
from coder_ai.hardware.probe import Probe

_PCI_VENDORS = {"0x10de": "NVIDIA", "0x1002": "AMD", "0x8086": "Intel"}
_ARM_IMPLEMENTERS = {"0x41": "ARM", "0x51": "Qualcomm", "0x61": "Apple", "0x48": "HiSilicon"}
_DRM_CARD = re.compile(r"card\d+$")


def os_version(probe: Probe) -> str | None:
    """Return PRETTY_NAME from /etc/os-release, such as 'Ubuntu 24.04 LTS'."""
    text = probe.read("/etc/os-release") or probe.read("/usr/lib/os-release")
    match = re.search(r'^PRETTY_NAME="?([^"\n]*)"?', text or "", re.MULTILINE)
    return match.group(1).strip() if match else None


def hardware_architecture(probe: Probe, machine: str | None) -> tuple[str | None, bool | None]:
    """Return the architecture reported by the kernel; emulation is not detected."""
    return normalize_architecture(machine), None


def _cpuinfo_blocks(text: str) -> list[dict[str, str]]:
    """Split /proc/cpuinfo into one key/value dict per processor block."""
    blocks = []
    for chunk in re.split(r"\n\s*\n", text.strip()):
        block = {}
        for line in chunk.splitlines():
            key, sep, value = line.partition(":")
            if sep:
                block[key.strip()] = value.strip()
        if block:
            blocks.append(block)
    return blocks


def detect_cpu(probe: Probe, architecture: str | None) -> CPUInfo:
    """Return CPU vendor, model and core counts from /proc/cpuinfo."""
    text = probe.read("/proc/cpuinfo")
    if not text:
        probe.note("/proc/cpuinfo is not readable; CPU details unknown")
        return CPUInfo(None, None, architecture, None, None)

    blocks = _cpuinfo_blocks(text)
    processors = [block for block in blocks if "processor" in block]
    merged = {key: value for block in blocks for key, value in block.items()}

    vendor = normalize_vendor(merged.get("vendor_id"))
    if vendor is None and "CPU implementer" in merged:
        vendor = _ARM_IMPLEMENTERS.get(merged["CPU implementer"].lower())
    model = merged.get("model name") or merged.get("Model") or merged.get("Hardware")

    cores = {(block.get("physical id"), block.get("core id"))
             for block in processors if "core id" in block}
    if not cores:
        probe.note("physical core count is not reported by /proc/cpuinfo on this CPU")

    return CPUInfo(
        vendor=vendor,
        model=model,
        architecture=architecture,
        physical_cores=len(cores) or None,
        logical_cores=len(processors) or None,
    )


def detect_memory(probe: Probe) -> MemoryInfo:
    """Return total and available memory from /proc/meminfo."""
    text = probe.read("/proc/meminfo") or ""
    values = {}
    for name in ("MemTotal", "MemAvailable"):
        match = re.search(rf"^{name}:\s+(\d+) kB", text, re.MULTILINE)
        values[name] = int(match.group(1)) * 1024 if match else None

    total, available = values["MemTotal"], values["MemAvailable"]
    if total is None:
        probe.note("/proc/meminfo is not readable; memory size unknown")
    used = total - available if total is not None and available is not None else None
    return MemoryInfo(total, available, used, "/proc/meminfo (MemTotal, MemAvailable)")


def _nvidia_gpus(probe: Probe) -> list[GPUInfo]:
    """Return NVIDIA GPUs reported by nvidia-smi, if the driver is installed."""
    output = probe.run(
        "nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits",
        quiet=True,
    )
    gpus = []
    for line in (output or "").splitlines():
        name, _, memory_mib = (part.strip() for part in line.partition(","))
        if not name:
            continue
        mib = parse_int(memory_mib)
        gpus.append(GPUInfo(
            vendor="NVIDIA", model=name, kind=GPU_DISCRETE,
            vram_bytes=mib * 1024**2 if mib is not None else None,
            unified_memory=False, unified_memory_bytes=None, cores=None,
            acceleration="CUDA", source="nvidia-smi",
        ))
    return gpus


def _lspci_model(probe: Probe, slot: str | None) -> str | None:
    """Return the device name for a PCI slot from lspci, if available."""
    if not slot:
        return None
    output = probe.run("lspci", "-mm", "-s", slot, quiet=True)
    try:
        fields = shlex.split(output or "")
    except ValueError:
        return None
    return fields[3] if len(fields) > 3 else None


def _sysfs_gpus(probe: Probe, skip_nvidia: bool) -> list[GPUInfo]:
    """Return GPUs listed under /sys/class/drm."""
    gpus = []
    for card in probe.glob("/sys/class/drm/card*"):
        if not _DRM_CARD.search(card):
            continue
        device = PurePosixPath(card) / "device"
        vendor = _PCI_VENDORS.get((probe.read(device / "vendor") or "").strip().lower())
        if vendor is None or (skip_nvidia and vendor == "NVIDIA"):
            continue
        slot = re.search(r"^PCI_SLOT_NAME=(\S+)", probe.read(device / "uevent") or "",
                         re.MULTILINE)
        vram = parse_int(probe.read(device / "mem_info_vram_total"))
        gpus.append(GPUInfo(
            vendor=vendor, model=_lspci_model(probe, slot.group(1) if slot else None),
            kind=GPU_UNKNOWN, vram_bytes=vram or None, unified_memory=False,
            unified_memory_bytes=None, cores=None, acceleration=None,
            source="/sys/class/drm",
        ))
    return gpus


def detect_gpus(probe: Probe, memory: MemoryInfo) -> tuple[tuple[GPUInfo, ...], str]:
    """Return GPUs from nvidia-smi and sysfs, plus the detection status."""
    nvidia = _nvidia_gpus(probe)
    others = _sysfs_gpus(probe, skip_nvidia=bool(nvidia))
    if not nvidia and any(gpu.vendor == "NVIDIA" for gpu in others):
        probe.note("NVIDIA GPU found but nvidia-smi is unavailable; VRAM unknown")

    gpus = tuple(nvidia + others)
    if gpus:
        return gpus, GPU_DETECTED
    if not probe.exists("/sys/class/drm"):
        probe.note("/sys/class/drm is unavailable (for example in a container)")
        return (), GPU_UNAVAILABLE
    return (), GPU_NONE_FOUND
