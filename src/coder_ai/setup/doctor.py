"""Diagnose the Python environment, configuration and Ollama connectivity."""

import platform
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from coder_ai import __version__
from coder_ai.config.settings import (
    ConfigError,
    Settings,
    config_path,
    is_loopback_host,
    resolve_settings,
)
from coder_ai.core.ollama_client import OllamaClient
from coder_ai.compatibility import evaluate
from coder_ai.compatibility.schema import SUITABLE
from coder_ai.hardware import detect_hardware
from coder_ai.hardware.models import HardwareProfile
from coder_ai.hardware.report import (
    describe_cores,
    describe_cpu,
    describe_memory,
    format_bytes,
    gpu_lines,
)
from coder_ai.models.discovery import discover_models
from coder_ai.models.ollama import OLLAMA_DOWNLOAD_URL, detect_ollama
from coder_ai.models.report import clean
from coder_ai.models.schema import STATE_READY, ModelInfo, ModelInventory
from coder_ai.setup.state import STATE_FILENAME, read_state
from coder_ai.tools.validation import VERIFIED
from coder_ai.tools.validation_store import STORE_FILENAME, ValidationStore
from coder_ai.ui.app import clipboard_command

OK, WARN, FAIL, INFO = "OK", "WARN", "FAIL", "INFO"
MIN_PYTHON = (3, 11)


@dataclass(frozen=True)
class Check:
    """Record the outcome of a single diagnostic check."""

    status: str
    label: str
    detail: str


def _ollama_checks(
    settings: Settings,
    host_source: str,
    client: OllamaClient,
    profile: HardwareProfile | None,
    store: ValidationStore | None = None,
) -> list[Check]:
    """Check the Ollama CLI, API, model inventory and compatibility, read-only."""
    status = detect_ollama(settings, host_source, client)
    store = store or ValidationStore()
    checks = []
    if status.cli_installed:
        version = f" (version {status.cli_version})" if status.cli_version else ""
        checks.append(Check(OK, "Ollama CLI", f"{status.cli_path}{version}"))
    else:
        checks.append(Check(WARN, "Ollama CLI",
                            f"`ollama` not found. Install from {OLLAMA_DOWNLOAD_URL}"))
    checks.extend(Check(WARN, "Ollama", note) for note in status.notes)

    if status.state != STATE_READY:
        checks.append(Check(FAIL, "Ollama API", status.message))
        return checks
    checks.append(Check(OK, "Ollama API",
                        f"Ollama {status.api_version} reachable at {status.host}"))

    model_name = settings.model
    inventory = discover_models(client, status)
    if not inventory.complete:
        checks.append(Check(FAIL, "Models", "; ".join(inventory.errors)))
        return checks
    if not inventory.models:
        checks.append(Check(FAIL, "Models",
                            f"No models installed. Run: ollama pull {model_name}"))
        return checks

    model = inventory.find(model_name)
    if model is None:
        installed = ", ".join(clean(item.name) for item in inventory.models)
        checks.append(Check(FAIL, "Models",
                            f"{model_name} is not installed. Run: ollama pull {model_name}  "
                            f"(installed: {installed})"))
        return checks + _compatibility_checks(inventory, profile, model_name)

    checks.append(Check(OK, "Models",
                        f"{model_name} installed ({inventory.count} model(s) total)"))
    if model.inspection_error:
        checks.append(Check(WARN, "Capabilities",
                            f"Could not inspect {model_name}: {model.inspection_error}"))
    elif model.capabilities is not None:
        checks.append(Check(INFO, "Capabilities",
                            ", ".join(model.capabilities) or "none reported"))
    checks.append(_agent_tools_check(store, model))
    return checks + _compatibility_checks(inventory, profile, model_name)


def _agent_tools_check(store: ValidationStore, model: ModelInfo) -> Check:
    """Report whether this exact model build passed the structured tool-call test."""
    record = store.current(model.name, model.digest)
    if record is None:
        return Check(INFO, "Agent tools", "Not tested for this model. Project tools stay disabled "
                                          "until `coder models test-tools` verifies it.")
    if record.status == VERIFIED:
        return Check(OK, "Agent tools", f"Structured tool calls verified on {record.validated_at}; "
                                        "project tools are available.")
    return Check(WARN, "Agent tools", f"{record.status}: {record.reason} Project tools are disabled; "
                                      "see `coder models recommend --tools`.")


def _compatibility_checks(
    inventory: ModelInventory,
    profile: HardwareProfile | None,
    model_name: str,
) -> list[Check]:
    """Report the recommended model and the configured model's suitability.

    These are warnings at most: a missing optional model never fails doctor.
    """
    if profile is None:
        return [Check(WARN, "Recommended", "Skipped: hardware detection failed.")]

    report = evaluate(inventory, profile)
    best = report.recommendation.recommended
    if best is None:
        checks = [Check(WARN, "Recommended", report.recommendation.message)]
    else:
        checks = [Check(OK, "Recommended", f"{clean(best.model)} ({best.classification})")]

    configured = inventory.find(model_name)
    assessment = next((item for item in report.assessments
                       if configured is not None and item.model == configured.name), None)
    if assessment is None:
        return checks
    if assessment.classification not in SUITABLE:
        checks.append(Check(WARN, "Suitability", f"{model_name}: {assessment.summary}"))
    elif assessment.limitations:
        more = len(assessment.limitations) - 1
        extra = f" (+{more} more; see `coder models recommend`)" if more else ""
        checks.append(Check(INFO, "Suitability",
                            f"{model_name} is {assessment.classification}: "
                            f"{assessment.limitations[0]}{extra}"))
    else:
        checks.append(Check(INFO, "Suitability", f"{model_name} is {assessment.classification}"))
    return checks


def _setup_state_check(config_file: Path, model_name: str) -> Check:
    """Report whether guided setup verified the configured model."""
    state = read_state(config_file.parent / STATE_FILENAME)
    if state is None:
        return Check(INFO, "Setup", "Guided setup has not been completed. Run `coder setup`.")
    if state.model != model_name:
        return Check(WARN, "Setup", f"Last verified model was {state.model}, but {model_name} "
                                    "is configured. Run `coder setup` to verify it.")
    return Check(OK, "Setup", f"{model_name} verified on {state.verified_at}")


def _detect_profile() -> tuple[HardwareProfile | None, str | None]:
    """Detect hardware once for doctor; never raise."""
    try:
        return detect_hardware(), None
    except Exception as error:  # Diagnostics must never stop doctor itself.
        return None, str(error)


def _hardware_checks(profile: HardwareProfile | None, error: str | None) -> list[Check]:
    """Summarize the hardware profile as informational checks."""
    if profile is None:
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
    profile, hardware_error = _detect_profile()
    checks = [
        Check(INFO, "CODER AI", __version__),
        Check(INFO, "Platform", f"{platform.system()} {platform.machine()}"),
        Check(OK if sys.version_info >= MIN_PYTHON else FAIL, "Python",
              f"{python} ({sys.executable})"),
        *_hardware_checks(profile, hardware_error),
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
    checks.append(_setup_state_check(path, settings.model))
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

    client = OllamaClient(model=settings.model, base_url=settings.ollama_host)
    checks.extend(_ollama_checks(settings, sources["ollama_host"], client, profile,
                                 ValidationStore(path.parent / STORE_FILENAME)))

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
