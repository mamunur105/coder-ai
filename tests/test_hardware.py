"""Tests for hardware detection on macOS, Linux and Windows with mocked systems."""

import json
import subprocess
import unittest
from pathlib import Path
from unittest import mock

import audit_isolation  # noqa: F401  Keeps tests off the real audit journal.

from coder_ai.hardware import detect_hardware
from coder_ai.hardware.detector import display_path
from coder_ai.hardware.models import (
    GPU_DETECTED,
    GPU_DISCRETE,
    GPU_INTEGRATED,
    GPU_NONE_FOUND,
    GPU_UNAVAILABLE,
    GPU_UNKNOWN,
)
from coder_ai.hardware.platforms import windows
from coder_ai.hardware.probe import Probe
from coder_ai.hardware.report import format_profile

GIB = 1024**3


class FakeProbe(Probe):
    """Serve canned command output, files and paths instead of the real system."""

    def __init__(
        self,
        commands: dict[tuple[str, ...], str | Exception] | None = None,
        files: dict[str, str | Exception] | None = None,
        existing: tuple[str, ...] = (),
        environ: dict[str, str] | None = None,
        registry: object | None = None,
    ) -> None:
        """Store the fake system state."""
        super().__init__(runner=self._run, environ=environ or {}, registry=registry)
        self.commands = commands or {}
        self.files = files or {}
        self.existing = set(existing)
        self.calls: list[tuple[str, ...]] = []

    def _run(self, args: tuple[str, ...], timeout: float) -> str:
        """Return canned output, raise a canned error, or act as a missing command."""
        self.calls.append(tuple(args))
        result = self.commands.get(tuple(args), FileNotFoundError(args[0]))
        if isinstance(result, Exception):
            raise result
        return result

    def read(self, path: str | Path) -> str | None:
        """Return canned file contents, noting canned permission errors."""
        value = self.files.get(str(path))
        if isinstance(value, PermissionError):
            self.note(f"permission denied reading {path}")
            return None
        return value

    def glob(self, pattern: str) -> list[str]:
        """Return canned DRM card paths for the sysfs pattern."""
        prefix = pattern.rstrip("*")
        names = {path.split("/device/")[0] for path in self.files if path.startswith(prefix)}
        return sorted(names)

    def exists(self, path: str | Path) -> bool:
        """Return True for paths declared as existing."""
        return str(path) in self.existing


def fake_disk_usage(path: Path) -> tuple[int, int, int]:
    """Pretend every filesystem is 500 GiB with 200 GiB free."""
    return 500 * GIB, 300 * GIB, 200 * GIB


def missing_key(*args: str) -> subprocess.CalledProcessError:
    """Build the error sysctl raises for an unknown key."""
    return subprocess.CalledProcessError(1, list(args))


def sysctl(name: str) -> tuple[str, ...]:
    """Return the sysctl command tuple for a key."""
    return ("sysctl", "-n", name)


SYSTEM_PROFILER = ("system_profiler", "SPDisplaysDataType", "-json")
VM_STAT = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                                    21204.
Pages active:                                 351575.
Pages inactive:                               352252.
Pages speculative:                               366.
"""
APPLE_GPU_JSON = json.dumps({"SPDisplaysDataType": [{
    "_name": "Apple M2 Pro",
    "spdisplays_mtlgpufamilysupport": "spdisplays_metal4",
    "spdisplays_ndrvs": [{"_name": "Studio Display",
                          "_spdisplays_display-serial-number": "SERIAL-SECRET-123"}],
    "spdisplays_vendor": "sppci_vendor_Apple",
    "sppci_bus": "spdisplays_builtin",
    "sppci_cores": "16",
    "sppci_device_type": "spdisplays_gpu",
    "sppci_model": "Apple M2 Pro",
}]})


def apple_silicon_commands(**overrides: str | Exception) -> dict[tuple[str, ...], str | Exception]:
    """Return command output for an Apple Silicon Mac."""
    commands: dict[tuple[str, ...], str | Exception] = {
        sysctl("hw.optional.arm64"): "1\n",
        sysctl("sysctl.proc_translated"): "0\n",
        sysctl("machdep.cpu.brand_string"): "Apple M2 Pro\n",
        sysctl("hw.physicalcpu"): "10\n",
        sysctl("hw.logicalcpu"): "10\n",
        sysctl("hw.memsize"): f"{16 * GIB}\n",
        ("vm_stat",): VM_STAT,
        ("sw_vers", "-productVersion"): "15.1\n",
        SYSTEM_PROFILER: APPLE_GPU_JSON,
    }
    commands.update({tuple(key.split("|")): value for key, value in overrides.items()})
    return commands


def detect_mac(probe: FakeProbe, machine: str = "arm64"):
    """Run detection as macOS with a fake probe."""
    return detect_hardware("Darwin", machine, "24.1.0", probe, fake_disk_usage)


class MacOSTests(unittest.TestCase):
    """Verify macOS detection for Apple Silicon and Intel Macs."""

    def test_apple_silicon_profile(self) -> None:
        """Detect an Apple Silicon Mac with unified memory."""
        profile = detect_mac(FakeProbe(apple_silicon_commands()))

        self.assertEqual((profile.os.name, profile.os.version), ("macOS", "15.1"))
        self.assertEqual(profile.os.architecture, "arm64")
        self.assertFalse(profile.os.translated)
        self.assertEqual(profile.cpu.vendor, "Apple")
        self.assertEqual(profile.cpu.model, "Apple M2 Pro")
        self.assertEqual((profile.cpu.physical_cores, profile.cpu.logical_cores), (10, 10))
        self.assertEqual(profile.memory.total_bytes, 16 * GIB)
        self.assertEqual(profile.memory.available_bytes, (21204 + 352252 + 366) * 16384)
        self.assertEqual(profile.memory.used_bytes, 16 * GIB - (21204 + 352252 + 366) * 16384)

        self.assertEqual(profile.gpu_detection, GPU_DETECTED)
        (gpu,) = profile.gpus
        self.assertEqual((gpu.vendor, gpu.model, gpu.kind), ("Apple", "Apple M2 Pro", GPU_INTEGRATED))
        self.assertTrue(gpu.unified_memory)
        self.assertEqual(gpu.unified_memory_bytes, 16 * GIB)
        self.assertIsNone(gpu.vram_bytes, "unified memory must not be reported as VRAM")
        self.assertEqual((gpu.cores, gpu.acceleration), (16, "Metal 4"))
        self.assertEqual(profile.notes, ())

    def test_display_serial_numbers_are_never_collected(self) -> None:
        """Ignore attached-display data, which includes serial numbers."""
        profile = detect_mac(FakeProbe(apple_silicon_commands()))
        self.assertNotIn("SERIAL-SECRET-123", json.dumps(profile.to_dict()))
        self.assertNotIn("Studio Display", json.dumps(profile.to_dict()))

    def test_rosetta_reports_native_arm64(self) -> None:
        """Report arm64 hardware when Python runs as x86_64 under Rosetta."""
        commands = apple_silicon_commands(**{"sysctl|-n|sysctl.proc_translated": "1\n"})
        profile = detect_mac(FakeProbe(commands), machine="x86_64")
        self.assertEqual(profile.os.architecture, "arm64")
        self.assertEqual(profile.os.machine, "x86_64")
        self.assertTrue(profile.os.translated)
        self.assertIn("emulated as x86_64", format_profile(profile))

    def test_intel_mac_with_discrete_gpu(self) -> None:
        """Detect an Intel Mac with integrated and discrete GPUs."""
        gpus = json.dumps({"SPDisplaysDataType": [
            {"sppci_model": "Intel UHD Graphics 630", "spdisplays_vendor": "Intel",
             "sppci_bus": "spdisplays_builtin", "spdisplays_vram_shared": "1536 MB",
             "spdisplays_mtlgpufamilysupport": "spdisplays_metal3"},
            {"sppci_model": "AMD Radeon Pro 5500M", "spdisplays_vendor": "sppci_vendor_amd",
             "sppci_bus": "spdisplays_pcie_device", "spdisplays_vram": "8 GB"},
        ]})
        commands = apple_silicon_commands(**{
            "sysctl|-n|hw.optional.arm64": missing_key("sysctl"),
            "sysctl|-n|sysctl.proc_translated": missing_key("sysctl"),
            "sysctl|-n|machdep.cpu.vendor": "GenuineIntel\n",
            "sysctl|-n|machdep.cpu.brand_string": "Intel(R) Core(TM) i9-9880H CPU @ 2.30GHz\n",
            "sysctl|-n|hw.physicalcpu": "8\n",
            "sysctl|-n|hw.logicalcpu": "16\n",
            "system_profiler|SPDisplaysDataType|-json": gpus,
        })
        profile = detect_mac(FakeProbe(commands), machine="x86_64")

        self.assertEqual(profile.os.architecture, "x86_64")
        self.assertFalse(profile.os.translated)
        self.assertEqual(profile.cpu.vendor, "Intel")
        self.assertEqual((profile.cpu.physical_cores, profile.cpu.logical_cores), (8, 16))
        intel, amd = profile.gpus
        self.assertEqual((intel.kind, intel.vram_bytes, intel.unified_memory),
                         (GPU_INTEGRATED, None, False))
        self.assertEqual(intel.acceleration, "Metal 3")
        self.assertEqual((amd.vendor, amd.kind, amd.vram_bytes), ("AMD", GPU_DISCRETE, 8 * GIB))
        # Missing Apple Silicon-only keys are expected on Intel and must not be noted.
        self.assertEqual(profile.notes, ())

    def test_missing_system_profiler(self) -> None:
        """Report GPU detection as unavailable, not as 'no GPU'."""
        commands = apple_silicon_commands()
        del commands[SYSTEM_PROFILER]
        profile = detect_mac(FakeProbe(commands))
        self.assertEqual((profile.gpus, profile.gpu_detection), ((), GPU_UNAVAILABLE))
        self.assertIn("`system_profiler` is not available", profile.notes)
        self.assertEqual(profile.memory.total_bytes, 16 * GIB)

    def test_unparseable_system_profiler_output(self) -> None:
        """Treat invalid JSON as unavailable GPU information."""
        commands = apple_silicon_commands(**{"system_profiler|SPDisplaysDataType|-json": "{oops"})
        profile = detect_mac(FakeProbe(commands))
        self.assertEqual(profile.gpu_detection, GPU_UNAVAILABLE)
        self.assertTrue(any("could not parse" in note for note in profile.notes))

    def test_no_gpus_listed(self) -> None:
        """Report none_found when system_profiler lists no GPUs."""
        commands = apple_silicon_commands(**{"system_profiler|SPDisplaysDataType|-json":
                                             '{"SPDisplaysDataType": []}'})
        profile = detect_mac(FakeProbe(commands))
        self.assertEqual(profile.gpu_detection, GPU_NONE_FOUND)

    def test_missing_vm_stat_leaves_available_unknown(self) -> None:
        """Keep total memory but report available and used as unknown."""
        commands = apple_silicon_commands()
        del commands[("vm_stat",)]
        profile = detect_mac(FakeProbe(commands))
        self.assertEqual(profile.memory.total_bytes, 16 * GIB)
        self.assertIsNone(profile.memory.available_bytes)
        self.assertIsNone(profile.memory.used_bytes)

    def test_command_timeout_is_noted(self) -> None:
        """Record a timeout instead of hanging or crashing."""
        commands = apple_silicon_commands(**{"system_profiler|SPDisplaysDataType|-json":
                                             subprocess.TimeoutExpired("system_profiler", 30)})
        profile = detect_mac(FakeProbe(commands))
        self.assertEqual(profile.gpu_detection, GPU_UNAVAILABLE)
        self.assertIn("`system_profiler` timed out after 30s", profile.notes)

    def test_all_commands_missing(self) -> None:
        """Return unknown values instead of failing when nothing is available."""
        profile = detect_mac(FakeProbe({}), machine="arm64")
        self.assertIsNone(profile.cpu.model)
        self.assertIsNone(profile.cpu.physical_cores)
        self.assertIsNotNone(profile.cpu.logical_cores)  # falls back to os.cpu_count()
        self.assertIsNone(profile.memory.total_bytes)
        self.assertEqual(profile.gpu_detection, GPU_UNAVAILABLE)
        self.assertIn("unknown", format_profile(profile))


LINUX_CPUINFO_X86 = "\n\n".join(
    f"processor\t: {index}\nvendor_id\t: GenuineIntel\n"
    f"model name\t: Intel(R) Core(TM) i5-8250U CPU @ 1.60GHz\n"
    f"physical id\t: 0\ncore id\t\t: {index // 2}"
    for index in range(4)
) + "\n"
LINUX_MEMINFO = "MemTotal:       32768000 kB\nMemFree:  1000 kB\nMemAvailable:   16384000 kB\n"
OS_RELEASE = 'NAME="Ubuntu"\nPRETTY_NAME="Ubuntu 24.04.1 LTS"\nID=ubuntu\n'
NVIDIA_SMI = ("nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits")


def detect_linux(probe: FakeProbe, machine: str = "x86_64"):
    """Run detection as Linux with a fake probe."""
    return detect_hardware("Linux", machine, "6.8.0", probe, fake_disk_usage)


def linux_files(**extra: str | Exception) -> dict[str, str | Exception]:
    """Return /proc and /etc files for a typical x86 Linux machine."""
    files: dict[str, str | Exception] = {
        "/etc/os-release": OS_RELEASE,
        "/proc/cpuinfo": LINUX_CPUINFO_X86,
        "/proc/meminfo": LINUX_MEMINFO,
    }
    files.update(extra)
    return files


class LinuxTests(unittest.TestCase):
    """Verify Linux detection from /proc, /sys and GPU tools."""

    def test_x86_with_nvidia_gpu(self) -> None:
        """Detect an Intel CPU with hyper-threading and an NVIDIA GPU."""
        files = linux_files(**{"/sys/class/drm/card0/device/vendor": "0x10de\n"})
        probe = FakeProbe({NVIDIA_SMI: "NVIDIA GeForce RTX 4090, 24564\n"}, files,
                          existing=("/sys/class/drm",))
        profile = detect_linux(probe)

        self.assertEqual(profile.os.version, "Ubuntu 24.04.1 LTS")
        self.assertEqual(profile.cpu.vendor, "Intel")
        self.assertEqual((profile.cpu.physical_cores, profile.cpu.logical_cores), (2, 4))
        self.assertEqual(profile.memory.total_bytes, 32768000 * 1024)
        self.assertEqual(profile.memory.available_bytes, 16384000 * 1024)
        (gpu,) = profile.gpus  # the sysfs NVIDIA entry is not duplicated
        self.assertEqual((gpu.vendor, gpu.model, gpu.kind), ("NVIDIA", "NVIDIA GeForce RTX 4090", GPU_DISCRETE))
        self.assertEqual(gpu.vram_bytes, 24564 * 1024**2)
        self.assertEqual(gpu.acceleration, "CUDA")
        self.assertFalse(gpu.unified_memory)

    def test_amd_gpu_from_sysfs_and_lspci(self) -> None:
        """Read AMD VRAM from sysfs and the model from lspci."""
        files = linux_files(**{
            "/sys/class/drm/card1/device/vendor": "0x1002\n",
            "/sys/class/drm/card1/device/uevent": "DRIVER=amdgpu\nPCI_SLOT_NAME=0000:03:00.0\n",
            "/sys/class/drm/card1/device/mem_info_vram_total": f"{16 * GIB}\n",
            "/sys/class/drm/card1-DP-1/device/vendor": "0x1002\n",
        })
        lspci = ('03:00.0 "VGA compatible controller" "Advanced Micro Devices, Inc. [AMD/ATI]" '
                 '"Navi 21 [Radeon RX 6800/6800 XT / 6900 XT]" -rc1 "Sapphire" "Nitro+"\n')
        probe = FakeProbe({("lspci", "-mm", "-s", "0000:03:00.0"): lspci}, files,
                          existing=("/sys/class/drm",))
        profile = detect_linux(probe)

        (gpu,) = profile.gpus  # connector entries such as card1-DP-1 are ignored
        self.assertEqual(gpu.vendor, "AMD")
        self.assertEqual(gpu.model, "Navi 21 [Radeon RX 6800/6800 XT / 6900 XT]")
        self.assertEqual(gpu.vram_bytes, 16 * GIB)
        self.assertEqual(gpu.kind, GPU_UNKNOWN)

    def test_nvidia_without_driver_tools(self) -> None:
        """List an NVIDIA GPU from sysfs but leave its VRAM unknown."""
        files = linux_files(**{"/sys/class/drm/card0/device/vendor": "0x10de\n"})
        profile = detect_linux(FakeProbe({}, files, existing=("/sys/class/drm",)))
        (gpu,) = profile.gpus
        self.assertEqual((gpu.vendor, gpu.vram_bytes), ("NVIDIA", None))
        self.assertTrue(any("nvidia-smi is unavailable" in note for note in profile.notes))

    def test_arm_board_without_core_ids(self) -> None:
        """Handle ARM cpuinfo without vendor_id or core ids."""
        cpuinfo = ("processor\t: 0\nCPU implementer\t: 0x41\n\nprocessor\t: 1\n"
                   "CPU implementer\t: 0x41\n\nHardware\t: BCM2835\n"
                   "Model\t\t: Raspberry Pi 4 Model B Rev 1.4\n")
        probe = FakeProbe({}, linux_files(**{"/proc/cpuinfo": cpuinfo}),
                          existing=("/sys/class/drm",))
        profile = detect_linux(probe, machine="aarch64")

        self.assertEqual(profile.os.architecture, "arm64")
        self.assertEqual(profile.cpu.vendor, "ARM")
        self.assertEqual(profile.cpu.model, "Raspberry Pi 4 Model B Rev 1.4")
        self.assertEqual(profile.cpu.logical_cores, 2)
        self.assertIsNone(profile.cpu.physical_cores)
        self.assertEqual(profile.gpu_detection, GPU_NONE_FOUND)

    def test_container_without_proc_or_sys(self) -> None:
        """Report unknown values and unavailable GPU detection in a bare container."""
        profile = detect_linux(FakeProbe({}, {}))
        self.assertIsNone(profile.cpu.model)
        self.assertIsNone(profile.memory.total_bytes)
        self.assertEqual(profile.gpu_detection, GPU_UNAVAILABLE)
        self.assertTrue(any("/sys/class/drm is unavailable" in note for note in profile.notes))

    def test_permission_denied_reading_proc(self) -> None:
        """Note permission errors and continue with unknown values."""
        files = linux_files(**{"/proc/cpuinfo": PermissionError()})
        profile = detect_linux(FakeProbe({}, files, existing=("/sys/class/drm",)))
        self.assertIsNone(profile.cpu.model)
        self.assertIn("permission denied reading /proc/cpuinfo", profile.notes)
        self.assertEqual(profile.memory.total_bytes, 32768000 * 1024)

    def test_ollama_service_model_path(self) -> None:
        """Use the Linux service user's model directory when it is the one that exists."""
        service = "/usr/share/ollama/.ollama/models"
        probe = FakeProbe({}, linux_files(), existing=("/sys/class/drm", service, "/"))
        profile = detect_linux(probe)
        self.assertEqual(profile.storage.path, service)
        self.assertTrue(profile.storage.exists)


class FakeRegistry:
    """Serve canned HKEY_LOCAL_MACHINE values."""

    def __init__(self, keys: dict[str, dict[str, object]]) -> None:
        """Store registry keys by path."""
        self.keys = keys

    def values(self, path: str) -> dict[str, object] | None:
        """Return the values of a canned key."""
        return self.keys.get(path)

    def subkeys(self, path: str) -> list[str]:
        """Return direct children of a canned key."""
        prefix = path + "\\"
        return sorted({key[len(prefix):].split("\\")[0] for key in self.keys if key.startswith(prefix)})


POWERSHELL = ("powershell", "-NoProfile", "-NonInteractive", "-Command", windows._CORE_QUERY)
DISPLAY = windows.DISPLAY_CLASS_KEY


def windows_registry(architecture: str = "AMD64") -> FakeRegistry:
    """Return registry data for a laptop with Intel and NVIDIA graphics."""
    return FakeRegistry({
        windows.CPU_KEY: {"ProcessorNameString": "12th Gen Intel(R) Core(TM) i7-12700H  ",
                          "VendorIdentifier": "GenuineIntel"},
        windows.ENVIRONMENT_KEY: {"PROCESSOR_ARCHITECTURE": architecture},
        rf"{DISPLAY}\0000": {"DriverDesc": "NVIDIA GeForce RTX 3060 Laptop GPU",
                              "ProviderName": "NVIDIA",
                              "HardwareInformation.qwMemorySize": 6 * GIB},
        rf"{DISPLAY}\0001": {"DriverDesc": "Intel(R) Iris(R) Xe Graphics",
                              "ProviderName": "Intel Corporation",
                              "HardwareInformation.MemorySize": (128 * 1024**2).to_bytes(4, "little")},
        rf"{DISPLAY}\0002": {"DriverDesc": "Microsoft Basic Display Adapter"},
        rf"{DISPLAY}\Properties": {},
    })


def detect_windows(probe: FakeProbe, machine: str = "AMD64", memory=(32 * GIB, 20 * GIB)):
    """Run detection as Windows with a fake probe and memory status."""
    with mock.patch.object(windows, "_global_memory_status", return_value=memory), \
         mock.patch.object(windows.platform, "release", return_value="11"), \
         mock.patch.object(windows.platform, "version", return_value="10.0.26100"):
        return detect_hardware("Windows", machine, "11", probe, fake_disk_usage)


class WindowsTests(unittest.TestCase):
    """Verify Windows detection from the registry, CIM and Win32 API."""

    def test_intel_laptop_with_nvidia_gpu(self) -> None:
        """Detect CPU, memory and both GPUs, skipping virtual adapters."""
        probe = FakeProbe({POWERSHELL: '{"NumberOfCores":14,"NumberOfLogicalProcessors":20}'},
                          registry=windows_registry())
        profile = detect_windows(probe)

        self.assertEqual((profile.os.name, profile.os.version), ("Windows", "11 (10.0.26100)"))
        self.assertEqual(profile.os.architecture, "x86_64")
        self.assertFalse(profile.os.translated)
        self.assertEqual(profile.cpu.vendor, "Intel")
        self.assertEqual(profile.cpu.model, "12th Gen Intel(R) Core(TM) i7-12700H")
        self.assertEqual((profile.cpu.physical_cores, profile.cpu.logical_cores), (14, 20))
        self.assertEqual((profile.memory.total_bytes, profile.memory.available_bytes),
                         (32 * GIB, 20 * GIB))
        self.assertEqual(profile.memory.used_bytes, 12 * GIB)

        nvidia, intel = profile.gpus
        self.assertEqual((nvidia.vendor, nvidia.kind, nvidia.vram_bytes), ("NVIDIA", GPU_DISCRETE, 6 * GIB))
        self.assertEqual((intel.vendor, intel.kind, intel.vram_bytes), ("Intel", GPU_UNKNOWN, 128 * 1024**2))
        self.assertNotIn("Microsoft", [gpu.vendor for gpu in profile.gpus])

    def test_x64_python_on_arm64_windows(self) -> None:
        """Report native arm64 when an x64 Python runs under emulation."""
        probe = FakeProbe({}, registry=windows_registry(architecture="ARM64"))
        profile = detect_windows(probe, machine="AMD64")
        self.assertEqual(profile.os.architecture, "arm64")
        self.assertTrue(profile.os.translated)

    def test_multi_socket_core_counts_are_summed(self) -> None:
        """Sum cores across processor sockets."""
        output = json.dumps([{"NumberOfCores": 8, "NumberOfLogicalProcessors": 16}] * 2)
        profile = detect_windows(FakeProbe({POWERSHELL: output}, registry=windows_registry()))
        self.assertEqual((profile.cpu.physical_cores, profile.cpu.logical_cores), (16, 32))

    def test_missing_powershell_and_registry(self) -> None:
        """Return unknown values when PowerShell and registry keys are unavailable."""
        profile = detect_windows(FakeProbe({}, registry=FakeRegistry({})), memory=None)
        self.assertIsNone(profile.cpu.model)
        self.assertIsNone(profile.cpu.physical_cores)
        self.assertIsNone(profile.memory.total_bytes)
        self.assertEqual(profile.gpu_detection, GPU_UNAVAILABLE)
        self.assertIn("`powershell` is not available", profile.notes)

    def test_memory_api_failure_is_noted(self) -> None:
        """Note a failing Win32 memory call instead of crashing."""
        probe = FakeProbe({}, registry=windows_registry())
        with mock.patch.object(windows, "_global_memory_status", side_effect=OSError("denied")):
            memory = windows.detect_memory(probe)
        self.assertIsNone(memory.total_bytes)
        self.assertTrue(any("GlobalMemoryStatusEx failed" in note for note in probe.notes))


class DetectorTests(unittest.TestCase):
    """Verify cross-platform parts of the profile."""

    def test_unsupported_os(self) -> None:
        """Return a partial profile with a note on unsupported systems."""
        profile = detect_hardware("FreeBSD", "amd64", "14.0", FakeProbe(), fake_disk_usage)
        self.assertEqual(profile.os.architecture, "x86_64")
        self.assertEqual(profile.gpu_detection, GPU_UNAVAILABLE)
        self.assertTrue(any("not implemented for FreeBSD" in note for note in profile.notes))

    def test_custom_ollama_models_path_not_created_yet(self) -> None:
        """Measure the nearest existing parent of a missing model directory."""
        probe = FakeProbe(apple_silicon_commands(), environ={"OLLAMA_MODELS": "/data/ollama/models"},
                          existing=("/data", "/"))
        profile = detect_mac(probe)
        self.assertEqual(profile.storage.path, "/data/ollama/models")
        self.assertFalse(profile.storage.exists)
        self.assertEqual(profile.storage.measured_path, "/data")
        self.assertEqual(profile.storage.free_bytes, 200 * GIB)

    def test_disk_usage_error_is_noted(self) -> None:
        """Leave storage unknown when the filesystem cannot be measured."""
        probe = FakeProbe(apple_silicon_commands(), environ={"OLLAMA_MODELS": "/data"},
                          existing=("/data",))

        def failing(path: Path) -> tuple[int, int, int]:
            """Simulate a permission error from statvfs."""
            raise PermissionError("denied")

        profile = detect_hardware("Darwin", "arm64", "24.1.0", probe, failing)
        self.assertIsNone(profile.storage.free_bytes)
        self.assertTrue(any("could not measure disk space" in note for note in profile.notes))

    def test_paths_hide_the_home_directory(self) -> None:
        """Show home-relative paths so the username is not exposed."""
        self.assertEqual(display_path(Path.home() / ".ollama" / "models"),
                         str(Path("~") / ".ollama" / "models"))
        profile = detect_mac(FakeProbe(apple_silicon_commands()))
        self.assertNotIn(str(Path.home()), json.dumps(profile.to_dict()))

    def test_json_is_complete_and_uses_null_for_unknown(self) -> None:
        """Serialize every section, with unknown values as null."""
        commands = apple_silicon_commands()
        del commands[("vm_stat",)]
        data = json.loads(json.dumps(detect_mac(FakeProbe(commands)).to_dict()))
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(set(data), {"os", "cpu", "memory", "gpus", "gpu_detection",
                                     "storage", "runtime", "notes", "schema_version"})
        self.assertIsNone(data["memory"]["available_bytes"])
        self.assertEqual(data["gpus"][0]["unified_memory_bytes"], 16 * GIB)

    def test_real_detection_is_read_only_and_serializable(self) -> None:
        """Run real detection on this machine without errors."""
        profile = detect_hardware()
        json.dumps(profile.to_dict())
        self.assertIn(profile.gpu_detection, (GPU_DETECTED, GPU_NONE_FOUND, GPU_UNAVAILABLE))


class ProbeTests(unittest.TestCase):
    """Verify the real Probe handles failures without raising."""

    def test_permission_denied_command(self) -> None:
        """Note commands that cannot be executed."""
        def runner(args, timeout):
            """Simulate an unexecutable binary."""
            raise PermissionError(args[0])

        probe = Probe(runner=runner)
        self.assertIsNone(probe.run("sysctl", "-n", "hw.memsize"))
        self.assertEqual(probe.notes, ["permission denied running `sysctl`"])

    def test_quiet_failures_are_not_noted(self) -> None:
        """Skip notes for optional probes."""
        probe = Probe(runner=lambda args, timeout: (_ for _ in ()).throw(FileNotFoundError()))
        self.assertIsNone(probe.run("nvidia-smi", quiet=True))
        self.assertEqual(probe.notes, [])

    def test_unreadable_file(self) -> None:
        """Note files that exist but cannot be read."""
        probe = Probe()
        with mock.patch.object(Path, "read_text", side_effect=PermissionError("denied")):
            self.assertIsNone(probe.read("/proc/cpuinfo"))
        self.assertEqual(probe.notes, ["permission denied reading /proc/cpuinfo"])

    def test_missing_file_is_silent(self) -> None:
        """Return None without a note for files that do not exist."""
        probe = Probe()
        self.assertIsNone(probe.read("/definitely/not/here"))
        self.assertEqual(probe.notes, [])

    def test_real_runner_never_uses_a_shell(self) -> None:
        """Pass arguments as a list with a timeout and no shell."""
        with mock.patch("coder_ai.hardware.probe.subprocess.run") as run:
            run.return_value.stdout = "ok"
            Probe().run("sysctl", "-n", "hw.memsize", timeout=5)
        args, kwargs = run.call_args
        self.assertEqual(args[0], ["sysctl", "-n", "hw.memsize"])
        self.assertEqual(kwargs["timeout"], 5)
        self.assertNotIn("shell", kwargs)


class ReportTests(unittest.TestCase):
    """Verify the text report."""

    def test_report_lists_required_sections(self) -> None:
        """Include OS, architecture, CPU, RAM, GPU, storage and Python."""
        models = str(Path.home() / ".ollama" / "models")
        text = format_profile(detect_mac(FakeProbe(apple_silicon_commands(), existing=(models,))))
        for label in ("Operating system", "Architecture", "CPU", "CPU cores", "Memory",
                      "GPU", "GPU memory", "Model storage", "Python"):
            self.assertIn(label, text)
        self.assertIn("unified memory, shared with the CPU (16.0 GiB total)", text)
        self.assertIn("200.0 GiB free of 500.0 GiB", text)

    def test_report_numbers_multiple_gpus_and_states(self) -> None:
        """Number GPUs and explain missing GPU data."""
        probe = FakeProbe({POWERSHELL: '{"NumberOfCores":1,"NumberOfLogicalProcessors":1}'},
                          registry=windows_registry())
        text = format_profile(detect_windows(probe))
        self.assertIn("GPU 1", text)
        self.assertIn("6.0 GiB dedicated VRAM", text)

        commands = apple_silicon_commands()
        del commands[SYSTEM_PROFILER]
        text = format_profile(detect_mac(FakeProbe(commands)))
        self.assertIn("could not be detected", text)
        self.assertIn("free space unknown at ~/.ollama/models", text)


if __name__ == "__main__":
    unittest.main()
