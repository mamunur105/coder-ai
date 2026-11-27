"""Guided first-time setup: detect, choose, download with consent, verify, activate."""

import sys
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from coder_ai.compatibility import assess_model, evaluate, recommend
from coder_ai.compatibility.schema import SUITABLE, Assessment
from coder_ai.config.editor import set_configured_model
from coder_ai.config.settings import ConfigError, Settings, resolve_settings
from coder_ai.core.ollama_client import OllamaClient
from coder_ai.hardware import detect_hardware
from coder_ai.hardware.models import HardwareProfile
from coder_ai.hardware.report import describe_cores, describe_cpu, describe_memory, gpu_lines
from coder_ai.models.catalog import catalog_entry, catalog_models
from coder_ai.models.discovery import discover_models
from coder_ai.models.ollama import detect_ollama
from coder_ai.models.report import clean, format_model_size, status_lines
from coder_ai.models.schema import (
    STATE_MISCONFIGURED,
    STATE_NOT_INSTALLED,
    STATE_READY,
    STATE_STOPPED,
    OllamaStatus,
)
from coder_ai.setup.download import download_model
from coder_ai.setup.state import STATE_FILENAME, SetupState, write_state
from coder_ai.compatibility.recommend import TOOL_RANK
from coder_ai.setup.verify import TOOL_VERIFIED, VerificationResult, describe, verify_model
from coder_ai.tools.capability import CapabilityGate
from coder_ai.tools.validation_store import STORE_FILENAME, ValidationStore

EXIT_OK = 0
EXIT_INCOMPLETE = 1
EXIT_CONFIG_ERROR = 2
EXIT_CANCELLED = 130
GIB = 1024**3
LOW_SPACE_MARGIN_BYTES = 2 * GIB
TOTAL_STEPS = 6


class SetupIO:
    """Terminal input and output for setup; replaceable in tests."""

    def __init__(self, interactive: bool | None = None) -> None:
        """Detect whether a person can answer prompts."""
        if interactive is None:
            interactive = sys.stdin.isatty() and sys.stdout.isatty()
        self.interactive = interactive

    def say(self, text: str = "") -> None:
        """Print one line."""
        print(text, flush=True)

    def ask(self, question: str) -> str:
        """Ask a question; end of input counts as an empty answer."""
        try:
            return input(question)
        except EOFError:
            return ""


def confirm(io: SetupIO, question: str) -> bool:
    """Ask a yes/no question that defaults to no."""
    return io.ask(f"{question} [y/N]: ").strip().lower() in ("y", "yes")


def confirm_strictly(io: SetupIO, question: str) -> bool:
    """Require the full word 'yes' for risky decisions."""
    return io.ask(f"{question} Type 'yes' to continue: ").strip().lower() == "yes"


class Choice:
    """One selectable model: installed, or downloadable from the catalog."""

    def __init__(self, assessment: Assessment, installed: bool,
                 tool_status: str | None = None) -> None:
        """Store the assessment, whether it is installed, and its tool-test result."""
        self.assessment = assessment
        self.installed = installed
        self.tool_status = tool_status

    @property
    def name(self) -> str:
        """Return the model name."""
        return self.assessment.model

    def label(self) -> str:
        """Describe the choice in one line."""
        entry = catalog_entry(self.name)
        where = "installed" if self.installed else (
            f"download about {format_model_size(entry.download_bytes)}" if entry else "download")
        tools = f", tool test: {self.tool_status or 'not tested'}" if self.installed \
            else ", tool test: unknown until downloaded"
        return f"{clean(self.name)} ({self.assessment.classification}, {where}{tools})"


def report_models(inventory: Any) -> tuple:
    """Return the inventory's models in the name order evaluate() uses."""
    return tuple(sorted(inventory.models, key=lambda model: model.name))


class SetupWizard:
    """Run the guided setup steps in order; never changes anything unasked."""

    def __init__(
        self,
        io: SetupIO,
        path: Path,
        environ: Mapping[str, str] | None = None,
        client: OllamaClient | None = None,
        detect: Callable[[], HardwareProfile] = detect_hardware,
    ) -> None:
        """Store dependencies; nothing is detected until run()."""
        self.io = io
        self.path = path
        self.state_file = path.parent / STATE_FILENAME
        self.gate = CapabilityGate(ValidationStore(path.parent / STORE_FILENAME))
        self.tool_status: dict[str, str] = {}
        self.environ = environ
        self.client = client
        self.detect = detect
        self.config_changed = False

    def step(self, number: int, title: str) -> None:
        """Print a step heading."""
        self.io.say()
        self.io.say(f"[{number}/{TOTAL_STEPS}] {title}")

    def run(self) -> int:
        """Run setup; Ctrl+C stops safely and reports what changed."""
        try:
            return self._run()
        except KeyboardInterrupt:
            self.io.say()
            if self.config_changed:
                self.io.say("Setup cancelled after the configuration was saved.")
            else:
                self.io.say("Setup cancelled. No configuration changes were made.")
            return EXIT_CANCELLED

    def _run(self) -> int:
        """Run each step, stopping at the first one that cannot continue."""
        self.step(1, "Checking this computer")
        try:
            settings, sources = resolve_settings(self.path, self.environ)
        except ConfigError as error:
            self.io.say(f"  Configuration error: {error}")
            self.io.say(f"  Fix {self.path}; setup will not change it while it is invalid.")
            return EXIT_CONFIG_ERROR
        profile = self.detect()
        self._show_hardware(profile)

        self.step(2, "Checking Ollama")
        client = self.client or OllamaClient(model=settings.model, base_url=settings.ollama_host)
        status = self._wait_for_ollama(settings, sources["ollama_host"], client)
        if status is None:
            return EXIT_INCOMPLETE

        self.step(3, "Looking at installed models")
        inventory = discover_models(client, status)
        report = evaluate(inventory, profile)
        self.tool_status = {model.name: record.status for model in inventory.models
                            if (record := self.gate.store.current(model.name, model.digest))}
        installed_ranking = recommend(report.assessments, report_models(inventory), self.tool_status)
        self._show_installed(report.assessments)

        self.step(4, "Choosing a model")
        choice = self._choose(report.assessments, installed_ranking.recommended,
                              settings, sources["model"], profile)
        if choice is None:
            return self._finish_without_choice(report.assessments, settings)
        self._review(choice)

        self.step(5, "Getting the model ready")
        if not choice.installed and not self._download(choice, client, status, profile):
            return EXIT_INCOMPLETE
        verification = verify_model(client, status, choice.name, profile, self.gate)
        for state, text in describe(verification):
            self.io.say(f"  [{state:^4}] {text}")
        if not verification.verified:
            for problem in verification.problems:
                self.io.say(f"  - {problem}")
            self.io.say(f"  {choice.name} was not activated, and nothing was deleted. "
                        "Your configuration is unchanged.")
            return EXIT_INCOMPLETE

        self.step(6, "Activating")
        return self._activate(choice.name, verification, status)

    # Step 1 -----------------------------------------------------------------

    def _show_hardware(self, profile: HardwareProfile) -> None:
        """Summarize the detected hardware in a few lines."""
        os_info = profile.os
        self.io.say(f"  System     {os_info.name or 'unknown'} {os_info.version or ''} "
                    f"({os_info.architecture or 'unknown'})".rstrip())
        self.io.say(f"  CPU        {describe_cpu(profile.cpu)}, {describe_cores(profile.cpu)}")
        self.io.say(f"  Memory     {describe_memory(profile.memory)}")
        for label, value in gpu_lines(profile):
            self.io.say(f"  {label:<10} {value}")
        free = profile.storage.free_bytes
        self.io.say(f"  Storage    {format_model_size(free) if free is not None else 'unknown'} "
                    f"free at {profile.storage.path}")

    # Step 2 -----------------------------------------------------------------

    def _wait_for_ollama(self, settings: Settings, host_source: str,
                         client: OllamaClient) -> OllamaStatus | None:
        """Return a ready status, letting the user fix Ollama and retry."""
        while True:
            status = detect_ollama(settings, host_source, client)
            for label, value in status_lines(status):
                self.io.say(f"  {label:<15} {value}")
            if status.state == STATE_READY:
                return status
            self.io.say(f"  {status.message}")
            self.io.say(f"  {self._ollama_advice(status)}")
            if not self.io.interactive:
                return None
            answer = self.io.ask("  Press Enter to check again, or type q to quit: ")
            if answer.strip().lower() in ("q", "quit"):
                self.io.say("  Setup stopped. No changes were made.")
                return None

    def _ollama_advice(self, status: OllamaStatus) -> str:
        """Return the next step for an unavailable Ollama."""
        if status.state == STATE_NOT_INSTALLED:
            return ("Install Ollama yourself from https://ollama.com/download, start it, "
                    "then continue. CODER AI does not install it for you.")
        if status.state == STATE_STOPPED:
            return "Start Ollama (open the Ollama app, or run `ollama serve` in another terminal)."
        if status.state == STATE_MISCONFIGURED:
            return (f"Check the Ollama host in {self.path} or your environment. "
                    "CODER AI never changes the host for you.")
        return "Check that the Ollama server is running and reachable from this computer."

    # Step 3 -----------------------------------------------------------------

    def _show_installed(self, assessments: tuple[Assessment, ...]) -> None:
        """List installed models with their classification."""
        if not assessments:
            self.io.say("  No models are installed in Ollama yet.")
            return
        self.io.say(f"  {len(assessments)} installed model(s):")
        for item in assessments:
            self.io.say(f"    {clean(item.model)}: {item.classification}")

    # Step 4 -----------------------------------------------------------------

    def _choices(self, installed: tuple[Assessment, ...],
                 profile: HardwareProfile) -> list[Choice]:
        """Return suitable installed models, then suitable catalog downloads, ranked."""
        installed_names = {item.model for item in installed}
        installed_suitable = sorted(
            (item for item in installed if item.classification in SUITABLE),
            key=lambda item: TOOL_RANK.get(self.tool_status.get(item.model), 2))
        catalog = catalog_models(exclude=installed_names)
        catalog_assessments = tuple(assess_model(model, profile) for model in catalog)
        catalog_pick = recommend(catalog_assessments, catalog)

        choices = [Choice(item, True, self.tool_status.get(item.model)) for item in installed_suitable]
        ranked_catalog = ([catalog_pick.recommended] if catalog_pick.recommended else []) \
            + list(catalog_pick.alternatives)
        choices += [Choice(item, False) for item in ranked_catalog]
        return choices

    def _choose(self, installed: tuple[Assessment, ...], installed_best: Assessment | None,
                settings: Settings, model_source: str,
                profile: HardwareProfile) -> Choice | None:
        """Propose a model and let the user accept, keep, pick another or quit."""
        choices = self._choices(installed, profile)
        if not choices:
            return None
        by_name = {choice.name: choice for choice in choices}
        proposal = by_name[installed_best.model] if installed_best else next(
            choice for choice in choices if not choice.installed)

        if installed_best:
            self.io.say(f"  Recommended: {proposal.label()}")
            self.io.say("  An installed model fits, so nothing needs to be downloaded.")
        else:
            self.io.say("  No installed model is suitable. Recommended download:")
            self.io.say(f"    {proposal.label()}")
        for reason in proposal.assessment.reasons[:2]:
            self.io.say(f"    - {clean(reason)}")

        current = by_name.get(settings.model)
        keep = current is not None and current.installed and current.name != proposal.name \
            and model_source != "default"
        if keep:
            self.io.say(f"  Your configured model {clean(settings.model)} is "
                        f"{current.assessment.classification}. It stays unless you choose to switch.")

        if not self.io.interactive:
            return None

        while True:
            self.io.say()
            if keep:
                self.io.say(f"  1) Keep {clean(current.name)} (default)")
                self.io.say(f"  2) Switch to {clean(proposal.name)}")
                default, alternative = current, proposal
            else:
                self.io.say(f"  1) Use {clean(proposal.name)} (default)")
                default, alternative = proposal, None
            self.io.say("  m) Choose another model")
            self.io.say("  q) Quit without changes")
            answer = self.io.ask("  Your choice: ").strip().lower()
            if answer in ("", "1"):
                return default
            if answer == "2" and alternative is not None:
                return alternative
            if answer == "m":
                picked = self._manual(choices)
                if picked is not None:
                    return picked
            elif answer in ("q", "quit"):
                raise _Quit
            else:
                self.io.say("  Please answer 1, 2, m or q.")

    def _manual(self, choices: list[Choice]) -> Choice | None:
        """List every suitable model and return the one the user picks."""
        self.io.say("  Suitable models (unsupported and not-recommended models are not offered):")
        for index, choice in enumerate(choices, start=1):
            self.io.say(f"    {index}) {choice.label()}")
        while True:
            answer = self.io.ask("  Number (Enter to go back): ").strip()
            if not answer:
                return None
            if answer.isdigit() and 1 <= int(answer) <= len(choices):
                return choices[int(answer) - 1]
            self.io.say("  Please enter one of the listed numbers.")

    def _finish_without_choice(self, installed: tuple[Assessment, ...], settings: Settings) -> int:
        """Explain why setup stopped before a model was chosen."""
        current = next((item for item in installed if item.model == settings.model), None)
        if not self.io.interactive:
            self.io.say("  Run `coder setup` in an interactive terminal to choose, download "
                        "and activate a model.")
            if current is not None and current.classification in SUITABLE:
                return EXIT_OK
            return EXIT_INCOMPLETE
        self.io.say("  No known model suits this hardware, so setup cannot continue.")
        return EXIT_INCOMPLETE

    def _review(self, choice: Choice) -> None:
        """Show the selected model before anything happens."""
        assessment = choice.assessment
        self.io.say()
        self.io.say(f"  Selected: {clean(choice.name)}")
        self.io.say(f"  Compatibility: {assessment.classification} "
                    f"(confidence: {assessment.confidence})")
        for limitation in assessment.limitations[:3]:
            self.io.say(f"    - {clean(limitation)}")
        if not choice.installed:
            self.io.say("    - Capabilities are unknown until the model is installed and verified.")

    # Step 5 -----------------------------------------------------------------

    def _download(self, choice: Choice, client: OllamaClient, status: OllamaStatus,
                  profile: HardwareProfile) -> bool:
        """Show the download facts, ask for consent and download one model."""
        if not status.local:
            self.io.say(f"  Ollama runs on another machine ({status.host}). Download "
                        f"{choice.name} there with `ollama pull {choice.name}`, then run setup again.")
            return False

        entry = catalog_entry(choice.name)
        size = entry.download_bytes if entry else None
        free = profile.storage.free_bytes
        self.io.say(f"  Model:              {clean(choice.name)}")
        self.io.say(f"  Download size:      about {format_model_size(size)} (approximate)")
        self.io.say(f"  Free storage now:   {format_model_size(free) if free is not None else 'unknown'}"
                    f" at {profile.storage.path}")
        if free is not None and size is not None:
            self.io.say(f"  Free after download: about {format_model_size(max(free - size, 0))}")
        self.io.say(f"  Compatibility:      {choice.assessment.classification}")

        if free is not None and size is not None and size > free:
            self.io.say("  There is not enough free storage for this download. Nothing was downloaded.")
            return False
        if free is None or size is None:
            self.io.say("  WARNING: free storage could not be checked, so the download might "
                        "fail or fill your disk.")
            agreed = confirm_strictly(self.io, "  Download anyway?")
        elif free - size < LOW_SPACE_MARGIN_BYTES:
            self.io.say("  WARNING: less than 2 GB would remain free after the download.")
            agreed = confirm_strictly(self.io, "  Download anyway?")
        else:
            agreed = confirm(self.io, f"  Download {choice.name} now?")
        if not agreed:
            self.io.say("  Nothing was downloaded. Your configuration is unchanged.")
            return False

        self.io.say(f"  Downloading {choice.name} through Ollama (Ctrl+C to stop)...")
        printer = _ProgressPrinter(self.io)
        try:
            result = download_model(client, choice.name, printer.update)
        except KeyboardInterrupt:
            self.io.say()
            self.io.say("  Download stopped. Ollama may keep the partial download and resume "
                        "it next time. Nothing was deleted or activated.")
            raise
        if not result.ok:
            self.io.say(f"  Download {result.status}: {result.error}")
            self.io.say("  Nothing was activated. Run `coder setup` again to retry.")
            return False
        self.io.say("  Ollama reported the download as complete. Verifying...")
        return True

    # Step 6 -----------------------------------------------------------------

    def _activate(self, name: str, verification: VerificationResult,
                  status: OllamaStatus) -> int:
        """Save the verified model, asking before changing a different one."""
        try:
            current, sources = resolve_settings(self.path, self.environ)
        except ConfigError as error:
            self.io.say(f"  The configuration became invalid: {error}. Nothing was changed.")
            return EXIT_CONFIG_ERROR

        if current.model != name:
            self.io.say(f"  CODER AI currently uses {clean(current.model)} "
                        f"(from {sources['model']}).")
            if verification.tool_check != TOOL_VERIFIED:
                self.io.say(f"  Note: {name} did not pass the structured tool-call test "
                            f"({verification.tool_check.replace('_', ' ')}), so project tools "
                            "would stay disabled with it.")
            self.io.say(f"  {clean(current.model)} stays installed either way; nothing is deleted.")
            if not self.io.interactive or not confirm(
                    self.io, f"  Make {name} CODER AI's active model? This updates {self.path}."):
                self.io.say(f"  Not activated. CODER AI keeps using {clean(current.model)}.")
                return EXIT_INCOMPLETE
            try:
                set_configured_model(self.path, name)
            except (OSError, ConfigError) as error:
                self.io.say(f"  Could not save the configuration: {error}")
                self.io.say("  Your previous configuration was kept unchanged.")
                return EXIT_INCOMPLETE
            self.config_changed = True
            self.io.say(f"  Saved {name} as the active model in {self.path}.")
            override = (self.environ or {}).get("CODER_AI_MODEL", "").strip()
            if override and override != name:
                self.io.say(f"  Note: CODER_AI_MODEL={override} is set in your environment and "
                            "overrides the config file.")
        else:
            self.io.say(f"  {name} is already CODER AI's model; the configuration was not changed.")

        state = SetupState(
            model=name,
            verified_at=datetime.now(UTC).replace(microsecond=0).isoformat(),
            classification=verification.assessment.classification,
            inference_latency_seconds=verification.inference_latency_seconds,
            tool_check=verification.tool_check,
            ollama_version=status.api_version,
        )
        try:
            write_state(state, self.state_file)
        except OSError as error:
            self.io.say(f"  Warning: could not record setup status: {error}")
        self.io.say("  Setup complete. Run `coder` to start, or `coder doctor` to check everything.")
        return EXIT_OK


class _Quit(Exception):
    """Raised when the user quits from a menu."""


class _ProgressPrinter:
    """Print download progress at most every 10 percent."""

    def __init__(self, io: SetupIO) -> None:
        """Start with no progress shown."""
        self.io = io
        self.last_status: str | None = None
        self.last_step = -1

    def update(self, event: dict[str, Any]) -> None:
        """Print status changes and progress milestones."""
        total, completed = event.get("total"), event.get("completed")
        if isinstance(total, int) and total > 0 and isinstance(completed, int):
            step = min(completed * 10 // total, 10)
            if step != self.last_step:
                self.last_step = step
                self.io.say(f"    {step * 10:3d}%  {format_model_size(completed)} of "
                            f"{format_model_size(total)}")
            return
        status = str(event.get("status") or "")
        if status and status != self.last_status and not status.startswith("pulling "):
            self.last_status = status
            self.io.say(f"    {status}")


def run_wizard(io: SetupIO, path: Path, environ: Mapping[str, str] | None = None,
               client: OllamaClient | None = None,
               detect: Callable[[], HardwareProfile] = detect_hardware) -> int:
    """Run the setup wizard, treating a menu quit as a clean exit."""
    wizard = SetupWizard(io, path, environ, client, detect)
    try:
        return wizard.run()
    except _Quit:
        io.say("  Setup stopped. No changes were made.")
        return EXIT_INCOMPLETE
