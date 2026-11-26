"""Detect hardware on Windows with the registry, CIM and the Win32 API."""

import json
import platform
from collections.abc import Callable, Iterable
from typing import Protocol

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
    known_vendor,
    normalize_architecture,
    normalize_vendor,
    parse_int,
)
from coder_ai.hardware.probe import Probe

CPU_KEY = r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"
ENVIRONMENT_KEY = r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"
DISPLAY_CLASS_KEY = (
    r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
)
_VIRTUAL_ADAPTERS = ("basic display", "basic render", "remote display", "indirect display")
_CORE_QUERY = (
    "Get-CimInstance Win32_Processor | "
    "Select-Object NumberOfCores,NumberOfLogicalProcessors | ConvertTo-Json -Compress"
)


class Registry(Protocol):
    """Read-only access to HKEY_LOCAL_MACHINE."""

    def values(self, path: str) -> dict[str, object] | None:
        """Return a key's values, or None if it cannot be opened."""

    def subkeys(self, path: str) -> list[str]:
        """Return a key's subkey names, or an empty list."""


class WinRegistry:
    """Read HKEY_LOCAL_MACHINE with winreg, opening keys read-only."""

    def values(self, path: str) -> dict[str, object] | None:
        """Return a key's values, or None if it cannot be opened."""
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0, winreg.KEY_READ) as key:
                count = winreg.QueryInfoKey(key)[1]
                return {name: value for name, value, _ in
                        (winreg.EnumValue(key, index) for index in range(count))}
        except OSError:
            return None

    def subkeys(self, path: str) -> list[str]:
        """Return a key's subkey names, or an empty list."""
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0, winreg.KEY_READ) as key:
                return [winreg.EnumKey(key, index)
                        for index in range(winreg.QueryInfoKey(key)[0])]
        except OSError:
            return []


def _registry(probe: Probe) -> Registry:
    """Return the probe's registry, defaulting to the real one."""
    if probe.registry is None:
        probe.registry = WinRegistry()
    return probe.registry  # type: ignore[return-value]


def os_version(probe: Probe) -> str | None:
    """Return the Windows release and build, such as '11 (10.0.26100)'."""
    release, version = platform.release(), platform.version()
    if release and version:
        return f"{release} ({version})"
    return release or version or None


def hardware_architecture(probe: Probe, machine: str | None) -> tuple[str | None, bool | None]:
    """Return the native architecture and whether Python runs emulated."""
    values = _registry(probe).values(ENVIRONMENT_KEY) or {}
    native = normalize_architecture(str(values.get("PROCESSOR_ARCHITECTURE") or "")) or None
    process = normalize_architecture(machine)
    if native is None:
        return process, None
    return native, process is not None and native != process


def _core_counts(probe: Probe) -> tuple[int | None, int | None]:
    """Return summed physical and logical cores from Win32_Processor."""
    output = probe.run("powershell", "-NoProfile", "-NonInteractive", "-Command",
                       _CORE_QUERY, timeout=20.0)
    try:
        data = json.loads(output) if output else None
    except json.JSONDecodeError:
        probe.note("could not parse Win32_Processor output")
        data = None
    if data is None:
        return None, None

    sockets = [item for item in (data if isinstance(data, list) else [data])
               if isinstance(item, dict)]
    return (
        _sum_known(parse_int(item.get("NumberOfCores")) for item in sockets),
        _sum_known(parse_int(item.get("NumberOfLogicalProcessors")) for item in sockets),
    )


def _sum_known(values: Iterable[int | None]) -> int | None:
    """Sum the values, or return None if any is unknown or there are none."""
    numbers = list(values)
    if not numbers or any(number is None for number in numbers):
        return None
    return sum(number for number in numbers if number is not None)


def detect_cpu(probe: Probe, architecture: str | None) -> CPUInfo:
    """Return CPU details from the registry and core counts from CIM."""
    values = _registry(probe).values(CPU_KEY)
    if values is None:
        probe.note("processor registry key is not readable; CPU model unknown")
        values = {}
    model = values.get("ProcessorNameString")
    physical, logical = _core_counts(probe)
    return CPUInfo(
        vendor=normalize_vendor(str(values.get("VendorIdentifier") or "")),
        model=str(model).strip() if model else None,
        architecture=architecture,
        physical_cores=physical,
        logical_cores=logical,
    )


def _global_memory_status() -> tuple[int, int] | None:
    """Return (total, available) physical memory from GlobalMemoryStatusEx."""
    import ctypes
    from ctypes import wintypes

    class MemoryStatusEx(ctypes.Structure):
        """Mirror the Win32 MEMORYSTATUSEX structure."""

        _fields_ = [
            ("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD),
            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    status = MemoryStatusEx()
    status.dwLength = ctypes.sizeof(MemoryStatusEx)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return None
    return status.ullTotalPhys, status.ullAvailPhys


def detect_memory(
    probe: Probe,
    memory_status: Callable[[], tuple[int, int] | None] | None = None,
) -> MemoryInfo:
    """Return total and available memory from GlobalMemoryStatusEx."""
    try:
        status = (memory_status or _global_memory_status)()
    except (OSError, AttributeError) as error:
        probe.note(f"GlobalMemoryStatusEx failed: {error}")
        status = None
    if status is None:
        return MemoryInfo(None, None, None, "GlobalMemoryStatusEx")
    total, available = status
    return MemoryInfo(total, available, total - available, "GlobalMemoryStatusEx")


def _adapter_memory(values: dict[str, object]) -> int | None:
    """Return dedicated adapter memory in bytes from driver registry values."""
    for name in ("HardwareInformation.qwMemorySize", "HardwareInformation.MemorySize"):
        value = values.get(name)
        if isinstance(value, bytes):
            value = int.from_bytes(value, "little")
        size = parse_int(value)
        if size:
            return size
    return None


def detect_gpus(probe: Probe, memory: MemoryInfo) -> tuple[tuple[GPUInfo, ...], str]:
    """Return display adapters from the registry and the detection status."""
    registry = _registry(probe)
    subkeys = [name for name in registry.subkeys(DISPLAY_CLASS_KEY) if name.isdigit()]
    if not subkeys:
        probe.note("display adapter registry key is not readable")
        return (), GPU_UNAVAILABLE

    gpus = []
    for name in subkeys:
        values = registry.values(rf"{DISPLAY_CLASS_KEY}\{name}")
        model = str((values or {}).get("DriverDesc") or "").strip()
        if not model or any(word in model.lower() for word in _VIRTUAL_ADAPTERS):
            continue
        vendor = known_vendor(model) or normalize_vendor(str(values.get("ProviderName") or ""))
        gpus.append(GPUInfo(
            vendor=vendor, model=model,
            kind=GPU_DISCRETE if vendor == "NVIDIA" else GPU_UNKNOWN,
            vram_bytes=_adapter_memory(values or {}), unified_memory=False,
            unified_memory_bytes=None, cores=None, acceleration=None,
            source="registry display adapter class",
        ))
    return tuple(gpus), GPU_DETECTED if gpus else GPU_NONE_FOUND
