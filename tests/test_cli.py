"""Tests for the command-line interface, setup and doctor commands."""

import contextlib
import importlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from importlib import metadata
from pathlib import Path
from unittest import mock

import httpx

import coder_ai
from coder_ai import cli
from coder_ai.config.settings import ConfigError, Settings
from coder_ai.hardware.models import (
    GPU_DETECTED,
    GPU_INTEGRATED,
    CPUInfo,
    GPUInfo,
    HardwareProfile,
    MemoryInfo,
    OSInfo,
    RuntimeInfo,
    StorageInfo,
)
from coder_ai.setup import doctor
from coder_ai.setup.initial import run_setup

REPO_ROOT = Path(__file__).resolve().parents[1]
GIB = 1024**3


def run_cli(*args: str) -> tuple[int, str, str]:
    """Run cli.main in-process and capture its exit code and output."""
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        try:
            code = cli.main(list(args))
        except SystemExit as exit_:
            code = exit_.code if isinstance(exit_.code, int) else 1
    return code, stdout.getvalue(), stderr.getvalue()


def fake_client(
    version: str | Exception = "0.40.18",
    models: tuple[str, ...] = ("qwen2.5-coder:7b",),
) -> mock.Mock:
    """Build a mock OllamaClient class with the given version and models."""
    instance = mock.Mock()
    instance.base_url = "http://localhost:11434"
    if isinstance(version, Exception):
        instance.version.side_effect = version
    else:
        instance.version.return_value = version
    instance.list_models.return_value = list(models)
    return mock.Mock(return_value=instance)


def sample_profile() -> HardwareProfile:
    """Build a fixed Apple Silicon hardware profile."""
    memory = MemoryInfo(16 * GIB, 6 * GIB, 10 * GIB, "test")
    return HardwareProfile(
        os=OSInfo("macOS", "15.1", "24.1.0", "arm64", "arm64", False),
        cpu=CPUInfo("Apple", "Apple M2 Pro", "arm64", 10, 10),
        memory=memory,
        gpus=(GPUInfo("Apple", "Apple M2 Pro", GPU_INTEGRATED, None, True, 16 * GIB,
                      16, "Metal 4", "test"),),
        gpu_detection=GPU_DETECTED,
        storage=StorageInfo("~/.ollama/models", True, "~/.ollama/models", 500 * GIB, 200 * GIB),
        runtime=RuntimeInfo("3.12.16", "CPython", "~/venv/bin/python", "~/src/coder_ai", True),
    )


def patch_hardware(test: unittest.TestCase) -> None:
    """Replace real hardware detection with the sample profile for one test."""
    patcher = mock.patch.object(doctor, "detect_hardware", return_value=sample_profile())
    patcher.start()
    test.addCleanup(patcher.stop)


class HardwareCommandTests(unittest.TestCase):
    """Verify the `coder hardware` command."""

    def run_hardware(self, *args: str) -> tuple[int, str]:
        """Run `coder hardware` with the sample profile."""
        with mock.patch("coder_ai.hardware.detect_hardware", return_value=sample_profile()):
            code, out, _ = run_cli("hardware", *args)
        return code, out

    def test_text_report(self) -> None:
        """Print a readable profile."""
        code, out = self.run_hardware()
        self.assertEqual(code, 0)
        for text in ("Operating system  macOS 15.1", "Architecture", "Apple M2 Pro",
                     "10 physical, 10 logical", "16.0 GiB total", "unified memory",
                     "200.0 GiB free of 500.0 GiB", "3.12.16"):
            self.assertIn(text, out)

    def test_json_output(self) -> None:
        """Print valid JSON with the full profile."""
        code, out = self.run_hardware("--json")
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(data["cpu"]["physical_cores"], 10)
        self.assertEqual(data["memory"]["total_bytes"], 16 * GIB)
        self.assertTrue(data["gpus"][0]["unified_memory"])
        self.assertIsNone(data["gpus"][0]["vram_bytes"])

    def test_help_lists_hardware(self) -> None:
        """Describe the hardware command and its --json option."""
        _, out, _ = run_cli("--help")
        self.assertIn("hardware", out)
        _, out, _ = run_cli("hardware", "--help")
        self.assertIn("--json", out)


class PackageTests(unittest.TestCase):
    """Verify the package imports and exposes a version."""

    def test_package_modules_import(self) -> None:
        """Import every package module without side effects."""
        for name in ("coder_ai.cli", "coder_ai.config.settings",
                     "coder_ai.core.ollama_client", "coder_ai.ui.app",
                     "coder_ai.setup.doctor", "coder_ai.setup.initial"):
            with self.subTest(module=name):
                importlib.import_module(name)

    def test_version_is_defined(self) -> None:
        """Expose a non-empty version string."""
        self.assertTrue(coder_ai.__version__)


class ArgumentTests(unittest.TestCase):
    """Verify --version, --help and default launching."""

    def test_version_output(self) -> None:
        """Print the program name and version."""
        code, out, _ = run_cli("--version")
        self.assertEqual(code, 0)
        self.assertIn(coder_ai.__version__, out)

    def test_help_lists_commands(self) -> None:
        """Describe setup and doctor in --help."""
        code, out, _ = run_cli("--help")
        self.assertEqual(code, 0)
        for text in ("setup", "doctor", "--version", "Ollama"):
            self.assertIn(text, out)

    def test_unknown_command_fails(self) -> None:
        """Reject unknown commands with a usage error."""
        code, _, err = run_cli("frobnicate")
        self.assertEqual(code, 2)
        self.assertIn("invalid choice", err)

    def test_no_command_launches_ui_with_loaded_settings(self) -> None:
        """Start the existing Textual app with the effective settings."""
        settings = Settings("http://gpu-box:11434", "llama3:8b")
        with (
            mock.patch.object(cli, "load_settings", return_value=settings),
            mock.patch("coder_ai.ui.app.CoderApp") as app_class,
        ):
            code, _, _ = run_cli()
        self.assertEqual(code, 0)
        app_class.assert_called_once_with(settings)
        app_class.return_value.run.assert_called_once_with()

    def test_invalid_config_does_not_launch_ui(self) -> None:
        """Fail closed with a clear message on a broken config."""
        with (
            mock.patch.object(cli, "load_settings", side_effect=ConfigError("bad host")),
            mock.patch("coder_ai.ui.app.CoderApp") as app_class,
        ):
            code, _, err = run_cli()
        self.assertEqual(code, 2)
        self.assertIn("bad host", err)
        app_class.assert_not_called()


class DoctorTests(unittest.TestCase):
    """Verify doctor never claims connectivity it has not confirmed."""

    def setUp(self) -> None:
        """Point doctor at an empty temporary config location."""
        self._tmp = tempfile.TemporaryDirectory()
        self.config = Path(self._tmp.name) / "config.toml"
        patch_hardware(self)

    def tearDown(self) -> None:
        """Remove the temporary directory."""
        self._tmp.cleanup()

    def run_doctor(self, client_class: mock.Mock, env: dict[str, str] | None = None) -> tuple[int, str]:
        """Run doctor with a fake Ollama client and capture output."""
        out = io.StringIO()
        with mock.patch.object(doctor, "OllamaClient", client_class), contextlib.redirect_stdout(out):
            code = doctor.run_doctor(self.config, env or {})
        return code, out.getvalue()

    def test_all_checks_pass_when_ollama_and_model_present(self) -> None:
        """Report success when the API answers and the model is installed."""
        code, out = self.run_doctor(fake_client())
        self.assertEqual(code, 0)
        self.assertIn("Ollama 0.40.18 reachable", out)
        self.assertIn("qwen2.5-coder:7b installed", out)

    def test_connection_failure_is_reported_not_hidden(self) -> None:
        """Fail and give a fix when Ollama is not running."""
        code, out = self.run_doctor(fake_client(version=httpx.ConnectError("refused")))
        self.assertEqual(code, 1)
        self.assertIn("[FAIL] Ollama API", out)
        self.assertIn("ollama serve", out)
        self.assertNotIn("reachable", out)

    def test_timeout_is_reported(self) -> None:
        """Fail when the server does not answer in time."""
        code, out = self.run_doctor(fake_client(version=httpx.ReadTimeout("slow")))
        self.assertEqual(code, 1)
        self.assertIn("Timed out", out)

    def test_missing_model_suggests_pull(self) -> None:
        """Fail with an ollama pull hint when the configured model is absent."""
        code, out = self.run_doctor(fake_client(models=("llama3:8b",)))
        self.assertEqual(code, 1)
        self.assertIn("ollama pull qwen2.5-coder:7b", out)

    def test_untagged_model_matches_latest(self) -> None:
        """Treat a model name without a tag as :latest."""
        code, out = self.run_doctor(fake_client(models=("mymodel:latest",)),
                                    {"CODER_AI_MODEL": "mymodel"})
        self.assertEqual(code, 0, out)

    def test_remote_host_and_cloud_model_warn(self) -> None:
        """Warn when prompts would leave this machine."""
        env = {"CODER_AI_OLLAMA_HOST": "http://gpu-box:11434",
               "CODER_AI_MODEL": "gpt-oss:120b-cloud"}
        _, out = self.run_doctor(fake_client(models=("gpt-oss:120b-cloud",)), env)
        self.assertIn("not this machine", out)
        self.assertIn("Ollama Cloud", out)

    def test_invalid_config_is_reported(self) -> None:
        """Fail and stop when the config file is invalid."""
        self.config.write_text("[ollama\n", encoding="utf-8")
        client_class = fake_client()
        code, out = self.run_doctor(client_class)
        self.assertEqual(code, 1)
        self.assertIn("Invalid TOML", out)
        client_class.assert_not_called()

    def test_doctor_includes_hardware_summary(self) -> None:
        """Show CPU, memory, GPU and disk lines as information only."""
        code, out = self.run_doctor(fake_client())
        self.assertEqual(code, 0)
        self.assertIn("[INFO] CPU", out)
        self.assertIn("Apple M2 Pro, 10 physical, 10 logical", out)
        self.assertIn("16.0 GiB total", out)
        self.assertIn("unified memory", out)
        self.assertIn("200.0 GiB free at ~/.ollama/models", out)

    def test_doctor_survives_hardware_detection_failure(self) -> None:
        """Warn and keep checking when hardware detection crashes."""
        with mock.patch.object(doctor, "detect_hardware", side_effect=RuntimeError("boom")):
            code, out = self.run_doctor(fake_client())
        self.assertEqual(code, 0)
        self.assertIn("[WARN] Hardware", out)
        self.assertIn("Ollama 0.40.18 reachable", out)

    def test_doctor_command_is_wired(self) -> None:
        """Dispatch `coder doctor` to run_doctor."""
        with mock.patch("coder_ai.setup.doctor.run_doctor", return_value=0) as run:
            code, _, _ = run_cli("doctor")
        self.assertEqual(code, 0)
        run.assert_called_once_with()


class SetupTests(unittest.TestCase):
    """Verify setup creates user files safely and reports next steps."""

    def setUp(self) -> None:
        """Create temporary config and log locations."""
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.config = root / "config" / "config.toml"
        self.logs = root / "logs"
        patch_hardware(self)

    def tearDown(self) -> None:
        """Remove the temporary directory."""
        self._tmp.cleanup()

    def run_setup(self, client_class: mock.Mock) -> tuple[int, str]:
        """Run setup with a fake Ollama client and capture output."""
        out = io.StringIO()
        with mock.patch.object(doctor, "OllamaClient", client_class), contextlib.redirect_stdout(out):
            code = run_setup(self.config, self.logs, {})
        return code, out.getvalue()

    def test_setup_creates_config_and_log_directory(self) -> None:
        """Create the config template and log directory."""
        code, out = self.run_setup(fake_client())
        self.assertEqual(code, 0)
        self.assertTrue(self.config.is_file())
        self.assertTrue(self.logs.is_dir())
        self.assertIn("Created config file", out)
        self.assertIn("Setup complete", out)

    def test_setup_keeps_existing_config(self) -> None:
        """Never overwrite a user's config file."""
        self.config.parent.mkdir(parents=True)
        self.config.write_text('[ollama]\nmodel = "qwen2.5-coder:7b"\n', encoding="utf-8")
        _, out = self.run_setup(fake_client())
        self.assertIn("Kept existing config file", out)
        self.assertEqual(self.config.read_text(encoding="utf-8"),
                         '[ollama]\nmodel = "qwen2.5-coder:7b"\n')

    def test_setup_reports_problems_without_pulling_models(self) -> None:
        """Explain a missing model and never download it."""
        client_class = fake_client(models=())
        code, out = self.run_setup(client_class)
        self.assertEqual(code, 1)
        self.assertIn("ollama pull qwen2.5-coder:7b", out)
        self.assertIn("Fix the problems above", out)
        called = {name for name, _, _ in client_class.return_value.method_calls}
        self.assertEqual(called, {"version", "list_models"})

    def test_setup_command_is_wired(self) -> None:
        """Dispatch `coder setup` to run_setup."""
        with mock.patch("coder_ai.setup.initial.run_setup", return_value=0) as run:
            code, _, _ = run_cli("setup")
        self.assertEqual(code, 0)
        run.assert_called_once_with()


def _installed() -> bool:
    """Return True when the coder-ai distribution is installed."""
    try:
        metadata.distribution("coder-ai")
    except metadata.PackageNotFoundError:
        return False
    return True


@unittest.skipUnless(_installed(), "coder-ai is not installed (pip install -e .)")
class InstalledCommandTests(unittest.TestCase):
    """Verify both console scripts once the package is installed."""

    def test_entry_points_target_cli_main(self) -> None:
        """Register coder and coder-ai pointing at cli:main."""
        scripts = {ep.name: ep.value for ep in metadata.entry_points(group="console_scripts")
                   if ep.name in ("coder", "coder-ai")}
        self.assertEqual(scripts, {"coder": "coder_ai.cli:main",
                                   "coder-ai": "coder_ai.cli:main"})

    def test_both_executables_report_version(self) -> None:
        """Run each installed executable with --version."""
        bin_dir = Path(sys.executable).parent
        for name in ("coder", "coder-ai"):
            with self.subTest(command=name):
                executable = shutil.which(name, path=str(bin_dir))
                self.assertIsNotNone(executable, f"{name} not found in {bin_dir}")
                result = subprocess.run([executable, "--version"], capture_output=True,
                                        text=True, timeout=60)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(coder_ai.__version__, result.stdout)


class SourceCheckoutTests(unittest.TestCase):
    """Verify running from a source checkout still works."""

    def run_python(self, *args: str) -> subprocess.CompletedProcess[str]:
        """Run the current interpreter from the repository root."""
        env = {**os.environ, "PYTHONPATH": str(REPO_ROOT / "src")}
        return subprocess.run([sys.executable, *args], cwd=REPO_ROOT, env=env,
                              capture_output=True, text=True, timeout=60)

    def test_python_dash_m_reports_version(self) -> None:
        """Support `python -m coder_ai --version`."""
        result = self.run_python("-m", "coder_ai", "--version")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(coder_ai.__version__, result.stdout)

    def test_root_launcher_reports_version(self) -> None:
        """Keep `python coder.py` working from the repository root."""
        result = subprocess.run([sys.executable, "coder.py", "--version"], cwd=REPO_ROOT,
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(coder_ai.__version__, result.stdout)


if __name__ == "__main__":
    unittest.main()
