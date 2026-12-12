"""Tests for Ollama detection and read-only model discovery with mocked APIs."""

import json
import subprocess
import unittest
from pathlib import Path
from unittest import mock

import httpx

import audit_isolation  # noqa: F401  Keeps tests off the real audit journal.

from coder_ai.config.settings import ConfigError, Settings
from coder_ai.core.ollama_client import OllamaClient
from coder_ai.models import discover_models
from coder_ai.models import ollama as ollama_module
from coder_ai.models.inventory import collect_inventory
from coder_ai.models.ollama import cli_version, detect_ollama
from coder_ai.models.report import format_inventory
from coder_ai.models.schema import (
    SOURCE_INFERRED,
    SOURCE_SHOW,
    SOURCE_TAGS,
    STATE_MISCONFIGURED,
    STATE_NOT_INSTALLED,
    STATE_READY,
    STATE_STOPPED,
    STATE_UNREACHABLE,
    ModelInventory,
)

SRC = Path(__file__).resolve().parents[1] / "src" / "coder_ai"
LOCAL = Settings("http://localhost:11434", "qwen2.5-coder:7b")
REMOTE = Settings("http://gpu-box:11434", "qwen2.5-coder:7b")

QWEN_TAG = {
    "name": "qwen2.5-coder:7b", "model": "qwen2.5-coder:7b",
    "modified_at": "2026-11-27T00:09:35.229111665+06:00", "size": 4683087561,
    "digest": "dae161e27b0e90dd1856c8bb3209201fd6736d8eb66298e75ed87571486f4364",
    "details": {"parent_model": "", "format": "gguf", "family": "qwen2", "families": ["qwen2"],
                "parameter_size": "7.6B", "quantization_level": "Q4_K_M"},
}
QWEN_SHOW = {
    "details": {"format": "gguf", "family": "qwen2", "families": ["qwen2"],
                "parameter_size": "7.6B", "quantization_level": "Q4_K_M"},
    "model_info": {"general.architecture": "qwen2", "general.parameter_count": 7615616512,
                   "qwen2.context_length": 32768, "qwen2.embedding_length": 3584},
    "capabilities": ["completion", "tools", "insert"],
    "license": "...", "modelfile": "...", "template": "...",
}


def http_status_error(status: int, body: dict | None = None) -> httpx.HTTPStatusError:
    """Build an HTTPStatusError with an optional JSON body."""
    request = httpx.Request("POST", "http://localhost:11434/api/show")
    response = httpx.Response(status, json=body or {}, request=request)
    return httpx.HTTPStatusError(f"HTTP {status}", request=request, response=response)


class FakeClient:
    """Serve canned Ollama API replies; exposes only read-only endpoints."""

    def __init__(self, version: object = "0.40.18", tags: object = None,
                 shows: dict[str, object] | None = None,
                 base_url: str = "http://localhost:11434") -> None:
        """Store canned replies; values that are exceptions are raised."""
        self.base_url = base_url
        self._version = version
        self._tags = {"models": [QWEN_TAG]} if tags is None else tags
        self._shows = {"qwen2.5-coder:7b": QWEN_SHOW} if shows is None else shows
        self.calls: list[tuple[str, ...]] = []

    @staticmethod
    def _reply(value: object) -> object:
        """Return the value or raise it if it is an exception."""
        if isinstance(value, Exception):
            raise value
        return value

    def version(self) -> object:
        """Return the canned /api/version reply."""
        self.calls.append(("version",))
        return self._reply(self._version)

    def tags(self) -> object:
        """Return the canned /api/tags reply."""
        self.calls.append(("tags",))
        return self._reply(self._tags)

    def show(self, name: str) -> object:
        """Return the canned /api/show reply for a model."""
        self.calls.append(("show", name))
        return self._reply(self._shows.get(name, {}))


class OllamaDetectionMixin:
    """Patch CLI discovery so tests do not depend on the real machine."""

    cli_path: Path | None = Path("/usr/local/bin/ollama")
    cli_version_value: str | None = "0.40.18"

    def setUp(self) -> None:
        """Patch find_cli and cli_version."""
        for name, value in (("find_cli", self.cli_path), ("cli_version", self.cli_version_value)):
            patcher = mock.patch.object(ollama_module, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)  # type: ignore[attr-defined]


class DetectionTests(OllamaDetectionMixin, unittest.TestCase):
    """Verify installation and service status are reported separately."""

    def test_installed_and_running(self) -> None:
        """Report ready with CLI and API versions."""
        status = detect_ollama(LOCAL, "default", FakeClient())
        self.assertEqual(status.state, STATE_READY)
        self.assertTrue(status.cli_installed and status.api_reachable and status.local)
        self.assertEqual((status.cli_version, status.api_version), ("0.40.18", "0.40.18"))
        self.assertEqual(status.cli_path, "/usr/local/bin/ollama")

    def test_installed_but_stopped(self) -> None:
        """Report stopped (not missing) when the CLI exists but the API refuses."""
        status = detect_ollama(LOCAL, "default", FakeClient(version=httpx.ConnectError("refused")))
        self.assertEqual(status.state, STATE_STOPPED)
        self.assertTrue(status.cli_installed)
        self.assertFalse(status.api_reachable)
        self.assertIn("ollama serve", status.message)

    def test_timeout_is_unreachable(self) -> None:
        """Report a timeout distinctly from a refused connection."""
        status = detect_ollama(LOCAL, "default", FakeClient(version=httpx.ReadTimeout("slow")))
        self.assertEqual(status.state, STATE_UNREACHABLE)
        self.assertIn("Timed out", status.message)

    def test_remote_host_unreachable(self) -> None:
        """Report unreachable for a remote host, never 'not installed'."""
        status = detect_ollama(REMOTE, "config", FakeClient(version=httpx.ConnectError("no route")))
        self.assertEqual(status.state, STATE_UNREACHABLE)
        self.assertFalse(status.local)
        self.assertIn("remote host", status.message)

    def test_custom_host_is_used_unchanged(self) -> None:
        """Report exactly the configured host and its source."""
        status = detect_ollama(REMOTE, "CODER_AI_OLLAMA_HOST", FakeClient())
        self.assertEqual((status.host, status.host_source), ("http://gpu-box:11434", "CODER_AI_OLLAMA_HOST"))
        self.assertFalse(status.local)

    def test_non_ollama_server_is_misconfigured(self) -> None:
        """Treat an open port that is not Ollama as misconfigured, not installed."""
        status = detect_ollama(LOCAL, "default", FakeClient(version=http_status_error(404)))
        self.assertEqual(status.state, STATE_MISCONFIGURED)
        self.assertIn("HTTP 404", status.message)

    def test_malformed_version_response(self) -> None:
        """Reject /api/version replies without a version string."""
        for body in ({"version": 5}, {"version": ""}, ["0.1"], {}):
            with self.subTest(body=body):
                response = httpx.Response(200, json=body, request=httpx.Request("GET", "http://x"))
                with mock.patch("coder_ai.core.ollama_client.httpx.get", return_value=response):
                    status = detect_ollama(LOCAL, "default", OllamaClient())
                self.assertEqual(status.state, STATE_MISCONFIGURED)
                self.assertIsNone(status.api_version)


class MissingCliTests(OllamaDetectionMixin, unittest.TestCase):
    """Verify behaviour when no Ollama CLI is installed."""

    cli_path = None
    cli_version_value = None

    def test_ollama_missing(self) -> None:
        """Report not installed with a download link when nothing answers locally."""
        status = detect_ollama(LOCAL, "default", FakeClient(version=httpx.ConnectError("refused")))
        self.assertEqual(status.state, STATE_NOT_INSTALLED)
        self.assertFalse(status.cli_installed)
        self.assertIn("https://ollama.com/download", status.message)

    def test_api_running_without_cli(self) -> None:
        """Report ready but not installed when only the API answers (e.g. Docker)."""
        status = detect_ollama(LOCAL, "default", FakeClient())
        self.assertEqual(status.state, STATE_READY)
        self.assertFalse(status.cli_installed)
        self.assertTrue(any("no Ollama CLI was found" in note for note in status.notes))


class CliVersionTests(unittest.TestCase):
    """Verify `ollama --version` parsing and failure handling."""

    def run_version(self, **result: object) -> tuple[str | None, list[str]]:
        """Run cli_version with a patched subprocess.run."""
        notes: list[str] = []
        with mock.patch("coder_ai.models.ollama.subprocess.run", **result) as run:
            version = cli_version(Path("/usr/local/bin/ollama"), notes)
        if "return_value" in result:
            self.assertEqual(run.call_args.args[0], ["/usr/local/bin/ollama", "--version"])
            self.assertNotIn("shell", run.call_args.kwargs)
        return version, notes

    def test_version_from_stdout(self) -> None:
        """Parse the normal version line."""
        output = subprocess.CompletedProcess([], 0, "ollama version is 0.40.18\n", "")
        self.assertEqual(self.run_version(return_value=output)[0], "0.40.18")

    def test_version_when_server_is_down(self) -> None:
        """Parse the client version printed as a warning when no server runs."""
        output = subprocess.CompletedProcess(
            [], 0, "", "Warning: could not connect to a running Ollama instance\n"
                       "Warning: client version is 0.5.7\n")
        self.assertEqual(self.run_version(return_value=output)[0], "0.5.7")

    def test_timeout_and_errors_are_noted(self) -> None:
        """Return None with a note on timeout, OS errors or unexpected output."""
        cases = (
            {"side_effect": subprocess.TimeoutExpired("ollama", 5)},
            {"side_effect": PermissionError("denied")},
            {"return_value": subprocess.CompletedProcess([], 1, "garbage", "")},
        )
        for case in cases:
            with self.subTest(case=case):
                version, notes = self.run_version(**case)
                self.assertIsNone(version)
                self.assertEqual(len(notes), 1)

    def test_find_cli_checks_standard_locations(self) -> None:
        """Find Ollama in a standard location when it is not on PATH."""
        with mock.patch("coder_ai.models.ollama.shutil.which", return_value=None), \
             mock.patch.object(ollama_module, "known_cli_locations",
                               return_value=[Path(__file__)]):
            self.assertEqual(ollama_module.find_cli(), Path(__file__))


def ready_status():
    """Return a ready status, with an installed CLI, for discovery tests."""
    with mock.patch.object(ollama_module, "find_cli", return_value=Path("/usr/bin/ollama")), \
         mock.patch.object(ollama_module, "cli_version", return_value="0.40.18"):
        return detect_ollama(LOCAL, "default", FakeClient())


class DiscoveryTests(unittest.TestCase):
    """Verify model listing and metadata parsing."""

    def discover(self, client: FakeClient, inspect: object = True) -> ModelInventory:
        """Run discovery against a fake client."""
        return discover_models(client, ready_status(), inspect)  # type: ignore[arg-type]

    def test_no_models(self) -> None:
        """Report a complete, empty inventory."""
        inventory = self.discover(FakeClient(tags={"models": []}))
        self.assertTrue(inventory.complete)
        self.assertEqual(inventory.count, 0)
        self.assertIn("No models are installed", format_inventory(inventory))

    def test_one_model_with_full_metadata(self) -> None:
        """Collect reported metadata and record each value's source."""
        (model,) = self.discover(FakeClient()).models
        self.assertEqual((model.name, model.model, model.tag), ("qwen2.5-coder:7b", "qwen2.5-coder", "7b"))
        self.assertTrue(model.digest.startswith("dae161e27b0e"))
        self.assertEqual(model.size_bytes, 4683087561)
        self.assertEqual((model.format, model.family, model.architecture), ("gguf", "qwen2", "qwen2"))
        self.assertEqual((model.parameter_size, model.parameter_count), ("7.6B", 7615616512))
        self.assertEqual(model.quantization_level, "Q4_K_M")
        self.assertEqual((model.context_length, model.embedding_length), (32768, 3584))
        self.assertEqual(model.capabilities, ("completion", "tools", "insert"))
        self.assertTrue(model.inspected)
        self.assertFalse(model.remote)
        self.assertEqual(model.sources["digest"], SOURCE_TAGS)
        self.assertEqual(model.sources["context_length"], SOURCE_SHOW)
        self.assertEqual(model.sources["capabilities"], SOURCE_SHOW)
        self.assertEqual(model.sources["remote"], SOURCE_INFERRED)
        self.assertNotIn("tag", model.sources)  # reported in the name, not inferred

    def test_tags_only_metadata_when_not_inspected(self) -> None:
        """Use newer /api/tags fields when /api/show is not called."""
        tag = {**QWEN_TAG, "capabilities": ["completion"],
               "details": {**QWEN_TAG["details"], "context_length": 32768}}
        client = FakeClient(tags={"models": [tag]})
        (model,) = self.discover(client, inspect=False).models
        self.assertNotIn(("show", "qwen2.5-coder:7b"), client.calls)
        self.assertEqual((model.context_length, model.sources["context_length"]), (32768, SOURCE_TAGS))
        self.assertEqual(model.capabilities, ("completion",))
        self.assertFalse(model.inspected)

    def test_multiple_families(self) -> None:
        """Parse models from different families without Qwen assumptions."""
        tags = {"models": [
            {"name": "llama3.1:8b", "details": {"family": "llama", "parameter_size": "8.0B"}},
            {"name": "gemma3:4b", "details": {"family": "gemma3", "parameter_size": "4.3B"}},
            {"name": "deepseek-coder-v2:16b", "details": {"family": "deepseek2"}},
        ]}
        shows = {
            "llama3.1:8b": {"model_info": {"general.architecture": "llama",
                                           "llama.context_length": 131072},
                            "capabilities": ["completion", "tools"]},
            "gemma3:4b": {"model_info": {"general.architecture": "gemma3",
                                         "gemma3.context_length": 131072},
                          "capabilities": ["completion", "vision"]},
            "deepseek-coder-v2:16b": {"capabilities": ["completion", "insert"]},
        }
        llama, gemma, deepseek = self.discover(FakeClient(tags=tags, shows=shows)).models
        self.assertEqual((llama.family, llama.context_length), ("llama", 131072))
        self.assertEqual((gemma.family, gemma.architecture), ("gemma3", "gemma3"))
        self.assertIsNone(deepseek.context_length)  # not reported, not guessed

    def test_tool_capability(self) -> None:
        """Distinguish tool-capable, not tool-capable and unknown models."""
        tags = {"models": [{"name": "a:1"}, {"name": "b:1"}, {"name": "c:1"}]}
        shows = {"a:1": {"capabilities": ["completion", "tools"]},
                 "b:1": {"capabilities": ["completion"]},
                 "c:1": {}}
        a, b, c = self.discover(FakeClient(tags=tags, shows=shows)).models
        self.assertIs(a.has_capability("tools"), True)
        self.assertIs(b.has_capability("tools"), False)
        self.assertIsNone(c.has_capability("tools"))

    def test_missing_metadata_stays_unknown(self) -> None:
        """Leave every unreported field as None."""
        (model,) = self.discover(FakeClient(tags={"models": [{"name": "bare"}]}, shows={})).models
        self.assertEqual((model.model, model.tag, model.sources["tag"]), ("bare", "latest", SOURCE_INFERRED))
        for field in ("digest", "size_bytes", "family", "parameter_size", "quantization_level",
                      "context_length", "architecture", "capabilities"):
            self.assertIsNone(getattr(model, field), field)
        self.assertIn("-", format_inventory(self.discover(FakeClient(tags={"models": [{"name": "bare"}]}))))

    def test_empty_capability_list_is_reported_not_unknown(self) -> None:
        """Keep an explicitly empty capability list."""
        (model,) = self.discover(FakeClient(tags={"models": [{"name": "x:1"}]},
                                            shows={"x:1": {"capabilities": []}})).models
        self.assertEqual(model.capabilities, ())
        self.assertIs(model.has_capability("tools"), False)

    def test_individual_show_failure_does_not_abort(self) -> None:
        """Record a failed inspection and keep discovering the other models."""
        tags = {"models": [{"name": "good:1"}, {"name": "broken:1"}, {"name": "slow:1"}]}
        shows = {"good:1": {"capabilities": ["completion"]},
                 "broken:1": http_status_error(404, {"error": "model 'broken:1' not found"}),
                 "slow:1": httpx.ReadTimeout("slow")}
        inventory = self.discover(FakeClient(tags=tags, shows=shows))
        good, broken, slow = inventory.models
        self.assertTrue(inventory.complete)
        self.assertTrue(good.inspected)
        self.assertEqual(broken.inspection_error, "HTTP 404: model 'broken:1' not found")
        self.assertFalse(broken.inspected)
        self.assertIsNotNone(slow.inspection_error)
        self.assertEqual(len(inventory.errors), 2)

    def test_malformed_tags_responses(self) -> None:
        """Report an incomplete inventory for unusable /api/tags replies."""
        for tags in ({"models": "nope"}, {}, ValueError("not json"), httpx.ConnectError("gone")):
            with self.subTest(tags=tags):
                inventory = self.discover(FakeClient(tags=tags))
                self.assertFalse(inventory.complete)
                self.assertEqual(inventory.count, 0)
                self.assertTrue(inventory.errors)

    def test_malformed_entries_and_fields_are_skipped(self) -> None:
        """Skip bad entries and ignore fields with the wrong types."""
        tags = {"models": ["oops", {"size": 5}, {"name": "ok:1", "size": "big",
                                                  "details": ["wrong"]}]}
        shows = {"ok:1": {"model_info": ["wrong"], "capabilities": "tools", "details": 3}}
        inventory = self.discover(FakeClient(tags=tags, shows=shows))
        (model,) = inventory.models
        self.assertIsNone(model.size_bytes)
        self.assertIsNone(model.capabilities)
        self.assertEqual(len(inventory.errors), 2)

    def test_large_inventory(self) -> None:
        """Handle hundreds of models."""
        names = [f"model-{index}:q4" for index in range(250)]
        client = FakeClient(tags={"models": [{"name": name, "size": 1000} for name in names]},
                            shows={name: {"capabilities": ["completion"]} for name in names})
        inventory = self.discover(client)
        self.assertEqual(inventory.count, 250)
        self.assertEqual(len(format_inventory(inventory).splitlines()), 250 + 6)

    def test_cloud_models_are_flagged(self) -> None:
        """Mark cloud models reported by Ollama or named as cloud models."""
        tags = {"models": [{"name": "gpt-oss:120b-cloud"},
                           {"name": "kimi:latest", "remote_host": "https://ollama.com:443"}]}
        named, reported = self.discover(FakeClient(tags=tags, shows={})).models
        self.assertEqual((named.remote, named.sources["remote"]), (True, SOURCE_INFERRED))
        self.assertEqual((reported.remote, reported.sources["remote"]), (True, SOURCE_TAGS))
        self.assertIn("(cloud)", format_inventory(self.discover(FakeClient(tags=tags, shows={}))))

    def test_registry_names_with_ports(self) -> None:
        """Do not treat a registry port as a tag."""
        (model,) = self.discover(FakeClient(tags={"models": [{"name": "localhost:5000/team/coder"}]},
                                            shows={})).models
        self.assertEqual((model.model, model.tag), ("localhost:5000/team/coder", "latest"))

    def test_inspect_subset_only(self) -> None:
        """Inspect only the requested models."""
        client = FakeClient(tags={"models": [{"name": "a:1"}, {"name": "b:1"}]}, shows={})
        self.discover(client, inspect={"b:1"})
        self.assertEqual([call for call in client.calls if call[0] == "show"], [("show", "b:1")])

    def test_unavailable_ollama_makes_no_model_requests(self) -> None:
        """Skip listing when Ollama is not ready."""
        client = FakeClient(version=httpx.ConnectError("refused"))
        with mock.patch.object(ollama_module, "find_cli", return_value=None):
            status = detect_ollama(LOCAL, "default", client)
        inventory = discover_models(client, status)  # type: ignore[arg-type]
        self.assertEqual(client.calls, [("version",)])
        self.assertFalse(inventory.complete)

    def test_json_is_serializable_and_complete(self) -> None:
        """Serialize status, models, sources and errors."""
        data = json.loads(json.dumps(self.discover(FakeClient()).to_dict()))
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(data["model_count"], 1)
        self.assertEqual(data["status"]["state"], STATE_READY)
        model = data["models"][0]
        self.assertEqual(model["capabilities"], ["completion", "tools", "insert"])
        self.assertEqual(model["sources"]["capabilities"], "show")

    def test_control_characters_are_stripped_from_output(self) -> None:
        """Prevent model names from injecting terminal escape sequences."""
        text = format_inventory(self.discover(FakeClient(tags={"models": [{"name": "evil\x1b[2Jname"}]},
                                                         shows={})))
        self.assertNotIn("\x1b", text)
        self.assertIn("evil[2Jname", text)


class ClientTests(unittest.TestCase):
    """Verify the new read-only client endpoints."""

    def test_show_posts_model_name(self) -> None:
        """POST the model name to /api/show and return the object."""
        response = httpx.Response(200, json={"capabilities": []},
                                  request=httpx.Request("POST", "http://x/api/show"))
        with mock.patch("coder_ai.core.ollama_client.httpx.post", return_value=response) as post:
            self.assertEqual(OllamaClient().show("m:1"), {"capabilities": []})
        post.assert_called_once_with("http://localhost:11434/api/show", json={"model": "m:1"},
                                     timeout=10.0)

    def test_tags_rejects_non_objects(self) -> None:
        """Raise ValueError when /api/tags is not a JSON object."""
        response = httpx.Response(200, json=[], request=httpx.Request("GET", "http://x/api/tags"))
        with mock.patch("coder_ai.core.ollama_client.httpx.get", return_value=response):
            with self.assertRaises(ValueError):
                OllamaClient().tags()


class InventoryTests(OllamaDetectionMixin, unittest.TestCase):
    """Verify collect_inventory uses the configured settings and exit codes."""

    def test_uses_configured_custom_host(self) -> None:
        """Build the client from the configured host without changing it."""
        created: list[str] = []

        def factory(model: str, base_url: str) -> FakeClient:
            """Record the host and return a fake client."""
            created.append(base_url)
            return FakeClient(base_url=base_url)

        with mock.patch("coder_ai.models.inventory.resolve_settings",
                        return_value=(REMOTE, {"ollama_host": "config", "model": "default"})), \
             mock.patch("coder_ai.models.inventory.OllamaClient", side_effect=factory):
            inventory, code = collect_inventory()
        self.assertEqual(created, ["http://gpu-box:11434"])
        self.assertEqual((inventory.status.host, code), ("http://gpu-box:11434", 0))

    def test_invalid_host_config(self) -> None:
        """Return exit code 2 and a misconfigured status for an invalid host."""
        with mock.patch("coder_ai.models.inventory.resolve_settings",
                        side_effect=ConfigError("Invalid Ollama host 'ftp://x'")):
            inventory, code = collect_inventory()
        self.assertEqual((code, inventory.status.state), (2, STATE_MISCONFIGURED))
        self.assertIn("invalid", inventory.status.message)

    def test_unavailable_exit_code(self) -> None:
        """Return exit code 1 when Ollama is stopped."""
        with mock.patch("coder_ai.models.inventory.resolve_settings",
                        return_value=(LOCAL, {"ollama_host": "default", "model": "default"})), \
             mock.patch("coder_ai.models.inventory.OllamaClient",
                        return_value=FakeClient(version=httpx.ConnectError("refused"))):
            inventory, code = collect_inventory()
        self.assertEqual((code, inventory.status.state), (1, STATE_STOPPED))


class ReadOnlyGuaranteeTests(unittest.TestCase):
    """Verify the code never calls Ollama endpoints or commands that change models."""

    def test_no_mutating_endpoints_or_commands_in_source(self) -> None:
        """Search the package for delete, create, copy, push and rm usage."""
        forbidden = ("/api/delete", "/api/create", "/api/copy", "/api/push",
                     '"rm"', '"pull"', "ollama rm", "ollama pull\"")
        for path in SRC.rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            for word in forbidden:
                with self.subTest(file=path.name, word=word):
                    self.assertNotIn(word, text)

    def test_pull_is_confined_to_the_consented_download_step(self) -> None:
        """Allow /api/pull only in the client, and pull() calls only in download.py."""
        for path in SRC.rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            relative = path.relative_to(SRC).as_posix()
            with self.subTest(file=relative):
                if "/api/pull" in text:
                    self.assertEqual(relative, "core/ollama_client.py")
                if ".pull(" in text:
                    self.assertEqual(relative, "setup/download.py")


if __name__ == "__main__":
    unittest.main()
