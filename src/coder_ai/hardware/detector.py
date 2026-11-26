"""Build a HardwareProfile by dispatching to the platform detectors."""

import os
import platform
import shutil
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import coder_ai
from coder_ai.hardware.models import (
    GPU_UNAVAILABLE,
    CPUInfo,
    HardwareProfile,
    MemoryInfo,
    OSInfo,
    RuntimeInfo,
    StorageInfo,
)
from coder_ai.hardware.platforms import linux, macos, windows
from coder_ai.hardware.platforms.common import normalize_architecture
from coder_ai.hardware.probe import Probe

DiskUsage = Callable[[Path], tuple[int, int, int]]

PLATFORM_MODULES: dict[str, ModuleType] = {
    "Darwin": macos,
    "Linux": linux,
    "Windows": windows,
}
OS_NAMES = {"Darwin": "macOS", "Linux": "Linux", "Windows": "Windows"}
LINUX_SERVICE_MODELS = Path("/usr/share/ollama/.ollama/models")


def display_path(path: Path | str) -> str:
    """Show a path with the home directory as ~ so usernames are not exposed."""
    path = Path(path)
    try:
        return str(Path("~") / path.relative_to(Path.home()))
    except ValueError:
        return str(path)


def ollama_models_path(system: str, probe: Probe) -> Path:
    """Return where Ollama stores models for this user, by Ollama's defaults."""
    custom = probe.environ.get("OLLAMA_MODELS", "").strip()
    if custom:
        return Path(custom).expanduser()

    user_path = Path.home() / ".ollama" / "models"
    # The Linux install script runs Ollama as a service user with its own home.
    if system == "Linux" and not probe.exists(user_path) and probe.exists(LINUX_SERVICE_MODELS):
        return LINUX_SERVICE_MODELS
    return user_path


def detect_storage(path: Path, probe: Probe, disk_usage: DiskUsage) -> StorageInfo:
    """Measure the filesystem holding path, or its nearest existing parent."""
    exists = probe.exists(path)
    measured = next((parent for parent in (path, *path.parents) if probe.exists(parent)), None)
    total = free = None
    if measured is not None:
        try:
            total, _, free = disk_usage(measured)
        except OSError as error:
            probe.note(f"could not measure disk space at {display_path(measured)}: {error}")

    return StorageInfo(
        path=display_path(path),
        exists=exists,
        measured_path=display_path(measured) if measured is not None else None,
        total_bytes=total,
        free_bytes=free,
    )


def detect_runtime() -> RuntimeInfo:
    """Describe the running Python interpreter and package location."""
    return RuntimeInfo(
        python_version=platform.python_version(),
        python_implementation=platform.python_implementation(),
        python_executable=display_path(sys.executable),
        package_location=display_path(Path(coder_ai.__file__).resolve().parent),
        virtual_environment=sys.prefix != sys.base_prefix,
    )


def detect_hardware(
    system: str | None = None,
    machine: str | None = None,
    kernel: str | None = None,
    probe: Probe | None = None,
    disk_usage: DiskUsage = shutil.disk_usage,
) -> HardwareProfile:
    """Detect hardware read-only and return a structured profile."""
    system = platform.system() if system is None else system
    machine = platform.machine() if machine is None else machine
    kernel = platform.release() if kernel is None else kernel
    probe = Probe() if probe is None else probe
    module = PLATFORM_MODULES.get(system)

    if module is None:
        probe.note(f"hardware detection is not implemented for {system or 'this OS'}")
        architecture = normalize_architecture(machine)
        os_info = OSInfo(system or None, None, kernel or None, architecture, machine or None, None)
        cpu = CPUInfo(None, None, architecture, None, os.cpu_count())
        memory = MemoryInfo(None, None, None, None)
        gpus, gpu_status = (), GPU_UNAVAILABLE
    else:
        architecture, translated = module.hardware_architecture(probe, machine)
        os_info = OSInfo(
            name=OS_NAMES[system],
            version=module.os_version(probe),
            kernel=kernel or None,
            architecture=architecture,
            machine=machine or None,
            translated=translated,
        )
        cpu = module.detect_cpu(probe, architecture)
        if cpu.logical_cores is None and os.cpu_count():
            cpu = CPUInfo(cpu.vendor, cpu.model, cpu.architecture,
                          cpu.physical_cores, os.cpu_count())
        memory = module.detect_memory(probe)
        gpus, gpu_status = module.detect_gpus(probe, memory)

    storage = detect_storage(ollama_models_path(system, probe), probe, disk_usage)
    return HardwareProfile(
        os=os_info,
        cpu=cpu,
        memory=memory,
        gpus=gpus,
        gpu_detection=gpu_status,
        storage=storage,
        runtime=detect_runtime(),
        notes=tuple(probe.notes),
    )
