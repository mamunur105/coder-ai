"""Tests for guided setup: selection, consent, download, verification, activation."""

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

import httpx

import audit_isolation  # noqa: F401  Keeps tests off the real audit journal.

from coder_ai.config import editor
from coder_ai.config.editor import set_configured_model, with_model
from coder_ai.config.settings import ConfigError, load_settings
from coder_ai.models import ollama as ollama_module
from coder_ai.setup import doctor
from coder_ai.setup.initial import run_setup
from coder_ai.setup.state import STATE_FILENAME, SetupState, read_state, write_state
from coder_ai.setup.wizard import SetupIO
from test_compatibility import apple, integrated_intel

GB = 1000**3
QWEN7 = "qwen2.5-coder:7b"
QWEN15 = "qwen2.5-coder:1.5b"


def installed_entry(name: str, size: int = 4_683_087_561, params: str = "7.6B",
                    capabilities: tuple[str, ...] = ("completion", "tools", "insert"),
                    layers: int = 28, heads: int = 28, kv_heads: int = 4,
                    width: int = 3584) -> tuple[dict, dict]:
    """Return (/api/tags entry, /api/show reply) for an installed model."""
    tag = {"name": name, "size": size, "digest": "sha256:" + "a" * 64,
           "details": {"family": "qwen2", "parameter_size": params, "quantization_level": "Q4_K_M",
                       "format": "gguf"}}
    show = {"capabilities": list(capabilities),
            "model_info": {"general.architecture": "qwen2", "qwen2.context_length": 32768,
                           "qwen2.block_count": layers, "qwen2.attention.head_count": heads,
                           "qwen2.attention.head_count_kv": kv_heads,
                           "qwen2.embedding_length": width}}
    return tag, show


QWEN15_ENTRY = installed_entry(QWEN15, size=986_000_000, params="1.5B", layers=28, heads=12,
                               kv_heads=2, width=1536)


class FakeOllama:
    """A local Ollama stand-in with only read, pull and chat endpoints."""

    def __init__(self, installed: dict[str, tuple[dict, dict]] | None = None,
                 version: object = "0.40.18", pull_events: list | Exception | None = None,
                 pull_installs: tuple[dict, dict] | None = None,
                 chat_replies: dict[str, object] | None = None,
                 base_url: str = "http://localhost:11434") -> None:
        """Configure installed models and the behaviour of pull and chat."""
        self.base_url = base_url
        self.model = "unused"
        self.installed = dict(installed or {})
        self._version = version
        self.pull_events = [{"status": "pulling manifest"},
                            {"status": "pulling abc", "total": 100, "completed": 50},
                            {"status": "pulling abc", "total": 100, "completed": 100},
                            {"status": "success"}] if pull_events is None else pull_events
        self.pull_installs = pull_installs
        self.chat_replies = chat_replies or {}
        self.calls: list[tuple] = []

    def version(self) -> str:
        """Return the version or raise the configured error."""
        self.calls.append(("version",))
        if isinstance(self._version, list):
            value = self._version.pop(0) if len(self._version) > 1 else self._version[0]
        else:
            value = self._version
        if isinstance(value, Exception):
            raise value
        return value

    def tags(self) -> dict:
        """List installed models."""
        self.calls.append(("tags",))
        return {"models": [tag for tag, _ in self.installed.values()]}

    def show(self, name: str) -> dict:
        """Return metadata for an installed model."""
        self.calls.append(("show", name))
        if name not in self.installed:
            raise httpx.HTTPStatusError("404", request=httpx.Request("POST", "http://x"),
                                        response=httpx.Response(404, json={"error": "not found"}))
        show = self.installed[name][1]
        if isinstance(show, Exception):
            raise show
        return show

    def pull(self, name: str):
        """Yield progress events, then install the model if configured to."""
        self.calls.append(("pull", name))
        if isinstance(self.pull_events, Exception):
            raise self.pull_events
        for event in self.pull_events:
            if isinstance(event, BaseException):
                raise event
            yield event
        if self.pull_installs is not None:
            self.installed[name] = self.pull_installs

    def chat_once(self, messages, tools=None, options=None, timeout=180.0, model=None,
                  keep_alive=None) -> dict:
        """Reply to the inference test and the tool test."""
        kind = "tool" if tools else "inference"
        self.calls.append(("chat", kind, model))
        reply = self.chat_replies.get(kind)
        if isinstance(reply, Exception):
            raise reply
        if reply is not None:
            return reply
        if kind == "tool":
            return {"role": "assistant", "content": "",
                    "tool_calls": [{"function": {"name": "report_ready", "arguments": {"status": "ok"}}}]}
        return {"role": "assistant", "content": "ready"}

    def names(self, kind: str) -> list[str]:
        """Return the model names passed to a given call."""
        return [call[1] for call in self.calls if call[0] == kind]


class FakeIO(SetupIO):
    """Scripted console that fails on any unexpected prompt."""

    def __init__(self, answers: list | tuple = (), interactive: bool = True) -> None:
        """Store scripted answers."""
        super().__init__(interactive)
        self.answers = list(answers)
        self.lines: list[str] = []
        self.questions: list[str] = []

    def say(self, text: str = "") -> None:
        """Capture output."""
        self.lines.append(text)

    def ask(self, question: str) -> str:
        """Return the next scripted answer or fail the test."""
        self.questions.append(question)
        if not self.answers:
            raise AssertionError(f"Unexpected prompt: {question!r}")
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    @property
    def output(self) -> str:
        """Return all captured output."""
        return "\n".join(self.lines)


class SetupTestCase(unittest.TestCase):
    """Run setup against temporary config folders and fake Ollama."""

    cli_path: Path | None = Path("/usr/local/bin/ollama")

    def setUp(self) -> None:
        """Create temporary folders and patch CLI discovery."""
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.config = root / "config" / "config.toml"
        self.logs = root / "logs"
        self.state = self.config.parent / STATE_FILENAME
        for name, value in (("find_cli", self.cli_path), ("cli_version", "0.40.18")):
            patcher = mock.patch.object(ollama_module, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def write_config(self, text: str) -> None:
        """Write a config file before setup runs."""
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.config.write_text(text, encoding="utf-8")

    def setup(self, client: FakeOllama, answers=(), interactive: bool = True,
              hardware=None, env: dict | None = None) -> tuple[int, FakeIO]:
        """Run setup and return the exit code and console."""
        io = FakeIO(answers, interactive)
        code = run_setup(self.config, self.logs, env or {}, io, client,
                         lambda: hardware or apple())
        self.assertEqual(io.answers, [], "not every scripted answer was used")
        return code, io

    def configured_model(self) -> str:
        """Return the effective configured model."""
        return load_settings(self.config, {}).model

    def assert_only_safe_calls(self, client: FakeOllama) -> None:
        """Check that nothing but read, pull and chat endpoints was used."""
        self.assertTrue({call[0] for call in client.calls} <= {"version", "tags", "show", "pull", "chat"})


class OllamaAvailabilityTests(SetupTestCase):
    """Verify setup stops with guidance when Ollama is unavailable."""

    cli_path = None

    def test_ollama_missing(self) -> None:
        """Explain how to install Ollama, without installing it."""
        client = FakeOllama(version=httpx.ConnectError("refused"))
        code, io = self.setup(client, interactive=False)
        self.assertEqual(code, 1)
        self.assertIn("Install Ollama yourself", io.output)
        self.assertEqual(client.calls, [("version",)])
        self.assertTrue(self.config.exists())  # the folders and template are still prepared


class StoppedOllamaTests(SetupTestCase):
    """Verify the stopped-Ollama retry loop."""

    def test_stopped_then_quit(self) -> None:
        """Explain how to start Ollama and quit cleanly."""
        code, io = self.setup(FakeOllama(version=httpx.ConnectError("refused")), ["q"])
        self.assertEqual(code, 1)
        self.assertIn("Start Ollama", io.output)

    def test_stopped_then_started(self) -> None:
        """Check again after the user starts Ollama."""
        client = FakeOllama(version=[httpx.ConnectError("refused"), "0.40.18"],
                            installed={QWEN7: installed_entry(QWEN7)})
        code, io = self.setup(client, ["", ""])
        self.assertEqual(code, 0)
        self.assertIn("Setup complete", io.output)

    def test_unreachable_remote_host(self) -> None:
        """Never change the host; explain instead."""
        self.write_config('[ollama]\nhost = "http://gpu-box:11434"\n')
        code, io = self.setup(FakeOllama(version=httpx.ConnectError("no route")), interactive=False)
        self.assertEqual(code, 1)
        self.assertIn("reachable", io.output)
        self.assertIn('host = "http://gpu-box:11434"', self.config.read_text())

    def test_invalid_config_is_not_touched(self) -> None:
        """Stop with exit code 2 and leave an invalid config as it is."""
        self.write_config("[ollama\n")
        code, io = self.setup(FakeOllama(), interactive=False)
        self.assertEqual(code, 2)
        self.assertEqual(self.config.read_text(), "[ollama\n")


class InstalledModelTests(SetupTestCase):
    """Verify setup reuses suitable installed models."""

    def test_one_compatible_installed_model(self) -> None:
        """Verify and keep the installed model without downloading."""
        client = FakeOllama(installed={QWEN7: installed_entry(QWEN7)})
        code, io = self.setup(client, [""])
        self.assertEqual(code, 0)
        self.assertIn("nothing needs to be downloaded", io.output)
        self.assertEqual(client.names("pull"), [])
        self.assertIn("Local inference test passed", io.output)
        self.assertIn("Tool calling: verified", io.output)
        self.assertIn("already CODER AI's model", io.output)
        state = read_state(self.state)
        self.assertEqual((state.model, state.verified, state.tool_check), (QWEN7, True, "verified"))
        self.assert_only_safe_calls(client)

    def test_multiple_installed_models(self) -> None:
        """Recommend the best installed model and explain why."""
        client = FakeOllama(installed={
            QWEN7: installed_entry(QWEN7),
            "llama3.1:8b": installed_entry("llama3.1:8b", capabilities=("completion",)),
        })
        code, io = self.setup(client, [""])
        self.assertEqual(code, 0)
        self.assertIn(f"Recommended: {QWEN7}", io.output)
        self.assertIn("Ollama reports tool-calling support", io.output)

    def test_existing_configured_model_is_kept_by_default(self) -> None:
        """Keep an explicitly configured suitable model unless the user switches."""
        text = '# my settings\n[ollama]\nmodel = "llama3.1:8b"\n'
        self.write_config(text)
        client = FakeOllama(installed={
            QWEN7: installed_entry(QWEN7),
            "llama3.1:8b": installed_entry("llama3.1:8b", capabilities=("completion",)),
        })
        code, io = self.setup(client, [""])
        self.assertEqual(code, 0)
        self.assertIn("1) Keep llama3.1:8b (default)", io.output)
        self.assertEqual(self.config.read_text(), text)

    def test_switching_requires_confirmation_and_preserves_other_settings(self) -> None:
        """Switch only after confirmation, keeping comments and the host."""
        self.write_config('# my settings\n[ollama]\nhost = "http://localhost:11434"\n'
                          'model = "llama3.1:8b"\n')
        client = FakeOllama(installed={
            QWEN7: installed_entry(QWEN7),
            "llama3.1:8b": installed_entry("llama3.1:8b", capabilities=("completion",)),
        })
        code, io = self.setup(client, ["2", "y"])
        self.assertEqual(code, 0)
        text = self.config.read_text()
        self.assertIn("# my settings", text)
        self.assertIn('host = "http://localhost:11434"', text)
        self.assertEqual(self.configured_model(), QWEN7)

    def test_declining_activation_keeps_current_model(self) -> None:
        """Leave the configuration unchanged when activation is declined."""
        self.write_config('[ollama]\nmodel = "llama3.1:8b"\n')
        client = FakeOllama(installed={
            QWEN7: installed_entry(QWEN7),
            "llama3.1:8b": installed_entry("llama3.1:8b", capabilities=("completion",)),
        })
        code, io = self.setup(client, ["2", ""])
        self.assertEqual(code, 1)
        self.assertEqual(self.configured_model(), "llama3.1:8b")
        self.assertIsNone(read_state(self.state))

    def test_unsuitable_configured_model(self) -> None:
        """Offer a suitable model when the configured one is not suitable."""
        self.write_config('[ollama]\nmodel = "mystery:1"\n')
        client = FakeOllama(installed={QWEN7: installed_entry(QWEN7),
                                       "mystery:1": ({"name": "mystery:1"}, {})})
        code, io = self.setup(client, ["", "y"])
        self.assertEqual(code, 0)
        self.assertIn("mystery:1: not_recommended", io.output)
        self.assertEqual(self.configured_model(), QWEN7)

    def test_non_interactive_never_prompts_or_downloads(self) -> None:
        """Only report in a non-interactive terminal."""
        client = FakeOllama(installed={})
        code, io = self.setup(client, interactive=False)
        self.assertEqual(code, 1)
        self.assertEqual(io.questions, [])
        self.assertEqual(client.names("pull"), [])
        self.assertIn("interactive terminal", io.output)


class ToolValidationSetupTests(SetupTestCase):
    """Verify setup uses and records structured tool-call validation."""

    def store(self):
        """Return the validation store next to the temporary config file."""
        from coder_ai.tools.validation_store import STORE_FILENAME, ValidationStore
        return ValidationStore(self.config.parent / STORE_FILENAME)

    def test_prefers_an_installed_verified_model(self) -> None:
        """Propose the verified model and switch only after confirmation."""
        from coder_ai.tools.validation import ValidationResult
        llama = installed_entry("llama3.1:8b")
        self.store().save(ValidationResult("llama3.1:8b", "verified", "ok"), llama[0]["digest"], "0.40.18")
        client = FakeOllama(installed={QWEN7: installed_entry(QWEN7), "llama3.1:8b": llama})
        code, io = self.setup(client, ["", "y"])
        self.assertEqual(code, 0, io.output)
        self.assertIn("Recommended: llama3.1:8b", io.output)
        self.assertIn("tool test: verified", io.output)
        self.assertEqual(self.configured_model(), "llama3.1:8b")
        self.assertIn(f"{QWEN7} stays installed", io.output)

    def test_switching_to_an_unverified_model_is_disclosed(self) -> None:
        """Warn that tools stay disabled, and keep the config when declined."""
        self.write_config('[ollama]\nmodel = "llama3.1:8b"\n')
        text_call = {"role": "assistant", "content": '{"name": "report_ready", "arguments": {}}'}
        client = FakeOllama(installed={QWEN7: installed_entry(QWEN7),
                                       "llama3.1:8b": installed_entry("llama3.1:8b",
                                                                      capabilities=("completion",))},
                            chat_replies={"tool": text_call})
        code, io = self.setup(client, ["2", ""])
        self.assertEqual(code, 1)
        self.assertIn("did not pass the structured tool-call test (text only)", io.output)
        self.assertEqual(self.configured_model(), "llama3.1:8b")

    def test_setup_records_validation_for_the_gate(self) -> None:
        """Save setup's tool test so the capability gate can use it."""
        client = FakeOllama(installed={QWEN7: installed_entry(QWEN7)})
        self.setup(client, [""])
        record = self.store().current(QWEN7, installed_entry(QWEN7)[0]["digest"])
        self.assertEqual(record.status, "verified")
        tool_calls = [call for call in client.calls if call[:2] == ("chat", "tool")]
        self.assertEqual(len(tool_calls), 3)  # every validation prompt


class SelectionTests(SetupTestCase):
    """Verify automatic and manual selection."""

    def test_automatic_recommendation_from_catalog(self) -> None:
        """Recommend a catalog download that fits when nothing is installed."""
        code, io = self.setup(FakeOllama(), ["", ""])  # accept proposal, decline download
        self.assertEqual(code, 1)
        self.assertIn(f"Recommended download:\n    {QWEN7}", io.output)

    def test_manual_selection(self) -> None:
        """Pick another suitable model from the numbered list."""
        client = FakeOllama(pull_installs=QWEN15_ENTRY)
        code, io = self.setup(client, ["m", "3", "y", "y"])
        self.assertEqual(code, 0, io.output)
        menu = [line.strip() for line in io.lines if line.strip()[:2] in ("1)", "2)", "3)", "4)", "5)")]
        downloads = [line.split(" ")[1] for line in menu if "download" in line]
        # Coding models rank first; general-purpose tool-calling candidates follow.
        self.assertEqual(downloads[:3], ["qwen2.5-coder:7b", "qwen2.5-coder:3b", "qwen2.5-coder:1.5b"])
        self.assertEqual(set(downloads[3:]), {"llama3.1:8b", "qwen2.5:7b"})
        self.assertTrue(all("tool test: unknown until downloaded" in line for line in menu
                            if "download" in line))
        self.assertEqual(client.names("pull"), [QWEN15])
        self.assertEqual(self.configured_model(), QWEN15)

    def test_unsupported_and_unknown_models_are_not_offered(self) -> None:
        """Hide cloud, embedding and unknown-metadata models from the manual list."""
        client = FakeOllama(installed={
            "kimi:cloud": ({"name": "kimi:cloud", "remote_host": "https://ollama.com"}, {}),
            "nomic-embed-text:latest": installed_entry("nomic-embed-text:latest",
                                                       capabilities=("embedding",)),
            "mystery:1": ({"name": "mystery:1"}, {}),
        })
        code, io = self.setup(client, ["m", "", "q"])
        menu = io.output.split("Suitable models")[1]
        for name in ("kimi:cloud", "nomic-embed-text", "mystery:1", "qwen2.5-coder:32b"):
            self.assertNotIn(name, menu)
        self.assertIn(QWEN7, menu)
        self.assertEqual(code, 1)

    def test_invalid_menu_answers_are_rejected(self) -> None:
        """Re-ask on invalid answers instead of guessing."""
        code, io = self.setup(FakeOllama(installed={QWEN7: installed_entry(QWEN7)}), ["x", ""])
        self.assertEqual(code, 0)
        self.assertIn("Please answer", io.output)


class DownloadConsentTests(SetupTestCase):
    """Verify downloads happen only after explicit, informed consent."""

    def test_consent_accepted(self) -> None:
        """Show the facts, download, verify and activate."""
        client = FakeOllama(pull_installs=installed_entry(QWEN7))
        code, io = self.setup(client, ["", "y"])
        self.assertEqual(code, 0, io.output)
        for text in ("Download size:      about 4.7 GB", "Free storage now:", "Free after download",
                     "Compatibility:", "100%", "Ollama reported the download as complete"):
            self.assertIn(text, io.output)
        self.assertEqual(client.names("pull"), [QWEN7])
        self.assertTrue(read_state(self.state).verified)

    def test_consent_declined_and_enter_means_no(self) -> None:
        """Download nothing when the user presses Enter at the download prompt."""
        client = FakeOllama()
        code, io = self.setup(client, ["", ""])
        self.assertEqual(code, 1)
        self.assertEqual(client.names("pull"), [])
        self.assertIn("Nothing was downloaded", io.output)
        self.assertIn("[y/N]", io.questions[-1])

    def test_insufficient_storage_refuses(self) -> None:
        """Refuse when the download cannot fit."""
        hardware = apple()
        hardware = replace(hardware, storage=replace(hardware.storage, free_bytes=2 * GB))
        client = FakeOllama()
        code, io = self.setup(client, [""], hardware=hardware)
        self.assertEqual(code, 1)
        self.assertIn("not enough free storage", io.output)
        self.assertEqual(client.names("pull"), [])

    def test_low_storage_requires_typing_yes(self) -> None:
        """Require the full word 'yes' when little space would remain."""
        hardware = apple()
        hardware = replace(hardware, storage=replace(hardware.storage, free_bytes=5 * GB))
        client = FakeOllama(pull_installs=installed_entry(QWEN7))
        code, io = self.setup(client, ["", "y"], hardware=hardware)
        self.assertEqual(code, 1)  # "y" is not enough
        self.assertEqual(client.names("pull"), [])
        code, io = self.setup(client, ["", "yes"], hardware=hardware)
        self.assertEqual(code, 0)

    def test_unknown_storage_requires_typing_yes(self) -> None:
        """Warn clearly when free storage is unknown."""
        hardware = apple()
        hardware = replace(hardware, storage=replace(hardware.storage, free_bytes=None))
        client = FakeOllama(pull_installs=installed_entry(QWEN7))
        code, io = self.setup(client, ["", "no"], hardware=hardware)
        self.assertEqual(code, 1)
        self.assertIn("free storage could not be checked", io.output)
        self.assertEqual(client.names("pull"), [])

    def test_remote_endpoint_is_never_used_for_downloads(self) -> None:
        """Ask the user to pull on the remote server instead."""
        self.write_config('[ollama]\nhost = "http://gpu-box:11434"\n')
        client = FakeOllama(base_url="http://gpu-box:11434")
        code, io = self.setup(client, [""])
        self.assertEqual(code, 1)
        self.assertIn("runs on another machine", io.output)
        self.assertEqual(client.names("pull"), [])


class DownloadFailureTests(SetupTestCase):
    """Verify download failures never activate anything or fall back."""

    def run_failed_download(self, events) -> tuple[int, FakeIO, FakeOllama]:
        """Accept the recommended download with the given pull behaviour."""
        client = FakeOllama(pull_events=events)
        code, io = self.setup(client, ["", "y"])
        self.assertEqual(client.names("pull"), [QWEN7], "exactly one pull, no fallback")
        self.assertEqual(self.configured_model(), QWEN7)  # default, never written
        self.assertNotIn("\nmodel = ", self.config.read_text())
        self.assertIsNone(read_state(self.state))
        return code, io, client

    def test_invalid_model_name(self) -> None:
        """Explain an unknown model name."""
        code, io, _ = self.run_failed_download([{"error": "pull model manifest: file does not exist"}])
        self.assertEqual(code, 1)
        self.assertIn("could not find this model name", io.output)

    def test_disk_full(self) -> None:
        """Explain a disk-space error."""
        code, io, _ = self.run_failed_download(
            [{"status": "pulling abc", "total": 10, "completed": 1},
             {"error": "write /models/blob: no space left on device"}])
        self.assertIn("Not enough disk space", io.output)

    def test_interrupted_download(self) -> None:
        """Report a dropped connection as interrupted."""
        code, io, _ = self.run_failed_download(
            [{"status": "pulling abc", "total": 10, "completed": 1}, httpx.ReadError("reset")])
        self.assertIn("Download interrupted", io.output)

    def test_download_without_success(self) -> None:
        """Do not trust a stream that ends without success."""
        code, io, _ = self.run_failed_download([{"status": "pulling manifest"}])
        self.assertIn("without reporting success", io.output)

    def test_network_failure(self) -> None:
        """Report network errors."""
        code, io, _ = self.run_failed_download(httpx.ConnectError("offline"))
        self.assertIn("Download failed", io.output)

    def test_ctrl_c_during_download(self) -> None:
        """Stop safely on Ctrl+C during a download."""
        client = FakeOllama(pull_events=[{"status": "pulling manifest"}, KeyboardInterrupt()])
        code, io = self.setup(client, ["", "y"])
        self.assertEqual(code, 130)
        self.assertIn("Nothing was deleted or activated", io.output)
        self.assertIn("No configuration changes were made", io.output)
        self.assertIsNone(read_state(self.state))


class VerificationTests(SetupTestCase):
    """Verify that only fully verified models are activated."""

    def run_download(self, client: FakeOllama, answers=("", "y")) -> tuple[int, FakeIO]:
        """Download the recommended model with the given fake behaviour."""
        return self.setup(client, list(answers))

    def assert_not_activated(self, io: FakeIO) -> None:
        """Check that nothing was activated or recorded."""
        self.assertIn("was not activated", io.output)
        self.assertNotIn("\nmodel = ", self.config.read_text())
        self.assertIsNone(read_state(self.state))

    def test_not_discovered_after_download(self) -> None:
        """Fail when Ollama does not list the model after reporting success."""
        code, io = self.run_download(FakeOllama(pull_installs=None))
        self.assertEqual(code, 1)
        self.assertIn("Ollama cannot find", io.output)
        self.assert_not_activated(io)

    def test_metadata_inspection_failure(self) -> None:
        """Fail when the model's metadata cannot be read."""
        tag, _ = installed_entry(QWEN7)
        code, io = self.run_download(FakeOllama(pull_installs=(tag, ValueError("bad"))))
        self.assertEqual(code, 1)
        self.assertIn("Could not read", io.output)
        self.assert_not_activated(io)

    def test_inference_failure(self) -> None:
        """Fail when the test prompt errors or returns nothing."""
        for reply in (httpx.ReadTimeout("slow"), {"role": "assistant", "content": "  "}):
            with self.subTest(reply=reply):
                self.state.unlink(missing_ok=True)
                client = FakeOllama(pull_installs=installed_entry(QWEN7),
                                    chat_replies={"inference": reply})
                code, io = self.run_download(client)
                self.assertEqual(code, 1)
                self.assertIn("Local inference test failed", io.output)
                self.assert_not_activated(io)

    def test_compatibility_change_after_download(self) -> None:
        """Re-check against real metadata and refuse if it no longer fits."""
        huge = installed_entry(QWEN7, size=40 * GB)
        code, io = self.run_download(FakeOllama(pull_installs=huge))
        self.assertEqual(code, 1)
        self.assertIn("Reassessment: Unsupported", io.output)
        self.assert_not_activated(io)

    def test_tool_check_results(self) -> None:
        """Distinguish structured, text-only and missing tool calls."""
        cases = {
            "text_only": {"role": "assistant",
                          "content": '{"name": "report_ready", "arguments": {"status": "ok"}}'},
            "not_observed": {"role": "assistant", "content": "ok"},
            "failed": httpx.ReadTimeout("slow"),
        }
        for expected, reply in cases.items():
            with self.subTest(expected=expected):
                client = FakeOllama(installed={QWEN7: installed_entry(QWEN7)},
                                    chat_replies={"tool": reply})
                code, io = self.setup(client, [""])
                self.assertEqual(code, 0)  # tool calling is reported, not required
                self.assertIn(f"Tool calling: {expected.replace('_', ' ')}", io.output)
                self.assertEqual(read_state(self.state).tool_check, expected)

    def test_tools_not_tested_without_reported_support(self) -> None:
        """Skip the tool test when Ollama reports no tool support."""
        client = FakeOllama(installed={QWEN7: installed_entry(QWEN7, capabilities=("completion",))})
        code, io = self.setup(client, [""])
        self.assertEqual(code, 0)
        self.assertEqual([call for call in client.calls if call[:2] == ("chat", "tool")], [])
        self.assertIn("Tool calling: not tested", io.output)


class ConfigurationSafetyTests(SetupTestCase):
    """Verify configuration writes are safe and recoverable."""

    def test_config_write_failure_keeps_previous_config(self) -> None:
        """Keep the last known-good config when saving fails."""
        text = '[ollama]\nmodel = "llama3.1:8b"\n'
        self.write_config(text)
        client = FakeOllama(installed={QWEN7: installed_entry(QWEN7),
                                       "llama3.1:8b": installed_entry("llama3.1:8b",
                                                                      capabilities=("completion",))})
        with mock.patch.object(editor.os, "replace", side_effect=OSError("disk full")):
            code, io = self.setup(client, ["2", "y"])
        self.assertEqual(code, 1)
        self.assertIn("previous configuration was kept", io.output)
        self.assertEqual(self.config.read_text(), text)
        self.assertEqual(list(self.config.parent.glob(".config.toml.*")), [])
        self.assertIsNone(read_state(self.state))

    def test_ctrl_c_at_a_prompt(self) -> None:
        """Cancel without changes on Ctrl+C."""
        code, io = self.setup(FakeOllama(installed={QWEN7: installed_entry(QWEN7)}),
                              [KeyboardInterrupt()])
        self.assertEqual(code, 130)
        self.assertIn("No configuration changes were made", io.output)

    def test_quit_from_menu(self) -> None:
        """Quit cleanly from the model menu."""
        code, io = self.setup(FakeOllama(installed={QWEN7: installed_entry(QWEN7)}), ["q"])
        self.assertEqual(code, 1)
        self.assertIn("No changes were made", io.output)

    def test_environment_override_is_disclosed(self) -> None:
        """Warn when CODER_AI_MODEL would override the saved model."""
        client = FakeOllama(installed={QWEN15: QWEN15_ENTRY})
        code, io = self.setup(client, ["", "y"], hardware=apple(8),
                              env={"CODER_AI_MODEL": "something-else:1b"})
        self.assertIn("CODER_AI_MODEL=something-else:1b", io.output)

    def test_no_models_are_ever_deleted(self) -> None:
        """Use no endpoint that removes or changes models in any scenario."""
        client = FakeOllama(pull_events=[{"error": "boom"}])
        self.setup(client, ["", "y"])
        self.assert_only_safe_calls(client)
        self.assertFalse(hasattr(client, "delete"))


class ConfigEditorTests(unittest.TestCase):
    """Verify the config editor keeps unrelated content."""

    def test_replaces_commented_template_line(self) -> None:
        """Activate the commented model line in the default template."""
        from coder_ai.config.settings import DEFAULT_CONFIG_TEMPLATE
        text = with_model(DEFAULT_CONFIG_TEMPLATE, "m:1")
        self.assertIn('\nmodel = "m:1"\n', text)
        self.assertIn('# host = "http://localhost:11434"', text)
        self.assertNotIn("# model =", text)

    def test_replaces_existing_line_only_in_ollama_section(self) -> None:
        """Leave other sections' model keys alone."""
        text = '[other]\nmodel = "keep"\n[ollama]\nmodel = "old"\n'
        self.assertEqual(with_model(text, "new"), '[other]\nmodel = "keep"\n[ollama]\nmodel = "new"\n')

    def test_adds_section_when_missing(self) -> None:
        """Append an [ollama] section when there is none."""
        self.assertIn('[ollama]\nmodel = "m:1"', with_model("# empty\n", "m:1"))

    def test_refuses_to_write_invalid_toml(self) -> None:
        """Validate before writing."""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.toml"
            path.write_text("[ollama\n")
            with self.assertRaises(ConfigError):
                set_configured_model(path, "m:1")
            self.assertEqual(path.read_text(), "[ollama\n")

    def test_quotes_are_escaped(self) -> None:
        """Write model names safely as TOML strings."""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.toml"
            set_configured_model(path, 'odd"name')
            self.assertEqual(load_settings(path, {}).model, 'odd"name')


class StateAndDoctorTests(unittest.TestCase):
    """Verify setup state storage and its doctor check."""

    def test_state_round_trip_and_corruption(self) -> None:
        """Save, load and ignore corrupt state."""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / STATE_FILENAME
            state = SetupState(QWEN7, "2026-11-27T00:00:00+00:00", "compatible", 1.2,
                               "verified", "0.40.18")
            write_state(state, path)
            self.assertEqual(read_state(path), state)
            path.write_text("{not json")
            self.assertIsNone(read_state(path))

    def test_doctor_setup_check(self) -> None:
        """Report missing, matching and mismatched setup state."""
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / "config.toml"
            self.assertEqual(doctor._setup_state_check(config, QWEN7).status, "INFO")
            write_state(SetupState(QWEN7, "2026-11-27T00:00:00+00:00", "compatible", 1.0,
                                   "text_only", "0.40.18"), config.parent / STATE_FILENAME)
            check = doctor._setup_state_check(config, QWEN7)
            self.assertEqual(check.status, "OK")
            self.assertEqual(doctor._setup_state_check(config, "other:1").status, "WARN")


class HardwareVariationTests(SetupTestCase):
    """Verify recommendations adapt to the hardware."""

    def test_small_mac_gets_a_smaller_download(self) -> None:
        """Recommend a model that fits an 8 GB Mac."""
        code, io = self.setup(FakeOllama(), ["", ""], hardware=apple(8))
        self.assertIn(f"Recommended download:\n    {QWEN15}", io.output)

    def test_cpu_only_pc_discloses_limitations(self) -> None:
        """Show CPU-only limitations during review."""
        code, io = self.setup(FakeOllama(), ["", ""], hardware=integrated_intel())
        self.assertIn("run on the CPU", io.output)


if __name__ == "__main__":
    unittest.main()
