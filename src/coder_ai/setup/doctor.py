"""Diagnose the Python environment, configuration and Ollama connectivity."""

import platform
import shutil
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import httpx

from coder_ai import __version__
from coder_ai.config.settings import (
    ConfigError,
    config_path,
    is_loopback_host,
    resolve_settings,
)
from coder_ai.core.ollama_client import OllamaClient
from coder_ai.hardware import detect_hardware
from coder_ai.hardware.report import (
    describe_cores,
    describe_cpu,
    describe_memory,
    format_bytes,
    gpu_lines,
)
from coder_ai.ui.app import clipboard_command

OK, WARN, FAIL, INFO = "OK", "WARN", "FAIL", "INFO"
MIN_PYTHON = (3, 11)
OLLAMA_DOWNLOAD_URL = "https://ollama.com/download"


@dataclass(frozen=True)
class Check:
    """Record the outcome of a single diagnostic check."""

    status: str
    label: str
    detail: str


def _model_installed(model: str, installed: list[str]) -> bool:
    """Return True if the model, with an implicit :latest tag, is installed."""
    candidates = {model} if ":" in model else {model, f"{model}:latest"}
    return any(name in candidates for name in installed)


def _ollama_checks(client: OllamaClient, model: str) -> list[Check]:
    """Check that the Ollama API answers and the configured model is installed."""
    host = client.base_url
    try:
        version = client.version()
    except httpx.ConnectError:
        return [Check(FAIL, "Ollama API", f"Cannot connect to {host}. Start Ollama "
                      "(open the Ollama app or run `ollama serve`).")]
    except httpx.TimeoutException:
        return [Check(FAIL, "Ollama API", f"Timed out connecting to {host}.")]
    except httpx.HTTPStatusError as error:
        return [Check(FAIL, "Ollama API",
                      f"{host} returned HTTP {error.response.status_code}.")]
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
        return [Check(FAIL, "Ollama API",
                      f"{host} did not respond like an Ollama server: {error}")]

    checks = [Check(OK, "Ollama API", f"Ollama {version} reachable at {host}")]

    try:
        installed = client.list_models()
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
        checks.append(Check(FAIL, "Models", f"Could not list models: {error}"))
        return checks

    if not installed:
        checks.append(Check(FAIL, "Models",
                            f"No models installed. Run: ollama pull {model}"))
    elif _model_installed(model, installed):
        checks.append(Check(OK, "Models",
                            f"{model} installed ({len(installed)} model(s) total)"))
    else:
        checks.append(Check(FAIL, "Models",
                            f"{model} is not installed. Run: ollama pull {model}  "
                            f"(installed: {', '.join(installed)})"))
    return checks


def _hardware_checks() -> list[Check]:
    """Summarize the hardware profile as informational checks."""
    try:
        profile = detect_hardware()
    except Exception as error:  # Diagnostics must never stop doctor itself.
        return [Check(WARN, "Hardware", f"Detection failed: {error}")]

    storage = profile.storage
    checks = [
        Check(INFO, "CPU", f"{describe_cpu(profile.cpu)}, {describe_cores(profile.cpu)}"),
        Check(INFO, "Memory", describe_memory(profile.memory)),
        *(Check(INFO, label, value) for label, value in gpu_lines(profile)),
        Check(INFO, "Disk", f"{format_bytes(storage.free_bytes)} free at {storage.path}"),
    ]
    return checks


def collect_checks(
    path: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> list[Check]:
    """Run every diagnostic check and return the results in display order."""
    path = config_path() if path is None else path
    python = ".".join(str(part) for part in sys.version_info[:3])
    checks = [
        Check(INFO, "CODER AI", __version__),
        Check(INFO, "Platform", f"{platform.system()} {platform.machine()}"),
        Check(OK if sys.version_info >= MIN_PYTHON else FAIL, "Python",
              f"{python} ({sys.executable})"),
        *_hardware_checks(),
    ]

    try:
        settings, sources = resolve_settings(path, environ)
    except ConfigError as error:
        checks.append(Check(FAIL, "Config", str(error)))
        return checks

    if path.is_file():
        checks.append(Check(OK, "Config", str(path)))
    else:
        checks.append(Check(WARN, "Config",
                            f"{path} not found; using defaults. Run `coder setup`."))

    checks.append(Check(INFO, "Model", f"{settings.model} (from {sources['model']})"))
    if settings.model.endswith(("-cloud", ":cloud")):
        checks.append(Check(WARN, "Model",
                            "This looks like an Ollama Cloud model; prompts would "
                            "leave this machine."))

    host_detail = f"{settings.ollama_host} (from {sources['ollama_host']})"
    if is_loopback_host(settings.ollama_host):
        checks.append(Check(INFO, "Ollama host", host_detail))
    else:
        checks.append(Check(WARN, "Ollama host",
                            f"{host_detail} is not this machine; prompts will be "
                            "sent over the network."))

    ollama_cli = shutil.which("ollama")
    if ollama_cli:
        checks.append(Check(OK, "Ollama CLI", ollama_cli))
    else:
        checks.append(Check(WARN, "Ollama CLI",
                            f"`ollama` not found on PATH. Install from "
                            f"{OLLAMA_DOWNLOAD_URL}"))

    client = OllamaClient(model=settings.model, base_url=settings.ollama_host)
    checks.extend(_ollama_checks(client, settings.model))

    native = clipboard_command()
    if native:
        checks.append(Check(OK, "Clipboard", native[0][0]))
    else:
        checks.append(Check(WARN, "Clipboard",
                            "No native clipboard tool found; using the terminal's "
                            "OSC 52 support, which some terminals do not allow."))
    return checks


def print_checks(checks: list[Check]) -> None:
    """Print check results as aligned plain-text lines."""
    width = max(len(check.label) for check in checks)
    for check in checks:
        print(f"[{check.status:^4}] {check.label:<{width}}  {check.detail}")


def run_doctor(
    path: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> int:
    """Print diagnostics and return 0 if nothing failed, otherwise 1."""
    checks = collect_checks(path, environ)
    print_checks(checks)

    failures = sum(check.status == FAIL for check in checks)
    print()
    if failures:
        print(f"{failures} problem(s) found.")
        return 1
    print("All checks passed.")
    return 0
