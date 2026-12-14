"""Tests for structured tool-call validation, the validation store, readiness and CLI."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx

import audit_isolation  # noqa: F401  Keeps tests off the real audit journal.

from coder_ai import cli
from coder_ai.compatibility import assess_model
from coder_ai.models.schema import STATE_READY, ModelInfo, ModelInventory, OllamaStatus
from coder_ai.providers import InvalidResponse
from coder_ai.providers.ollama import reply_from_message
from coder_ai.tools.readiness import readiness_rows, recommend_for_tools, run_tests
from coder_ai.tools.validation import (
    ATTEMPT_INVALID,
    ATTEMPT_STRUCTURED,
    ATTEMPT_TEXT,
    FAILED,
    NOT_OBSERVED,
    PROTOCOL_VERSION,
    TEST_PROMPTS,
    TEXT_ONLY,
    VERIFIED,
    ValidationResult,
    classify_reply,
    text_only_reason,
    validate_tool_calling,
)
from coder_ai.tools.validation_store import ValidationStore
from test_compatibility import apple, model as described_model
from test_tools import ScriptedClient, reply

GOOD = reply(calls=[{"function": {"name": "report_ready", "arguments": {"status": "ok"}}}])


def structured(**arguments: object) -> dict:
    """Return a structured call to the test tool with the given arguments."""
    return reply(calls=[{"function": {"name": "report_ready", "arguments": arguments}}])


class ClassifyReplyTests(unittest.TestCase):
    """Verify single replies are classified from tool_calls only."""

    def test_genuine_structured_call(self) -> None:
        """Accept a schema-valid structured call."""
        self.assertEqual(classify_reply(reply_from_message(GOOD))[0], ATTEMPT_STRUCTURED)

    def test_string_arguments_in_structured_call(self) -> None:
        """Accept JSON string arguments inside message.tool_calls (Ollama wire format)."""
        message = reply(calls=[{"function": {"name": "report_ready",
                                               "arguments": '{"status": "ok"}'}}])
        self.assertEqual(classify_reply(reply_from_message(message))[0], ATTEMPT_STRUCTURED)

    def test_text_representations_are_never_calls(self) -> None:
        """Treat JSON, Markdown, <tool_call> and prose as text."""
        for content in ('{"name": "report_ready", "arguments": {"status": "ok"}}',
                        '```json\n{"name": "report_ready"}\n```',
                        '<tool_call>{"name": "report_ready", "arguments": {}}</tool_call>',
                        "I will now call report_ready."):
            with self.subTest(content=content[:20]):
                self.assertEqual(classify_reply(reply_from_message(reply(content)))[0], ATTEMPT_TEXT)

    def test_invalid_structured_calls(self) -> None:
        """Reject malformed, unknown and invalid structured calls."""
        cases = [
            reply(calls={"function": {}}),  # type: ignore[arg-type]
            reply(calls=[{"no": "function"}]),
            reply(calls=[{"function": {"name": "rm_rf", "arguments": {}}}]),
            structured(status=5),
            structured(status="ok", extra=True),
            structured(),
        ]
        for message in cases:
            with self.subTest(message=str(message)[:40]):
                self.assertEqual(classify_reply(reply_from_message(message))[0], ATTEMPT_INVALID)
        # A reply that is not a message object is rejected by the adapter and never counts.
        with self.assertRaises(InvalidResponse):
            reply_from_message("not a message")

    def test_missing_and_empty_tool_calls(self) -> None:
        """Treat a plain answer, with or without an empty list, as no call."""
        self.assertEqual(classify_reply(reply_from_message(reply("Ready.")))[0], "no_call")
        self.assertEqual(classify_reply(reply_from_message(reply("Ready.", calls=[])))[0], "no_call")

    def test_text_only_reason_mentions_missing_tool_calls_field(self) -> None:
        """Explain when Ollama returns JSON in content without message.tool_calls."""
        body = '{"name": "report_ready", "arguments": {"status": "ok"}}'
        chat = reply_from_message(reply(body))
        reason = text_only_reason(chat, "Ollama")
        self.assertIn("message.tool_calls", reason)
        self.assertNotIn("execute", reason.lower())


class ValidatorTests(unittest.TestCase):
    """Verify the multi-prompt validation protocol."""

    def run_validation(self, replies: list, **kwargs) -> tuple[ValidationResult, ScriptedClient]:
        """Validate against scripted replies."""
        client = ScriptedClient(replies)
        return validate_tool_calling(client, "m:1", **kwargs), client

    def test_verified_requires_every_prompt(self) -> None:
        """Verify only after a valid structured call for all three prompts."""
        result, client = self.run_validation([GOOD, GOOD, GOOD])
        self.assertEqual((result.status, result.attempts), (VERIFIED, (ATTEMPT_STRUCTURED,) * 3))
        self.assertEqual(len(client.requests), len(TEST_PROMPTS))
        self.assertEqual(result.protocol, PROTOCOL_VERSION)
        prompts = [request["messages"][-1]["content"] for request in client.requests]
        self.assertEqual(len(set(prompts)), 3)
        self.assertEqual(client.requests[0]["tools"][0]["function"]["name"], "report_ready")

    def test_text_only_stops_early(self) -> None:
        """Stop at the first call written as text."""
        result, client = self.run_validation([reply('{"name": "report_ready", "arguments": {}}')])
        self.assertEqual(result.status, TEXT_ONLY)
        self.assertEqual(len(client.requests), 1)
        self.assertIn("plain text", result.reason)

    def test_one_good_reply_is_not_enough(self) -> None:
        """Do not verify a model that succeeds once and then writes text."""
        result, _ = self.run_validation([GOOD, reply('{"name": "report_ready"}')])
        self.assertEqual(result.status, TEXT_ONLY)

    def test_unreliable_results_are_not_observed(self) -> None:
        """Report partial success as not observed."""
        result, _ = self.run_validation([GOOD, reply("Ready."), GOOD])
        self.assertEqual(result.status, NOT_OBSERVED)
        self.assertIn("only 2 of 3", result.reason)

    def test_no_calls_at_all(self) -> None:
        """Report plain answers as not observed."""
        result, _ = self.run_validation([reply("Ready."), reply("Yes."), reply("Ok.")])
        self.assertEqual(result.status, NOT_OBSERVED)

    def test_invalid_structured_call_fails(self) -> None:
        """Fail on unknown tools, bad arguments or malformed calls."""
        for bad in (structured(status=1), structured(status="ok", command="rm -rf /"),
                    reply(calls=[{"function": {"name": "shell", "arguments": {"cmd": "ls"}}}])):
            with self.subTest(bad=str(bad)[:50]):
                result, _ = self.run_validation([bad])
                self.assertEqual(result.status, FAILED)

    def test_connection_and_missing_model_failures(self) -> None:
        """Fail with a clear reason when Ollama or the model is unavailable."""
        missing = httpx.HTTPStatusError("404", request=httpx.Request("POST", "http://x"),
                                        response=httpx.Response(404))
        for error, text in ((httpx.ConnectError("down"), "Cannot connect"),
                            (missing, "does not have the model"),
                            (httpx.ReadTimeout("slow"), "did not answer in time")):
            with self.subTest(text=text):
                result, _ = self.run_validation([error])
                self.assertEqual(result.status, FAILED)
                self.assertIn(text, result.reason)

    def test_unload_after_is_passed_through(self) -> None:
        """Let callers unload models after testing (Ollama keep_alive=0)."""
        client = mock.Mock()
        client.chat_once.return_value = GOOD
        validate_tool_calling(client, "m:1", unload_after=True)
        self.assertEqual(client.chat_once.call_args.kwargs["keep_alive"], 0)


class ValidationStoreTests(unittest.TestCase):
    """Verify saved results are tied to model identity and protocol."""

    def setUp(self) -> None:
        """Create a temporary store."""
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "tool-validation.json"
        self.store = ValidationStore(self.path)

    def save(self, model: str = "m:1", status: str = VERIFIED, digest: str = "sha256:a"):
        """Save one result."""
        return self.store.save(ValidationResult(model, status, "reason"), digest, "0.40.18")

    def test_round_trip_and_identity(self) -> None:
        """Return results only for the same model build."""
        self.save()
        self.assertEqual(self.store.current("m:1", "sha256:a").status, VERIFIED)
        self.assertIsNone(self.store.current("m:1", "sha256:b"))
        self.assertIsNone(self.store.current("m:1", None))
        self.assertIsNone(self.store.current("other:1", "sha256:a"))

    def test_other_models_are_preserved(self) -> None:
        """Keep existing records when saving another model."""
        self.save("a:1")
        self.save("b:1", TEXT_ONLY)
        self.assertEqual(set(self.store.all()), {"a:1", "b:1"})

    def test_old_protocol_is_stale(self) -> None:
        """Ignore results from an older validation protocol."""
        self.save()
        data = json.loads(self.path.read_text())
        data["providers"]["ollama"]["m:1"]["protocol"] = 1
        self.path.write_text(json.dumps(data))
        self.assertIsNone(self.store.current("m:1", "sha256:a"))

    def test_corrupted_and_malformed_files(self) -> None:
        """Treat unreadable or invalid data as untested."""
        for text in ("{broken", "[]", '{"schema_version": 99, "models": {}}',
                     '{"schema_version": 1, "models": {"m:1": {"model": "m:1"}}}',
                     '{"schema_version": 1, "models": {"m:1": {"model": "m:1", "digest": "sha256:a", '
                     '"status": "trusted", "reason": "", "validated_at": "", "protocol": 2}}}'):
            with self.subTest(text=text[:30]):
                self.path.write_text(text)
                self.assertIsNone(self.store.current("m:1", "sha256:a"))

    def test_only_necessary_fields_are_stored(self) -> None:
        """Store identity, status, reason, time, protocol and Ollama version only."""
        self.save()
        entry = json.loads(self.path.read_text())["providers"]["ollama"]["m:1"]
        self.assertEqual(set(entry), {"model", "digest", "status", "reason", "validated_at",
                                      "protocol", "ollama_version"})


def inventory(*models: ModelInfo) -> ModelInventory:
    """Wrap models in a ready inventory."""
    status = OllamaStatus(STATE_READY, "ready", "http://localhost:11434", "default", True, True,
                          "/usr/bin/ollama", "0.40.18", True, "0.40.18", None)
    return ModelInventory(status, models, complete=True)


def installed(name: str, digest: str, **overrides: object) -> ModelInfo:
    """Return a fully described installed model with a digest."""
    return described_model(name, digest=digest, **overrides)


class ReadinessTests(unittest.TestCase):
    """Verify readiness rows, testing and tools-aware ranking."""

    def setUp(self) -> None:
        """Create a temporary store and a validator that records calls."""
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = ValidationStore(Path(self._tmp.name) / "tool-validation.json")
        self.tested: list[tuple[str, object]] = []
        self.results: dict[str, str] = {}

    def validator(self, client, model: str, unload_after=False) -> ValidationResult:
        """Record the test and return the configured status."""
        self.tested.append((model, unload_after))
        return ValidationResult(model, self.results.get(model, VERIFIED), "scripted")

    def run_tool_tests(self, rows, names, refresh=False, active="a:7b"):
        """Run tests with the recording validator."""
        return run_tests(None, rows, names, refresh, self.store, "0.40.18", active,  # type: ignore[arg-type]
                         lambda text: None, self.validator)

    def test_untestable_models_are_skipped(self) -> None:
        """Never test cloud, embedding or hardware-unsuitable models."""
        rows = readiness_rows(inventory(
            installed("cloud:1", "sha256:c", remote=True),
            installed("embed:1", "sha256:e", capabilities=("embedding",)),
            installed("huge:70b", "sha256:h", size_bytes=40 * 1024**3),
        ), apple(), self.store)
        self.run_tool_tests(rows, [row.model.name for row in rows])
        self.assertEqual(self.tested, [])
        reasons = {row.model.name: row.skip_reason for row in rows}
        self.assertIn("Ollama Cloud", reasons["cloud:1"])
        self.assertIn("unsupported", reasons["huge:70b"])

    def test_saved_results_are_reused_unless_refreshed(self) -> None:
        """Avoid reloading models that were already tested."""
        rows = readiness_rows(inventory(installed("a:7b", "sha256:a")), apple(), self.store)
        rows = self.run_tool_tests(rows, ["a:7b"])
        rows = self.run_tool_tests(readiness_rows(inventory(installed("a:7b", "sha256:a")), apple(), self.store),
                         ["a:7b"])
        self.assertEqual(len(self.tested), 1)
        self.run_tool_tests(rows, ["a:7b"], refresh=True)
        self.assertEqual(len(self.tested), 2)

    def test_changed_model_is_stale_and_retested(self) -> None:
        """Retest when the model's digest changes."""
        self.run_tool_tests(readiness_rows(inventory(installed("a:7b", "sha256:a")), apple(), self.store), ["a:7b"])
        rows = readiness_rows(inventory(installed("a:7b", "sha256:NEW")), apple(), self.store)
        self.assertTrue(rows[0].stale)
        self.assertIsNone(rows[0].tool_status)
        self.run_tool_tests(rows, ["a:7b"])
        self.assertEqual(len(self.tested), 2)

    def test_non_active_models_are_unloaded_after_testing(self) -> None:
        """Ask Ollama to unload models other than the active one."""
        rows = readiness_rows(inventory(installed("a:7b", "sha256:a"), installed("b:7b", "sha256:b")),
                              apple(), self.store)
        self.run_tool_tests(rows, ["a:7b", "b:7b"], active="a:7b")
        self.assertEqual(dict(self.tested), {"a:7b": False, "b:7b": True})

    def test_verified_model_ranks_first_but_hardware_still_matters(self) -> None:
        """Prefer verified models, never recommending ones the hardware cannot run."""
        self.results = {"coder:7b": TEXT_ONLY, "general:7b": VERIFIED, "huge:70b": VERIFIED}
        models = (installed("coder:7b", "sha256:1"), installed("general:7b", "sha256:2"),
                  installed("huge:70b", "sha256:3", size_bytes=40 * 1024**3))
        rows = readiness_rows(inventory(*models), apple(), self.store)
        rows = self.run_tool_tests(rows, ["coder:7b", "general:7b", "huge:70b"])
        result = recommend_for_tools(rows, apple())
        self.assertEqual(result.best.model.name, "general:7b")
        self.assertEqual([row.model.name for row in result.ranked], ["general:7b", "coder:7b"])

    def test_no_verified_model_suggests_untested_candidates(self) -> None:
        """Suggest downloads that fit, without claiming they support tools."""
        self.results = {"qwen2.5-coder:7b": TEXT_ONLY}
        rows = self.run_tool_tests(readiness_rows(inventory(installed("qwen2.5-coder:7b", "sha256:q")), apple(),
                                        self.store), ["qwen2.5-coder:7b"])
        result = recommend_for_tools(rows, apple())
        self.assertIsNone(result.best)
        names = [entry.name for _, entry in result.candidates]
        self.assertIn("llama3.1:8b", names)
        self.assertNotIn("qwen2.5-coder:7b", names)  # already installed
        self.assertNotIn("qwen2.5-coder:32b", names)  # does not fit this hardware
        for assessment, _ in result.candidates:
            self.assertIsNone(assessment.tool_support)
        from coder_ai.tools.readiness import format_tools_recommendation
        text = format_tools_recommendation(result, rows, "qwen2.5-coder:7b")
        self.assertIn("qwen2.5-coder:3b: about 1.9 GB, compatible_with_limitations; same model family "
                      "as qwen2.5-coder:7b, which tested text_only here", text)
        self.assertNotIn("llama3.1:8b: about 4.9 GB, compatible_with_limitations; same model family", text)


class CommandTests(unittest.TestCase):
    """Verify the test-tools and recommend --tools commands."""

    def setUp(self) -> None:
        """Patch Ollama, hardware, settings and the store location."""
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.models = [installed("qwen2.5-coder:7b", "sha256:q"), installed("llama3.1:8b", "sha256:l")]
        self.results = {"qwen2.5-coder:7b": TEXT_ONLY, "llama3.1:8b": VERIFIED}
        self.tested: list[str] = []
        self.code = 0
        from coder_ai.config.settings import Settings
        patches = [
            mock.patch("coder_ai.models.inventory.collect_inventory",
                       side_effect=lambda: (inventory(*self.models), self.code)),
            mock.patch("coder_ai.hardware.detect_hardware", return_value=apple()),
            mock.patch("coder_ai.config.settings.resolve_settings",
                       return_value=(Settings(model="qwen2.5-coder:7b"), {})),
            mock.patch("coder_ai.tools.validation_store.store_path",
                       return_value=Path(self._tmp.name) / "tool-validation.json"),
            mock.patch("coder_ai.tools.readiness.validate_tool_calling", side_effect=self.validator),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def validator(self, client, model: str, unload_after=False) -> ValidationResult:
        """Record a test and return the scripted status."""
        self.tested.append(model)
        return ValidationResult(model, self.results[model], "scripted reason")

    def run_cli(self, *args: str) -> tuple[int, str]:
        """Run a CLI command and capture stdout."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(list(args))
        return code, out.getvalue()

    def test_default_tests_the_active_model(self) -> None:
        """Test only the active model by default."""
        code, out = self.run_cli("models", "test-tools")
        self.assertEqual((code, self.tested), (0, ["qwen2.5-coder:7b"]))
        self.assertIn("text_only - scripted reason", out)
        self.assertIn("TOOL TEST", out)

    def test_named_model_and_missing_model(self) -> None:
        """Test a named installed model; refuse models that are not installed."""
        self.assertEqual(self.run_cli("models", "test-tools", "llama3.1:8b")[0], 0)
        code, out = self.run_cli("models", "test-tools", "not-installed:1b")
        self.assertEqual(code, 1)
        self.assertIn("is not installed", out)
        self.assertEqual(self.tested, ["llama3.1:8b"])

    def test_all_and_saved_results(self) -> None:
        """Test all installed models once, then reuse saved results."""
        self.run_cli("models", "test-tools", "--all")
        self.assertEqual(sorted(self.tested), ["llama3.1:8b", "qwen2.5-coder:7b"])
        _, out = self.run_cli("models", "test-tools", "--all")
        self.assertEqual(len(self.tested), 2)
        self.assertIn("saved result", out)
        self.run_cli("models", "test-tools", "--all", "--refresh")
        self.assertEqual(len(self.tested), 4)

    def test_json_output(self) -> None:
        """Print valid JSON with validation details per model."""
        code, out = self.run_cli("models", "test-tools", "--all", "--json")
        data = json.loads(out)
        statuses = {row["model"]: row["tool_validation"]["status"] for row in data["models"]}
        self.assertEqual(statuses, {"llama3.1:8b": VERIFIED, "qwen2.5-coder:7b": TEXT_ONLY})
        self.assertEqual(data["protocol"], PROTOCOL_VERSION)

    def test_recommend_tools(self) -> None:
        """Recommend the verified model and explain how to switch safely."""
        self.run_cli("models", "test-tools", "--all")
        code, out = self.run_cli("models", "recommend", "--tools")
        self.assertEqual(code, 0)
        self.assertIn("Recommended for project tools: llama3.1:8b", out)
        self.assertIn("Run `coder setup` to switch", out)
        data = json.loads(self.run_cli("models", "recommend", "--tools", "--json")[1])
        self.assertEqual(data["recommended_for_tools"], "llama3.1:8b")

    def test_recommend_tools_without_verified_model(self) -> None:
        """Exit 3 and suggest untested candidates when nothing is verified."""
        self.models = [installed("qwen2.5-coder:7b", "sha256:q")]
        self.run_cli("models", "test-tools")
        code, out = self.run_cli("models", "recommend", "--tools")
        self.assertEqual(code, 3)
        self.assertIn("No installed model has passed", out)
        self.assertIn("tool calling is unknown until downloaded", out)

    def test_recommend_tools_does_not_run_tests(self) -> None:
        """Only report saved results; never load models while recommending."""
        self.run_cli("models", "recommend", "--tools")
        self.assertEqual(self.tested, [])

    def test_ollama_unavailable(self) -> None:
        """Explain the problem and exit 1."""
        self.code = 1
        self.assertEqual(self.run_cli("models", "test-tools")[0], 1)
        self.assertEqual(self.tested, [])


if __name__ == "__main__":
    unittest.main()
