"""Tests for model identity, descriptors, capability profiles and the model registry (3.4).

Everything here uses in-memory fakes and recorded Ollama responses: no network, no running
Ollama, no credentials and no credential store.
"""

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import audit_isolation  # noqa: F401  Keeps tests off the real audit journal.

from coder_ai.model_registry import ModelRefused, ModelRegistry
from coder_ai.providers import registry
from coder_ai.providers.base import (
    ModelEntry,
    ProviderCapabilities,
    ProviderInfo,
    ProviderUnavailable,
)
from coder_ai.providers.models import (
    CHAT,
    NATIVE_TOOL_CALLING,
    STREAMING,
    STRUCTURED_OUTPUT,
    THINKING,
    VISION,
    Availability,
    CapabilityStatus,
    Evidence,
    ModelDescriptor,
    ModelRef,
    Support,
    resolve_profile,
)
from coder_ai.providers.ollama import OllamaProvider, descriptor_from_ollama, normalize_model_id
from coder_ai.tools.capability import CapabilityGate
from coder_ai.tools.validation import TEXT_ONLY, VERIFIED, ValidationResult
from coder_ai.tools.validation_store import ValidationStore
from test_providers import NoNetworkTestCase, TextOnlyProvider

# Recorded /api/tags entries: a local model, an Ollama Cloud model (marked by Ollama's
# remote_* fields) and a local model whose name merely ends in "cloud".
LOCAL_TAG = {"name": "qwen2.5-coder:7b", "model": "qwen2.5-coder:7b", "size": 4683087561,
             "digest": "sha256:dae161e27b0e", "modified_at": "2026-11-20T10:00:00Z",
             "details": {"format": "gguf", "family": "qwen2", "families": ["qwen2"],
                         "parameter_size": "7.6B", "quantization_level": "Q4_K_M"}}
CLOUD_TAG = {"name": "gpt-oss:120b-cloud", "model": "gpt-oss:120b-cloud", "size": 384,
             "digest": "sha256:cloud01", "remote_model": "gpt-oss:120b",
             "remote_host": "https://ollama.com:443",
             "details": {"format": "", "family": "gptoss", "parameter_size": "116.8B"}}
LOCAL_NAMED_CLOUD = {"name": "notes:cloud", "model": "notes:cloud", "size": 1000,
                     "digest": "sha256:local02", "details": {"family": "llama"}}
SHOW = {"capabilities": ["completion", "tools", "insert"],
        "details": {"family": "qwen2", "parameter_size": "7.6B"},
        "model_info": {"general.architecture": "qwen2", "qwen2.context_length": 32768}}
OLLAMA_API = ProviderCapabilities(chat=True, structured_output=True, native_tool_calling=True,
                                  streaming=True, model_listing=True, model_identity=True,
                                  context_window_info=True)


class TagsClient:
    """An Ollama client stand-in with recorded /api/tags and /api/show replies."""

    def __init__(self, entries=(LOCAL_TAG, CLOUD_TAG, LOCAL_NAMED_CLOUD), show=SHOW,
                 model: str = "qwen2.5-coder:7b", fail: Exception | None = None) -> None:
        """Store the replies; fail is raised by every request."""
        self.entries = list(entries)
        self.show_reply = show
        self.model = model
        self.base_url = "http://localhost:11434"
        self.fail = fail
        self.calls: list[str] = []

    def tags(self) -> dict:
        """Return the recorded model list."""
        self.calls.append("tags")
        if self.fail:
            raise self.fail
        return {"models": list(self.entries)}

    def show(self, name: str) -> dict:
        """Return the recorded model details."""
        self.calls.append(f"show {name}")
        if self.fail:
            raise self.fail
        return self.show_reply


def verified(detail: str = "passed") -> CapabilityStatus:
    """Return a verified-test result for tool calling."""
    return CapabilityStatus(Support.SUPPORTED, Evidence.VERIFIED_TEST, detail)


class ModelRefTests(unittest.TestCase):
    """Identity is the pair of provider id and model id."""

    def test_identity_and_provider_separation(self) -> None:
        """The same model id under two providers is two different models."""
        first, second = ModelRef("ollama", "llama3:8b"), ModelRef("other", "llama3:8b")
        self.assertNotEqual(first, second)
        self.assertEqual(first, ModelRef("ollama", "llama3:8b"))
        self.assertEqual(len({first, second, ModelRef("ollama", "llama3:8b")}), 2)
        self.assertEqual(first.label("Ollama"), "llama3:8b (Ollama)")

    def test_ids_are_validated_not_parsed(self) -> None:
        """Provider ids follow the provider rule; model ids may contain ':' and '/'."""
        ref = ModelRef("ollama", "hf.co/user/model:Q4_K_M")
        self.assertEqual((ref.provider_id, ref.model_id), ("ollama", "hf.co/user/model:Q4_K_M"))
        for provider, model in (("Ollama", "m"), ("ollama:x", "m"), ("", "m"), ("ollama", ""),
                                ("ollama", "  ")):
            with self.subTest(provider=provider, model=model), self.assertRaises(ValueError):
                ModelRef(provider, model)


class OllamaDescriptorTests(NoNetworkTestCase):
    """The Ollama adapter describes models from recorded /api/tags and /api/show data."""

    def test_normalization_is_the_adapters(self) -> None:
        """Untagged names mean ':latest'; registry hosts with ports are not tags."""
        self.assertEqual(normalize_model_id("llama3"), "llama3:latest")
        self.assertEqual(normalize_model_id(" llama3:8b "), "llama3:8b")
        self.assertEqual(normalize_model_id("localhost:5000/m"), "localhost:5000/m:latest")
        self.assertEqual(TextOnlyProvider().normalize_model_id(" x "), "x")

    def test_descriptors_from_tags(self) -> None:
        """Identity, build, locality and reported capabilities come from Ollama's fields."""
        provider = OllamaProvider(TagsClient())
        local, cloud, named = provider.describe_models()
        self.assertEqual(local.ref, ModelRef("ollama", "qwen2.5-coder:7b"))
        self.assertEqual((local.display_name, local.build_id, local.remote),
                         ("qwen2.5-coder:7b", "sha256:dae161e27b0e", False))
        self.assertEqual(local.availability, Availability.AVAILABLE)
        self.assertIsNone(local.reported)  # /api/tags carried no capability list.
        self.assertIsNone(local.max_output_tokens)
        self.assertTrue(cloud.remote)
        self.assertFalse(named.remote)  # A name ending in "cloud" proves nothing.

    def test_describe_one_model_with_details(self) -> None:
        """/api/show adds the context length and the reported capabilities."""
        client = TagsClient()
        descriptor = OllamaProvider(client).describe_model("qwen2.5-coder:7b")
        self.assertEqual(descriptor.context_length, 32768)
        self.assertEqual(descriptor.reported, frozenset({CHAT, NATIVE_TOOL_CALLING}))
        self.assertIsNone(OllamaProvider(client).describe_model("missing:1b"))
        self.assertIn("show qwen2.5-coder:7b", client.calls)

    def test_details_are_optional(self) -> None:
        """A failing /api/show still gives the /api/tags description."""
        client = TagsClient()
        client.show = mock.Mock(side_effect=ProviderUnavailable("down"))
        descriptor = OllamaProvider(client).describe_model("qwen2.5-coder:7b")
        self.assertIsNone(descriptor.context_length)
        self.assertEqual(descriptor.build_id, "sha256:dae161e27b0e")

    def test_remote_marked_in_show_only(self) -> None:
        """Ollama's remote fields in /api/show also mark a model as remote."""
        entry = dict(LOCAL_TAG)
        self.assertTrue(descriptor_from_ollama(entry, {"remote_host": "https://ollama.com:443"})
                        .remote)
        self.assertFalse(descriptor_from_ollama(entry, {"remote_host": "  "}).remote)

    def test_listing_failure_is_a_provider_error(self) -> None:
        """An unreachable server is a normalized error, never an empty list."""
        import httpx

        request = httpx.Request("GET", "http://localhost:11434/api/tags")
        client = TagsClient(fail=httpx.ConnectError("refused", request=request))
        with self.assertRaises(ProviderUnavailable):
            OllamaProvider(client).describe_models()

    def test_model_entry_compatibility(self) -> None:
        """list_models still returns ModelEntry; descriptors share its name attribute."""
        provider = OllamaProvider(TagsClient())
        self.assertEqual(provider.list_models()[0], ModelEntry("qwen2.5-coder:7b",
                                                               "sha256:dae161e27b0e"))
        self.assertEqual([item.name for item in provider.describe_models()],
                         [item.name for item in provider.list_models()])

    def test_default_descriptors_claim_nothing(self) -> None:
        """A provider with only list_models gets descriptors with unknown locality."""
        class Listing(TextOnlyProvider):
            """A provider that lists one model."""

            def list_models(self):
                """Return one entry."""
                return [ModelEntry("plain-model", "b1")]

        descriptor = Listing().describe_model("plain-model")
        self.assertEqual(descriptor.ref, ModelRef("plain", "plain-model"))
        self.assertIsNone(descriptor.remote)
        self.assertIsNone(descriptor.reported)
        self.assertIsNone(Listing().describe_model("other"))
        # Given its own listed entry, the default has nothing to add and does not list again.
        counted = Listing()
        counted.list_models = mock.Mock(side_effect=AssertionError("listed again"))
        self.assertIs(counted.describe_model("plain-model", descriptor), descriptor)

    def test_listed_entry_avoids_a_second_list(self) -> None:
        """With the session's listed entry, only /api/show is asked; details are the same."""
        fresh_client = TagsClient()
        fresh = OllamaProvider(fresh_client).describe_model("qwen2.5-coder:7b")
        client = TagsClient()
        provider = OllamaProvider(client)
        listed = next(item for item in provider.describe_models()
                      if item.ref.model_id == "qwen2.5-coder:7b")
        client.calls.clear()
        self.assertEqual(provider.describe_model("qwen2.5-coder:7b", listed), fresh)
        self.assertEqual(client.calls, ["show qwen2.5-coder:7b"])
        self.assertEqual(fresh_client.calls, ["tags", "show qwen2.5-coder:7b"])

    def test_listed_entry_is_used_only_when_it_fits(self) -> None:
        """Another model's, another provider's or an unavailable entry falls back to listing."""
        other = descriptor_from_ollama(LOCAL_NAMED_CLOUD)
        foreign = ModelDescriptor(ModelRef("plain", "qwen2.5-coder:7b"), "qwen2.5-coder:7b")
        missing = descriptor_from_ollama(LOCAL_TAG).with_availability(Availability.NOT_INSTALLED)
        for listed in (other, foreign, missing):
            with self.subTest(listed=listed.ref):
                client = TagsClient()
                described = OllamaProvider(client).describe_model("qwen2.5-coder:7b", listed)
                self.assertEqual(client.calls, ["tags", "show qwen2.5-coder:7b"])
                self.assertEqual(described.ref, ModelRef("ollama", "qwen2.5-coder:7b"))
                self.assertEqual(described.build_id, "sha256:dae161e27b0e")

    def test_show_never_makes_a_listed_remote_model_local(self) -> None:
        """Details can mark a model remote, never unmark it."""
        listed = descriptor_from_ollama(CLOUD_TAG)
        client = TagsClient(show={"capabilities": ["completion"]})
        self.assertTrue(OllamaProvider(client).describe_model("gpt-oss:120b-cloud", listed).remote)

    def test_one_rule_for_the_model_maximum(self) -> None:
        """A descriptor's context length always equals max_context() for the same reply."""
        replies = (SHOW, {"model_info": {"general.architecture": "llama",
                                         "other.context_length": 8192}},
                   {"model_info": {"general.architecture": "qwen2"}}, {"model_info": "bad"}, {})
        for reply in replies:
            with self.subTest(reply=reply):
                provider = OllamaProvider(TagsClient(show=reply))
                self.assertEqual(provider.describe_model("qwen2.5-coder:7b").context_length,
                                 provider.max_context("qwen2.5-coder:7b"))


class CapabilityResolutionTests(unittest.TestCase):
    """The fixed precedence: provider API, exact-build test, metadata, unknown."""

    ref = ModelRef("ollama", "m:1")

    def descriptor(self, reported=None) -> ModelDescriptor:
        """Return a descriptor with the given reported capabilities."""
        return ModelDescriptor(self.ref, "m:1", remote=False, build_id="sha256:a",
                               context_length=8192,
                               reported=None if reported is None else frozenset(reported))

    def test_unknown_is_never_supported(self) -> None:
        """Without evidence, tool calling and metadata capabilities are unknown."""
        profile = resolve_profile(self.ref, OLLAMA_API)
        for name in (NATIVE_TOOL_CALLING, VISION, THINKING):
            self.assertEqual(profile.get(name).support, Support.UNKNOWN)
            self.assertFalse(profile.get(name).usable)
        self.assertEqual(profile.get("parallel_tool_calls").support, Support.UNKNOWN)
        self.assertIsNone(profile.max_output_tokens)
        self.assertEqual(profile.max_output_source, Evidence.NONE)

    def test_provider_api_decides_provider_level_capabilities(self) -> None:
        """Chat, streaming and structured output follow the provider's API."""
        profile = resolve_profile(self.ref, OLLAMA_API, self.descriptor({CHAT}))
        for name in (CHAT, STREAMING, STRUCTURED_OUTPUT):
            self.assertTrue(profile.get(name).usable)
            self.assertEqual(profile.get(name).source, Evidence.PROVIDER_API)
        plain = resolve_profile(self.ref, ProviderCapabilities(chat=True))
        for name in (STREAMING, STRUCTURED_OUTPUT, NATIVE_TOOL_CALLING):
            self.assertEqual(plain.get(name).support, Support.UNSUPPORTED)
        self.assertIn("one piece", plain.get(STREAMING).detail)

    def test_metadata_never_enables_tool_calling(self) -> None:
        """Reported tool support without a test stays unknown and unusable."""
        status = resolve_profile(self.ref, OLLAMA_API,
                                 self.descriptor({CHAT, NATIVE_TOOL_CALLING})).get(
            NATIVE_TOOL_CALLING)
        self.assertEqual((status.support, status.source), (Support.UNKNOWN, Evidence.METADATA))
        self.assertFalse(status.usable)

    def test_exact_build_test_wins_over_metadata(self) -> None:
        """A verified test enables tool calling; a failed one disables it, whatever is reported."""
        profile = resolve_profile(self.ref, OLLAMA_API, self.descriptor({CHAT}), verified())
        self.assertTrue(profile.get(NATIVE_TOOL_CALLING).usable)
        text_only = CapabilityStatus(Support.UNSUPPORTED, Evidence.VERIFIED_TEST, "text only")
        profile = resolve_profile(self.ref, OLLAMA_API,
                                  self.descriptor({CHAT, NATIVE_TOOL_CALLING}), text_only)
        self.assertEqual(profile.get(NATIVE_TOOL_CALLING).support, Support.UNSUPPORTED)

    def test_provider_api_caps_everything(self) -> None:
        """If the API has no tool calling, neither metadata nor a test can enable it."""
        api = ProviderCapabilities(chat=True, streaming=True)
        status = resolve_profile(self.ref, api, self.descriptor({NATIVE_TOOL_CALLING}),
                                 verified()).get(NATIVE_TOOL_CALLING)
        self.assertEqual((status.support, status.source),
                         (Support.UNSUPPORTED, Evidence.PROVIDER_API))
        self.assertIn("metadata claims it", status.detail)

    def test_only_test_results_count_as_tool_evidence(self) -> None:
        """Passing metadata as a test result is a programming error."""
        fake = CapabilityStatus(Support.SUPPORTED, Evidence.METADATA)
        with self.assertRaises(ValueError):
            resolve_profile(self.ref, OLLAMA_API, None, fake)

    def test_negative_metadata_and_informational_values(self) -> None:
        """Metadata may restrict; vision and thinking are reported for information only."""
        profile = resolve_profile(self.ref, OLLAMA_API, self.descriptor({VISION}))
        self.assertEqual(profile.get(CHAT).support, Support.UNSUPPORTED)  # e.g. embeddings
        self.assertEqual(profile.get(NATIVE_TOOL_CALLING).support, Support.UNSUPPORTED)
        self.assertEqual(profile.get(VISION).support, Support.SUPPORTED)
        self.assertFalse(profile.get(VISION).usable)
        self.assertEqual(profile.get(THINKING).support, Support.UNSUPPORTED)
        self.assertEqual((profile.context_length, profile.context_source),
                         (8192, Evidence.METADATA))
        json.dumps(profile.to_dict())


class ProviderQualifiedStoreTests(unittest.TestCase):
    """Saved test results are keyed by provider, model and exact build (store version 2)."""

    def setUp(self) -> None:
        """Create a temporary store."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "tool-validation.json"
        self.store = ValidationStore(self.path)

    def test_same_model_id_under_two_providers(self) -> None:
        """A result for one provider never applies to another provider's model of that name."""
        self.store.save(ValidationResult("m:1", VERIFIED, "ok"), "sha256:a", None, "ollama")
        self.store.save(ValidationResult("m:1", TEXT_ONLY, "text"), "sha256:a", None, "other")
        self.assertEqual(self.store.current("m:1", "sha256:a", "ollama").status, VERIFIED)
        self.assertEqual(self.store.current("m:1", "sha256:a", "other").status, TEXT_ONLY)
        self.assertIsNone(self.store.current("m:1", "sha256:a", "third"))
        data = json.loads(self.path.read_text())
        self.assertEqual(data["schema_version"], 2)
        self.assertEqual(set(data["providers"]), {"ollama", "other"})

    def test_version_1_records_are_read_as_ollama(self) -> None:
        """An existing version 1 file keeps working and is upgraded on the next save."""
        legacy = {"schema_version": 1, "models": {"old:1": {
            "model": "old:1", "digest": "sha256:o", "status": VERIFIED, "reason": "ok",
            "validated_at": "2026-11-01T00:00:00+00:00", "protocol": 2,
            "ollama_version": "0.40.18"}}}
        self.path.write_text(json.dumps(legacy))
        self.assertEqual(self.store.current("old:1", "sha256:o").status, VERIFIED)
        self.assertEqual(self.store.current("old:1", "sha256:o", "ollama").provider, "ollama")
        self.assertIsNone(self.store.current("old:1", "sha256:o", "other"))
        self.store.save(ValidationResult("new:1", TEXT_ONLY, "t"), "sha256:n", None)
        data = json.loads(self.path.read_text())
        self.assertEqual(data["schema_version"], 2)
        self.assertEqual(set(data["providers"]["ollama"]), {"old:1", "new:1"})

    def test_malformed_version_2_data_is_ignored(self) -> None:
        """Bad provider groups or entries are dropped, never trusted."""
        self.path.write_text(json.dumps({"schema_version": 2, "providers": {
            "ollama": {"m:1": {"model": "m:1", "digest": "sha256:a", "status": "trusted",
                               "reason": "", "validated_at": "", "protocol": 2}},
            "other": "junk", "7": {"m:1": []}}}))
        self.assertEqual(self.store.all(), {})
        self.assertEqual(self.store.all("other"), {})

    def test_gate_is_provider_and_build_exact(self) -> None:
        """The gate saves under the provider's own id and never reuses another build's result."""
        from test_tools import ScriptedClient, reply, tool_call

        good = reply(calls=[tool_call("report_ready", status="ok")])
        gate = CapabilityGate(self.store)
        capability = gate.verify(OllamaProvider(ScriptedClient([good] * 3, "m:1")), "m:1",
                                 "sha256:a")
        self.assertTrue(capability.enabled)
        self.assertTrue(gate.known("m:1", "sha256:a", "ollama").enabled)
        self.assertIsNone(gate.known("m:1", "sha256:b", "ollama"))
        self.assertIsNone(gate.known("m:1", "sha256:a", "other"))


class RenamedOllama(OllamaProvider):
    """The Ollama adapter under another provider id, for same-name model tests."""

    @property
    def info(self) -> ProviderInfo:
        """Return a different provider identity at another endpoint."""
        return ProviderInfo("second", "Second", "http://other:11434", True)


class RegistryTests(NoNetworkTestCase):
    """Discovery, availability, caching, eligibility and the remote-model guard."""

    def setUp(self) -> None:
        """Create a registry over recorded Ollama data and a temporary test store."""
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = ValidationStore(Path(folder.name) / "tool-validation.json")
        self.client = TagsClient()
        self.registry = ModelRegistry(OllamaProvider(self.client), CapabilityGate(self.store))

    def test_available_missing_and_unknown(self) -> None:
        """Listed models are available; absent ones are not installed; errors are unknown."""
        self.assertEqual(self.registry.lookup("qwen2.5-coder:7b").availability,
                         Availability.AVAILABLE)
        missing = self.registry.lookup("llama3")
        self.assertEqual((missing.availability, missing.ref.model_id),
                         (Availability.NOT_INSTALLED, "llama3:latest"))
        self.assertIn("does not have llama3:latest", missing.detail)
        down = ModelRegistry(OllamaProvider(TagsClient(fail=ProviderUnavailable("refused"))))
        configured = down.lookup("qwen2.5-coder:7b")
        self.assertEqual((configured.availability, configured.name),
                         (Availability.UNKNOWN, "qwen2.5-coder:7b"))
        self.assertIn("refused", configured.detail)
        unlisted = ModelRegistry(TextOnlyProvider()).lookup("plain-model")
        self.assertEqual(unlisted.availability, Availability.UNKNOWN)
        self.assertIn("cannot list", unlisted.detail)

    def test_session_cache_and_refresh(self) -> None:
        """The list is asked once per session; refresh asks again; failures are not cached."""
        self.registry.lookup("qwen2.5-coder:7b")
        self.registry.lookup("llama3")
        self.registry.models()
        self.assertEqual(self.client.calls.count("tags"), 1)
        self.client.entries = [LOCAL_TAG]
        self.assertEqual(len(self.registry.models()), 3)  # still the cached list
        self.registry.refresh()
        self.assertEqual(len(self.registry.models()), 1)
        self.assertEqual(self.client.calls.count("tags"), 2)
        flaky = TagsClient(fail=ProviderUnavailable("down"))
        registry = ModelRegistry(OllamaProvider(flaky))
        registry.lookup("x")
        flaky.fail = None
        self.assertEqual(registry.lookup("qwen2.5-coder:7b").availability, Availability.AVAILABLE)

    def test_nothing_is_written_to_disk(self) -> None:
        """Discovery leaves no file behind."""
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch("coder_ai.config.settings.config_dir", return_value=Path(folder)):
            self.registry.models()
            self.registry.profile("qwen2.5-coder:7b")
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_for_provider_keeps_cache_only_for_the_same_endpoint(self) -> None:
        """A model switch keeps the session cache; another provider or endpoint does not."""
        self.registry.models()
        same = self.registry.for_provider(OllamaProvider(self.client))
        same.models()
        self.assertEqual(self.client.calls.count("tags"), 1)
        other = self.registry.for_provider(RenamedOllama(self.client))
        other.models()
        self.assertEqual(self.client.calls.count("tags"), 2)

    def test_details_and_profile(self) -> None:
        """Details add metadata once per session; the profile uses the exact-build test."""
        profile = self.registry.profile("qwen2.5-coder:7b")
        self.assertEqual(profile.get(NATIVE_TOOL_CALLING).source, Evidence.METADATA)
        self.assertFalse(profile.get(NATIVE_TOOL_CALLING).usable)
        self.assertEqual(profile.context_length, 32768)
        self.store.save(ValidationResult("qwen2.5-coder:7b", VERIFIED, "ok"),
                        "sha256:dae161e27b0e", None, "ollama")
        profile = self.registry.profile("qwen2.5-coder:7b")
        self.assertTrue(profile.get(NATIVE_TOOL_CALLING).usable)
        self.assertEqual(self.client.calls.count("show qwen2.5-coder:7b"), 1)
        # A result for another build does not apply.
        self.store.save(ValidationResult("notes:cloud", VERIFIED, "ok"), "sha256:OTHER", None)
        self.assertNotEqual(self.registry.profile("notes:cloud").get(NATIVE_TOOL_CALLING).support,
                            Support.SUPPORTED)

    def test_identical_model_ids_under_two_providers(self) -> None:
        """The same name from two providers is two models with separate test results."""
        second = ModelRegistry(RenamedOllama(TagsClient()), CapabilityGate(self.store))
        first_ref = self.registry.lookup("qwen2.5-coder:7b").ref
        second_ref = second.lookup("qwen2.5-coder:7b").ref
        self.assertNotEqual(first_ref, second_ref)
        self.store.save(ValidationResult("qwen2.5-coder:7b", VERIFIED, "ok"),
                        "sha256:dae161e27b0e", None, "ollama")
        self.assertTrue(self.registry.profile("qwen2.5-coder:7b").get(NATIVE_TOOL_CALLING).usable)
        self.assertFalse(second.profile("qwen2.5-coder:7b").get(NATIVE_TOOL_CALLING).usable)

    def test_eligibility(self) -> None:
        """Only a listed local model may be selected."""
        self.assertEqual(self.registry.eligible("qwen2.5-coder:7b").name, "qwen2.5-coder:7b")
        self.assertEqual(self.registry.eligible("notes:cloud").name, "notes:cloud")
        for model, text in (("gpt-oss:120b-cloud", "runs remotely"),
                            ("llama3", "not installed")):
            with self.subTest(model=model), self.assertRaisesRegex(ModelRefused, text):
                self.registry.eligible(model)
        down = ModelRegistry(OllamaProvider(TagsClient(fail=ProviderUnavailable("refused"))))
        with self.assertRaisesRegex(ModelRefused, "availability is unknown"):
            down.eligible("qwen2.5-coder:7b")

    def test_remote_guard_before_sending(self) -> None:
        """Remote models are refused; locality must be known when the provider lists models."""
        self.registry.check_local("qwen2.5-coder:7b")
        self.registry.check_local("llama3")  # not installed: the request fails on its own
        with self.assertRaisesRegex(ModelRefused, "ADR-015"):
            self.registry.check_local("gpt-oss:120b-cloud")
        down = ModelRegistry(OllamaProvider(TagsClient(fail=ProviderUnavailable("refused"))))
        with self.assertRaisesRegex(ProviderUnavailable, "Could not confirm"):
            down.check_local("qwen2.5-coder:7b")
        ModelRegistry(TextOnlyProvider()).check_local("plain-model")

    def test_model_that_becomes_remote_mid_session_is_refused(self) -> None:
        """A cached "not installed" answer is asked again; a model now remote is refused."""
        client = TagsClient(entries=(LOCAL_TAG,))
        registry = ModelRegistry(OllamaProvider(client))
        registry.check_local("gpt-oss:120b-cloud")  # Not installed: allowed, as before.
        self.assertEqual(client.calls.count("tags"), 1)  # A fresh list is not asked twice.
        client.entries.append(CLOUD_TAG)  # Pulled meanwhile, with Ollama's remote_host field.
        with self.assertRaisesRegex(ModelRefused, "runs remotely"):
            registry.check_local("gpt-oss:120b-cloud")
        self.assertEqual(client.calls.count("tags"), 2)  # Asked again at the decision point.
        self.assertEqual(client.calls, ["tags", "tags"])  # No /api/show for a remote model.

    def test_still_missing_model_keeps_the_existing_behaviour(self) -> None:
        """A model that is still not installed is allowed through again, after one new list."""
        client = TagsClient(entries=(LOCAL_TAG,))
        registry = ModelRegistry(OllamaProvider(client))
        registry.check_local("llama3:8b")
        registry.check_local("llama3:8b")
        self.assertEqual(client.calls, ["tags", "tags"])

    def test_available_model_uses_the_cache(self) -> None:
        """A cached available, local model is not listed again for every request."""
        client = TagsClient(entries=(LOCAL_TAG,))
        registry = ModelRegistry(OllamaProvider(client))
        for _ in range(3):
            registry.check_local("qwen2.5-coder:7b")
        self.assertEqual(client.calls, ["tags"])

    def test_failed_refresh_never_permits_a_request(self) -> None:
        """If the new list fails, nothing is sent, and the failure is not cached."""
        client = TagsClient(entries=(LOCAL_TAG,))
        registry = ModelRegistry(OllamaProvider(client))
        registry.check_local("gpt-oss:120b-cloud")
        client.fail = ProviderUnavailable("connection refused")
        for _ in range(2):  # Each attempt asks again and is refused; nothing is remembered.
            with self.assertRaisesRegex(ProviderUnavailable, "Could not confirm.*Nothing was sent"):
                registry.check_local("gpt-oss:120b-cloud")
        self.assertIsNone(registry._models)
        client.fail = None
        client.entries.append(CLOUD_TAG)
        with self.assertRaisesRegex(ModelRefused, "runs remotely"):
            registry.check_local("gpt-oss:120b-cloud")
        self.assertEqual(client.calls.count("tags"), 4)

    def test_locality_refusal_reads_as_sentences(self) -> None:
        """The reason ends with exactly one full stop before "Nothing was sent."."""
        for reason, expected in (("[Errno 61] Connection refused", "Connection refused. Nothing"),
                                 ("server is down.", "server is down. Nothing"),
                                 ("is it running?  ", "is it running? Nothing")):
            with self.subTest(reason=reason):
                down = ModelRegistry(OllamaProvider(TagsClient(fail=ProviderUnavailable(reason))))
                with self.assertRaises(ProviderUnavailable) as caught:
                    down.check_local("qwen2.5-coder:7b")
                message = str(caught.exception)
                self.assertIn(expected, message)
                self.assertTrue(message.endswith("Nothing was sent."))
                self.assertNotIn("..", message)

    def test_inactive_providers_are_never_touched(self) -> None:
        """Listing and checks use only the active provider: no other factory, no credentials."""
        from coder_ai.providers import credentials as credentials_module
        from test_credentials import key_provider

        other = key_provider("paid")
        factory = mock.Mock(side_effect=AssertionError("inactive provider created"))
        spec = registry.ProviderSpec(other.id, other.name, other.local, True, other.description,
                                     factory)
        with mock.patch.dict(registry._PROVIDERS, {"paid": spec}), \
                mock.patch.object(credentials_module, "CredentialStore",
                                  side_effect=AssertionError("credential store used")), \
                mock.patch.object(credentials_module, "system_backend",
                                  side_effect=AssertionError("keychain used")):
            self.registry.models()
            self.registry.profile("qwen2.5-coder:7b")
            self.registry.eligible("qwen2.5-coder:7b")
            self.registry.check_local("qwen2.5-coder:7b")
        factory.assert_not_called()
        self.assertTrue(all(call == "tags" or call.startswith("show ") for call in self.client.calls))


class ContextCacheKeyTests(NoNetworkTestCase):
    """The context window cache is keyed by provider and model."""

    def test_same_model_name_from_two_providers(self) -> None:
        """Each provider is asked for its own model's maximum context."""
        from coder_ai.context.manager import ContextManager
        from test_context import FakeOllama

        with tempfile.TemporaryDirectory() as folder:
            from coder_ai.context.store import ContextStore

            manager = ContextManager(None, ContextStore(Path(folder)),
                                     unavailable_reason="test")
            first = OllamaProvider(FakeOllama("m:1", model_max=4096))
            second = RenamedOllama(FakeOllama("m:1", model_max=16384))
            self.assertEqual(manager.window(first, "m:1").model_max_tokens, 4096)
            self.assertEqual(manager.window(second, "m:1").model_max_tokens, 16384)
            self.assertEqual(manager.window(first, "m:1").model_max_tokens, 4096)


class ModelCliTests(NoNetworkTestCase):
    """`coder models list | show | use` over recorded Ollama data and a temporary config."""

    def setUp(self) -> None:
        """Use a temporary config folder, a clean environment and a fake Ollama."""
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.config = self.folder / "config.toml"
        self.client = TagsClient()
        self.store = ValidationStore(self.folder / "tool-validation.json")
        for patcher in (
                mock.patch("coder_ai.config.settings.config_path", return_value=self.config),
                mock.patch("coder_ai.tools.validation_store.config_dir", return_value=self.folder),
                mock.patch("coder_ai.core.ollama_client.OllamaClient",
                           side_effect=self.make_client),
                mock.patch.dict(os.environ)):
            patcher.start()
            self.addCleanup(patcher.stop)
        for name in ("CODER_AI_PROVIDER", "CODER_AI_MODEL", "CODER_AI_OLLAMA_HOST", "OLLAMA_HOST"):
            os.environ.pop(name, None)

    def make_client(self, model: str = "", base_url: str = "") -> TagsClient:
        """Return the shared fake client, configured with the active model."""
        self.client.model = model
        return self.client

    def run_cli(self, *args: str, tty_answer: str | None = None) -> tuple[int, str, str]:
        """Run the CLI; tty_answer simulates a terminal answering the confirmation."""
        from coder_ai.cli import main

        output, errors = io.StringIO(), io.StringIO()
        stdin = io.StringIO(tty_answer or "")
        stdin.isatty = lambda: tty_answer is not None  # type: ignore[method-assign]
        with mock.patch.object(sys, "stdin", stdin), redirect_stdout(output), \
                redirect_stderr(errors), \
                mock.patch("builtins.input", side_effect=lambda prompt="": tty_answer or ""):
            code = main(list(args))
        return code, output.getvalue(), errors.getvalue()

    def test_list_marks_active_remote_and_tool_state(self) -> None:
        """The table shows availability, locality, the tool test and the active model."""
        self.store.save(ValidationResult("qwen2.5-coder:7b", VERIFIED, "ok"),
                        "sha256:dae161e27b0e", None, "ollama")
        code, out, _ = self.run_cli("models", "list")
        self.assertEqual(code, 0)
        self.assertIn("Provider: Ollama (ollama)", out)
        self.assertIn("3 model(s) available through http://localhost:11434", out)
        lines = {line.split()[1] if line.startswith("*") else line.split()[0]: line
                 for line in out.splitlines() if "available" in line and "model(s)" not in line}
        self.assertTrue(lines["qwen2.5-coder:7b"].startswith("*"))
        self.assertIn("local", lines["qwen2.5-coder:7b"])
        self.assertIn("verified", lines["qwen2.5-coder:7b"])
        self.assertIn("remote (refused)", lines["gpt-oss:120b-cloud"])
        self.assertIn("not tested", lines["notes:cloud"])
        self.assertIn("* active model: qwen2.5-coder:7b (from default)", out)

    def test_list_shows_a_configured_model_that_is_missing(self) -> None:
        """A configured model that Ollama lacks is listed as not installed."""
        os.environ["CODER_AI_MODEL"] = "llama3:8b"
        code, out, _ = self.run_cli("models", "list")
        self.assertEqual(code, 0)
        self.assertRegex(out, r"\* +llama3:8b +not installed")
        self.assertIn("(from CODER_AI_MODEL), not installed", out)

    def test_list_when_the_provider_is_down(self) -> None:
        """An unreachable provider is reported with exit code 1, not as an empty list."""
        self.client.fail = ProviderUnavailable("connection refused")
        code, out, _ = self.run_cli("models", "list")
        self.assertEqual(code, 1)
        self.assertIn("Could not list Ollama's models: connection refused", out)
        self.assertIn("availability unknown", out)

    def test_show_text_and_json(self) -> None:
        """show gives identity, build, windows, evidence for each capability and JSON."""
        self.client.ps = lambda: {"models": []}
        code, out, _ = self.run_cli("models", "show", "qwen2.5-coder")  # untagged: wrong tag
        self.assertEqual(code, 1)
        self.assertIn("not installed", out)
        code, out, _ = self.run_cli("models", "show", "qwen2.5-coder:7b")
        self.assertEqual(code, 0)
        for text in ("Provider      Ollama (ollama)", "Active        yes", "Availability  available",
                     "Location      local", "Build         sha256:dae161e27b0e",
                     "Max context   32,768 tokens (provider_metadata)", "Usable window",
                     "Max output    unknown", "native_tool_calling", "provider_metadata",
                     "reported metadata never enables it"):
            self.assertIn(text, out)
        code, out, _ = self.run_cli("models", "show", "qwen2.5-coder:7b", "--json")
        data = json.loads(out)
        self.assertEqual(data["model"]["provider"], "ollama")
        self.assertEqual(data["profile"]["capabilities"]["native_tool_calling"]["support"],
                         "unknown")
        self.assertTrue(data["active"])

    def test_show_asks_each_endpoint_once(self) -> None:
        """show lists the models once and reads one /api/show; its window is unchanged."""
        self.client.ps = lambda: self.client.calls.append("ps") or {"models": []}
        code, out, _ = self.run_cli("models", "show", "qwen2.5-coder:7b", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(sorted(self.client.calls), ["ps", "show qwen2.5-coder:7b", "tags"])
        window = json.loads(out)["context_window"]
        from coder_ai.context.limits import (
            ContextSettings,
            model_max_context,
            resolve_window,
            runtime_context,
        )

        provider = OllamaProvider(TagsClient())
        provider.client.ps = lambda: {"models": []}
        expected = resolve_window(runtime_context(provider, "qwen2.5-coder:7b"),
                                  model_max_context(provider, "qwen2.5-coder:7b"),
                                  ContextSettings(), "Ollama")
        self.assertEqual(window, expected.to_dict())

    def test_show_without_details_still_asks_for_the_maximum(self) -> None:
        """If /api/show fails for the details, the window falls back to max_context()."""
        self.client.ps = lambda: {"models": []}
        self.client.show = mock.Mock(side_effect=ProviderUnavailable("down"))
        code, out, _ = self.run_cli("models", "show", "qwen2.5-coder:7b")
        self.assertEqual(code, 0)
        self.assertEqual(self.client.show.call_count, 2)
        self.assertIn("Max context   unknown", out)
        self.assertIn("Usable window 4,096 tokens (assumed)", out)

    def test_blank_model_names_are_rejected_cleanly(self) -> None:
        """show and use refuse empty names with exit 2: no traceback, request or change."""
        self.config.write_text('[ollama]\nmodel = "qwen2.5-coder:7b"\n')
        before = self.config.read_bytes()
        with mock.patch("coder_ai.providers.create_provider",
                        side_effect=AssertionError("provider created")) as factory:
            for args in (("models", "show", ""), ("models", "show", "   "),
                         ("models", "use", "", "--yes"), ("models", "use", "   ", "--yes")):
                with self.subTest(args=args):
                    code, out, errors = self.run_cli(*args)
                    self.assertEqual(code, 2)
                    self.assertIn("A model name is required", errors)
                    self.assertNotIn("Traceback", out + errors)
                    self.assertEqual(out, "")
        factory.assert_not_called()
        self.assertEqual(self.client.calls, [])
        self.assertEqual(self.config.read_bytes(), before)

    def test_show_remote_model_sends_nothing_to_it(self) -> None:
        """A remote model is described from the list only and its refusal is explained."""
        code, out, _ = self.run_cli("models", "show", "gpt-oss:120b-cloud")
        self.assertEqual(code, 0)
        self.assertIn("remote (refused)", out)
        self.assertIn("ADR-015", out)
        self.assertNotIn("show gpt-oss:120b-cloud", self.client.calls)
        self.assertNotIn("Usable window", out)

    def test_use_requires_confirmation(self) -> None:
        """Without --yes and without a terminal nothing changes; declining changes nothing."""
        code, out, errors = self.run_cli("models", "use", "notes:cloud")
        self.assertEqual(code, 1)
        self.assertIn("Refusing without confirmation", errors)
        self.assertIn("Project tools stay off", out)
        self.assertFalse(self.config.exists())
        code, out, _ = self.run_cli("models", "use", "notes:cloud", tty_answer="n")
        self.assertEqual(code, 1)
        self.assertIn("Not changed.", out)
        self.assertFalse(self.config.exists())

    def test_use_saves_atomically_and_keeps_other_settings(self) -> None:
        """--yes or a confirmed prompt writes only the model line of [ollama]."""
        self.config.write_text('# mine\nprovider = "ollama"\n\n[ollama]\nhost = "http://localhost:11434"\n'
                               'model = "qwen2.5-coder:7b"\n\n[context]\nmax_tokens = 8192\n')
        code, out, _ = self.run_cli("models", "use", "notes:cloud", tty_answer="y")
        self.assertEqual(code, 0)
        self.assertIn("Saved notes:cloud as the active model", out)
        text = self.config.read_text()
        self.assertIn('model = "notes:cloud"', text)
        for kept in ("# mine", 'provider = "ollama"', 'host = "http://localhost:11434"',
                     "max_tokens = 8192"):
            self.assertIn(kept, text)
        from coder_ai.config.settings import load_settings

        self.assertEqual(load_settings(self.config).model, "notes:cloud")
        code, out, _ = self.run_cli("models", "use", "notes:cloud")
        self.assertEqual(code, 0)
        self.assertIn("already the active model", out)
        with mock.patch("coder_ai.config.editor.atomic_write_text",
                        side_effect=OSError("disk full")):
            code, _, errors = self.run_cli("models", "use", "qwen2.5-coder:7b", "--yes")
        self.assertEqual(code, 1)
        self.assertIn("disk full", errors)
        self.assertIn('model = "notes:cloud"', self.config.read_text())

    def test_use_refuses_remote_missing_and_unknown(self) -> None:
        """Only an installed local model can be selected; the config is never touched."""
        for name, text in (("gpt-oss:120b-cloud", "runs remotely"),
                           ("llama3", "not installed")):
            with self.subTest(name=name):
                code, _, errors = self.run_cli("models", "use", name, "--yes")
                self.assertEqual(code, 1)
                self.assertIn(text, errors)
        self.client.fail = ProviderUnavailable("refused")
        code, _, errors = self.run_cli("models", "use", "notes:cloud", "--yes")
        self.assertEqual(code, 1)
        self.assertIn("availability is unknown", errors)
        self.assertFalse(self.config.exists())

    def test_environment_override_is_reported(self) -> None:
        """CODER_AI_MODEL still wins after saving, and the user is told so."""
        os.environ["CODER_AI_MODEL"] = "qwen2.5-coder:7b"
        code, out, _ = self.run_cli("models", "use", "notes:cloud", "--yes")
        self.assertEqual(code, 0)
        self.assertIn("Warning: CODER_AI_MODEL=qwen2.5-coder:7b is set", out)
        self.assertEqual(os.environ["CODER_AI_MODEL"], "qwen2.5-coder:7b")

    def test_startup_refuses_a_remote_configured_model(self) -> None:
        """The TUI does not start with a remote model, from the config or CODER_AI_MODEL."""
        for source in ("environment", "config"):
            with self.subTest(source=source), \
                    mock.patch("coder_ai.ui.app.CoderApp.run") as run, \
                    mock.patch("coder_ai.tools.runtime.ToolRuntime.for_folder"), \
                    mock.patch("coder_ai.context.manager.ContextManager.for_folder"):
                if source == "environment":
                    os.environ["CODER_AI_MODEL"] = "gpt-oss:120b-cloud"
                else:
                    os.environ.pop("CODER_AI_MODEL", None)
                    self.config.write_text('[ollama]\nmodel = "gpt-oss:120b-cloud"\n')
                code, _, errors = self.run_cli()
                self.assertEqual(code, 2)
                self.assertIn("Model refused", errors)
                run.assert_not_called()
        os.environ["CODER_AI_MODEL"] = "notes:cloud"  # local despite its name
        with mock.patch("coder_ai.ui.app.CoderApp.run") as run, \
                mock.patch("coder_ai.tools.runtime.ToolRuntime.for_folder"), \
                mock.patch("coder_ai.context.manager.ContextManager.for_folder"):
            self.assertEqual(self.run_cli()[0], 0)
            run.assert_called_once()

    def test_startup_with_ollama_down_still_starts(self) -> None:
        """Locality is checked again before each request, so an unreachable server is not fatal."""
        self.client.fail = ProviderUnavailable("refused")
        with mock.patch("coder_ai.ui.app.CoderApp.run") as run, \
                mock.patch("coder_ai.tools.runtime.ToolRuntime.for_folder"), \
                mock.patch("coder_ai.context.manager.ContextManager.for_folder"):
            self.assertEqual(self.run_cli()[0], 0)
            run.assert_called_once()

    def test_plan_refuses_a_remote_model_before_sending(self) -> None:
        """`coder plan create` stops before any chat request with a remote model."""
        from test_agent import PlanningOllama

        os.environ["CODER_AI_MODEL"] = "gpt-oss:120b-cloud"
        planner = PlanningOllama([])
        planner.model = "gpt-oss:120b-cloud"
        planner.tags = self.client.tags
        with tempfile.TemporaryDirectory() as project, \
                mock.patch("coder_ai.core.ollama_client.OllamaClient", return_value=planner), \
                mock.patch("coder_ai.context.store.context_root", return_value=self.folder), \
                mock.patch("coder_ai.context.project._Detector.git"):
            cwd = os.getcwd()
            os.chdir(project)
            try:
                code, _, errors = self.run_cli("plan", "create", "add a feature")
            finally:
                os.chdir(cwd)
        self.assertEqual(code, 2)
        self.assertIn("runs remotely", errors)
        self.assertEqual(planner.requests, [])


if __name__ == "__main__":
    unittest.main()
