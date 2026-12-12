"""Tests for hardware-based model compatibility and recommendation."""

import json
import unittest

import audit_isolation  # noqa: F401  Keeps tests off the real audit journal.

from coder_ai.compatibility import assess_model, evaluate
from coder_ai.compatibility.memory import GIB, estimate_memory, parse_parameter_size
from coder_ai.compatibility.report import format_compatibility, format_recommendation
from coder_ai.compatibility.schema import (
    COMPATIBLE,
    COMPATIBLE_WITH_LIMITATIONS,
    CONFIDENCE_HIGH,
    CONFIDENCE_LOW,
    CONFIDENCE_MEDIUM,
    EXEC_CPU,
    EXEC_DEDICATED_GPU,
    EXEC_PARTIAL_GPU,
    EXEC_UNIFIED_GPU,
    EXEC_UNKNOWN,
    NOT_RECOMMENDED,
    UNSUPPORTED,
)
from coder_ai.hardware.models import (
    GPU_DETECTED,
    GPU_DISCRETE,
    GPU_INTEGRATED,
    GPU_NONE_FOUND,
    GPU_UNAVAILABLE,
    CPUInfo,
    GPUInfo,
    HardwareProfile,
    MemoryInfo,
    OSInfo,
    RuntimeInfo,
    StorageInfo,
)
from coder_ai.models.schema import STATE_READY, ModelInfo, ModelInventory, OllamaStatus


def profile(total_gib: float | None = 16, available_gib: float | None = 8,
            gpus: tuple[GPUInfo, ...] = (), gpu_detection: str = GPU_NONE_FOUND,
            cores: int = 10) -> HardwareProfile:
    """Build a hardware profile with the given memory and GPUs."""
    total = None if total_gib is None else int(total_gib * GIB)
    available = None if available_gib is None else int(available_gib * GIB)
    return HardwareProfile(
        os=OSInfo("TestOS", "1", "1", "arm64", "arm64", False),
        cpu=CPUInfo("Vendor", "Test CPU", "arm64", cores, cores),
        memory=MemoryInfo(total, available, None, "test"),
        gpus=gpus,
        gpu_detection=gpu_detection,
        storage=StorageInfo("~/.ollama/models", True, "~/.ollama/models", 500 * GIB, 200 * GIB),
        runtime=RuntimeInfo("3.12", "CPython", "~/python", "~/coder_ai", True),
    )


def apple(total_gib: float = 16, available_gib: float | None = 8) -> HardwareProfile:
    """Return an Apple Silicon profile with unified memory."""
    gpu = GPUInfo("Apple", "Apple M2 Pro", GPU_INTEGRATED, None, True, int(total_gib * GIB),
                  16, "Metal 4", "test")
    return profile(total_gib, available_gib, (gpu,), GPU_DETECTED)


def nvidia(vram_gib: float = 12, total_gib: float = 32) -> HardwareProfile:
    """Return a PC with a discrete NVIDIA GPU."""
    gpu = GPUInfo("NVIDIA", "RTX", GPU_DISCRETE, int(vram_gib * GIB), False, None, None,
                  "CUDA", "test")
    return profile(total_gib, total_gib / 2, (gpu,), GPU_DETECTED)


def integrated_intel(total_gib: float = 16) -> HardwareProfile:
    """Return a PC with only an integrated GPU and no dedicated VRAM."""
    gpu = GPUInfo("Intel", "Iris Xe", GPU_INTEGRATED, None, False, None, None, None, "test")
    return profile(total_gib, 8, (gpu,), GPU_DETECTED)


def model(name: str = "qwen2.5-coder:7b", **overrides: object) -> ModelInfo:
    """Return a fully described model resembling qwen2.5-coder:7b."""
    base, _, tag = name.partition(":")
    values: dict[str, object] = dict(
        name=name, model=base, tag=tag or "latest", size_bytes=4683087561, family="qwen2",
        architecture="qwen2", parameter_size="7.6B", parameter_count=7615616512,
        quantization_level="Q4_K_M", context_length=32768, embedding_length=3584,
        block_count=28, head_count=28, head_count_kv=4,
        capabilities=("completion", "tools", "insert"), remote=False, inspected=True,
    )
    values.update(overrides)
    return ModelInfo(**values)  # type: ignore[arg-type]


def bare(name: str, **overrides: object) -> ModelInfo:
    """Return a model with no metadata except what is given."""
    base, _, tag = name.partition(":")
    return ModelInfo(name=name, model=base, tag=tag or "latest", **overrides)  # type: ignore[arg-type]


def inventory(*models: ModelInfo) -> ModelInventory:
    """Wrap models in a ready inventory."""
    status = OllamaStatus(STATE_READY, "ready", "http://localhost:11434", "default", True,
                          True, "/usr/bin/ollama", "0.40.18", True, "0.40.18", None)
    return ModelInventory(status, models, complete=True)


class MemoryEstimateTests(unittest.TestCase):
    """Verify the planning estimate and hardware budgets."""

    def test_kv_cache_is_computed_from_architecture(self) -> None:
        """Compute the f16 KV cache for 8192 tokens, not the 32k trained maximum."""
        memory = estimate_memory(model(), apple())
        self.assertEqual(memory.context_tokens, 8192)
        self.assertEqual(memory.kv_cache_bytes, 2 * 28 * 8192 * 4 * 128 * 2)
        self.assertEqual(memory.weights_source, "model size reported by Ollama")
        self.assertEqual(memory.required_bytes,
                         4683087561 + memory.kv_cache_bytes + memory.overhead_bytes)

    def test_unified_memory_is_not_treated_as_vram(self) -> None:
        """Budget Apple Silicon from a share of unified memory, with no VRAM."""
        assessment = assess_model(model(), apple())
        self.assertEqual(assessment.memory.execution, EXEC_UNIFIED_GPU)
        self.assertEqual(assessment.memory.budget_bytes, int(16 * GIB * 0.65))
        self.assertIn("unified memory", assessment.memory.budget_source)
        self.assertIsNone(assessment.hardware_facts["gpus"][0]["vram_bytes"])

    def test_not_all_ram_is_assumed_available(self) -> None:
        """Keep a reserve for the OS and apps on CPU-only systems."""
        memory = estimate_memory(model(), profile(16))
        self.assertEqual(memory.budget_bytes, 12 * GIB)
        memory = estimate_memory(model(), profile(64))
        self.assertEqual(memory.budget_bytes, 48 * GIB)

    def test_parameter_size_parsing(self) -> None:
        """Parse common parameter size strings and reject odd ones."""
        self.assertEqual(parse_parameter_size("7.6B"), 7_600_000_000)
        self.assertEqual(parse_parameter_size("500M"), 500_000_000)
        self.assertIsNone(parse_parameter_size("8x7B"))
        self.assertIsNone(parse_parameter_size(None))


class HardwareTests(unittest.TestCase):
    """Verify assessments across hardware types."""

    def test_apple_silicon_unified_memory(self) -> None:
        """Rate a well-described coding model compatible on a 16 GB Mac."""
        assessment = assess_model(model(), apple())
        self.assertEqual(assessment.classification, COMPATIBLE)
        self.assertEqual(assessment.confidence, CONFIDENCE_HIGH)
        self.assertTrue(assessment.assessable)
        self.assertIs(assessment.tool_support, True)
        self.assertTrue(assessment.coding_specialized)

    def test_dedicated_gpu_with_known_vram(self) -> None:
        """Use VRAM when the model fits on the GPU."""
        assessment = assess_model(model(), nvidia(12))
        self.assertEqual(assessment.memory.execution, EXEC_DEDICATED_GPU)
        self.assertEqual(assessment.classification, COMPATIBLE)

    def test_model_larger_than_vram_spills_to_ram(self) -> None:
        """Flag partial offload when a model exceeds VRAM but fits with system RAM."""
        big = model("big:14b", size_bytes=int(9.5 * GIB), block_count=48, head_count_kv=8,
                    embedding_length=5120, head_count=40)
        assessment = assess_model(big, nvidia(8))
        self.assertEqual(assessment.memory.execution, EXEC_PARTIAL_GPU)
        self.assertEqual(assessment.classification, COMPATIBLE_WITH_LIMITATIONS)
        self.assertTrue(any("part of the model" in text for text in assessment.limitations))

    def test_integrated_gpu_without_vram_runs_on_cpu(self) -> None:
        """Never assume dedicated VRAM on an integrated GPU."""
        assessment = assess_model(model(), integrated_intel())
        self.assertEqual(assessment.memory.execution, EXEC_CPU)
        self.assertEqual(assessment.classification, COMPATIBLE_WITH_LIMITATIONS)
        self.assertTrue(any("CPU" in text for text in assessment.limitations))

    def test_cpu_only_hardware(self) -> None:
        """Treat a machine without GPUs as CPU-only."""
        assessment = assess_model(model(), profile(32, 16, (), GPU_NONE_FOUND, cores=4))
        self.assertEqual(assessment.memory.execution, EXEC_CPU)
        self.assertTrue(any("4 CPU threads" in text for text in assessment.limitations))

    def test_low_memory_systems(self) -> None:
        """Reject a 7B model on 8 GB CPU-only and 4 GB systems."""
        self.assertEqual(assess_model(model(), profile(8, 6)).classification, NOT_RECOMMENDED)
        self.assertEqual(assess_model(model(), profile(4, 3)).classification, UNSUPPORTED)

    def test_unknown_available_memory(self) -> None:
        """List available memory as unknown without inventing a value."""
        assessment = assess_model(model(), apple(available_gib=None))
        self.assertIn("currently available memory", assessment.unknowns)
        self.assertEqual(assessment.confidence, CONFIDENCE_MEDIUM)

    def test_low_available_memory_is_advice_not_a_downgrade(self) -> None:
        """Mention low free memory without changing the class."""
        assessment = assess_model(model(), apple(available_gib=2))
        self.assertEqual(assessment.classification, COMPATIBLE)
        self.assertTrue(any("estimated free" in text for text in assessment.limitations))

    def test_unknown_gpu_information(self) -> None:
        """Assess as CPU-only and disclose the unknown GPU."""
        assessment = assess_model(model(), profile(16, 8, (), GPU_UNAVAILABLE))
        self.assertEqual(assessment.memory.execution, EXEC_UNKNOWN)
        self.assertEqual(assessment.classification, COMPATIBLE_WITH_LIMITATIONS)
        self.assertTrue(any("GPU information" in text for text in assessment.unknowns))

    def test_unknown_total_memory(self) -> None:
        """Refuse to rate a model when total memory is unknown."""
        assessment = assess_model(model(), profile(None, None))
        self.assertEqual(assessment.classification, NOT_RECOMMENDED)
        self.assertFalse(assessment.assessable)
        self.assertEqual(assessment.confidence, CONFIDENCE_LOW)


class ModelMetadataTests(unittest.TestCase):
    """Verify assessments across model sizes, quantizations and metadata gaps."""

    def test_sizes_on_a_16_gb_mac(self) -> None:
        """Rate 7B compatible, 14B not recommended and 32B unsupported."""
        fourteen = model("qwen2.5-coder:14b", size_bytes=8_988_124_069, block_count=48,
                         head_count=40, head_count_kv=8, embedding_length=5120,
                         parameter_size="14.8B", parameter_count=14_770_033_664)
        thirty_two = model("qwen2.5-coder:32b", size_bytes=19_851_349_856, block_count=64,
                           head_count=40, head_count_kv=8, embedding_length=5120,
                           parameter_size="32.8B", parameter_count=32_763_876_352)
        self.assertEqual(assess_model(model(), apple()).classification, COMPATIBLE)
        self.assertEqual(assess_model(fourteen, apple()).classification, NOT_RECOMMENDED)
        self.assertEqual(assess_model(thirty_two, apple()).classification, UNSUPPORTED)

    def test_aggressive_quantization_is_a_limitation(self) -> None:
        """Warn about Q2/Q3 quantizations."""
        assessment = assess_model(model(quantization_level="Q2_K"), apple())
        self.assertEqual(assessment.classification, COMPATIBLE_WITH_LIMITATIONS)
        self.assertTrue(any("Q2_K" in text for text in assessment.limitations))

    def test_model_without_tools(self) -> None:
        """Disclose missing tool calling for autonomous workflows."""
        assessment = assess_model(model("llama3:8b", capabilities=("completion",)), apple())
        self.assertIs(assessment.tool_support, False)
        self.assertEqual(assessment.classification, COMPATIBLE_WITH_LIMITATIONS)
        self.assertTrue(any("No tool calling" in text for text in assessment.limitations))

    def test_unknown_capabilities_are_never_fully_compatible(self) -> None:
        """Cap models with unknown capabilities at compatible_with_limitations."""
        assessment = assess_model(model(capabilities=None), apple())
        self.assertIsNone(assessment.tool_support)
        self.assertEqual(assessment.classification, COMPATIBLE_WITH_LIMITATIONS)
        self.assertTrue(any("tool-calling" in text for text in assessment.unknowns))

    def test_missing_parameter_size_and_size(self) -> None:
        """Mark a model with no size information as not assessable."""
        assessment = assess_model(bare("mystery:1", capabilities=("completion", "tools")), apple())
        self.assertEqual(assessment.classification, NOT_RECOMMENDED)
        self.assertFalse(assessment.assessable)
        self.assertIn("Cannot estimate its memory need", assessment.summary)

    def test_missing_quantization_without_size(self) -> None:
        """Do not guess bytes per weight when quantization is unknown."""
        assessment = assess_model(model(size_bytes=None, quantization_level=None), apple())
        self.assertFalse(assessment.assessable)
        self.assertIn("quantization level", assessment.unknowns)

    def test_size_estimated_from_parameters(self) -> None:
        """Estimate from parameters and quantization, with lower confidence."""
        assessment = assess_model(model(size_bytes=None), apple())
        self.assertEqual(assessment.memory.weights_source,
                         "estimated from parameter count and quantization")
        self.assertEqual(assessment.classification, COMPATIBLE_WITH_LIMITATIONS)
        self.assertEqual(assessment.confidence, CONFIDENCE_MEDIUM)

    def test_missing_context_metadata(self) -> None:
        """List the context as unknown and use a rough KV allowance."""
        assessment = assess_model(model(context_length=None, block_count=None), apple())
        self.assertEqual(assessment.classification, COMPATIBLE_WITH_LIMITATIONS)
        self.assertIn("maximum context length", assessment.unknowns)
        self.assertTrue(assessment.memory.kv_cache_source.startswith("rough"))

    def test_short_context_and_small_model(self) -> None:
        """Flag short maximum context and very small models."""
        assessment = assess_model(model("tiny:1b", context_length=4096, parameter_count=None,
                                        parameter_size="1.5B", size_bytes=10**9), apple())
        self.assertTrue(any("4096 tokens" in text for text in assessment.limitations))
        self.assertTrue(any("Small model" in text for text in assessment.limitations))

    def test_insufficient_metadata(self) -> None:
        """Report every unknown for a model with only a name."""
        assessment = assess_model(bare("unknown-model"), apple())
        self.assertEqual(assessment.classification, NOT_RECOMMENDED)
        self.assertGreaterEqual(len(assessment.unknowns), 3)
        self.assertEqual(assessment.confidence, CONFIDENCE_LOW)

    def test_embedding_and_cloud_models_are_unsupported(self) -> None:
        """Reject models that cannot generate text locally."""
        embedding = assess_model(model("nomic-embed-text:latest", capabilities=("embedding",)), apple())
        cloud = assess_model(model("gpt-oss:120b-cloud", remote=True), apple())
        self.assertEqual(embedding.classification, UNSUPPORTED)
        self.assertEqual(cloud.classification, UNSUPPORTED)
        self.assertIn("Ollama Cloud", cloud.summary)

    def test_all_four_classifications(self) -> None:
        """Produce every classification from realistic inputs."""
        results = {
            assess_model(model(), apple()).classification,
            assess_model(model(capabilities=("completion",)), apple()).classification,
            assess_model(bare("x"), apple()).classification,
            assess_model(model(remote=True), apple()).classification,
        }
        self.assertEqual(results, {COMPATIBLE, COMPATIBLE_WITH_LIMITATIONS, NOT_RECOMMENDED,
                                   UNSUPPORTED})


class RecommendationTests(unittest.TestCase):
    """Verify ranking, determinism and edge cases."""

    def test_multiple_models(self) -> None:
        """Prefer the tool-capable coding model and list the rest."""
        models = (
            model("llama3.1:8b", capabilities=("completion",), family="llama"),
            model(),
            model("qwen2.5-coder:1.5b", size_bytes=986_000_000, parameter_size="1.5B",
                  parameter_count=1_540_000_000),
            model("qwen2.5-coder:32b", size_bytes=19_851_349_856, block_count=64),
        )
        report = evaluate(inventory(*models), apple())
        recommendation = report.recommendation
        self.assertEqual(recommendation.recommended.model, "qwen2.5-coder:7b")
        self.assertEqual([item.model for item in recommendation.alternatives],
                         ["qwen2.5-coder:1.5b", "llama3.1:8b"])
        self.assertEqual([item.model for item in recommendation.rejected], ["qwen2.5-coder:32b"])
        self.assertTrue(any("Ranked first of 3" in line for line in recommendation.rationale))

    def test_ranking_is_deterministic(self) -> None:
        """Give the same result and JSON regardless of input order."""
        models = [model("b-coder:7b"), model("a-coder:7b"), model("c-coder:7b")]
        first = evaluate(inventory(*models), apple())
        second = evaluate(inventory(*reversed(models)), apple())
        self.assertEqual(first.recommendation.recommended.model, "a-coder:7b")
        self.assertEqual(json.dumps(first.to_dict()), json.dumps(second.to_dict()))

    def test_not_simply_the_largest(self) -> None:
        """Prefer headroom over size when both models are compatible."""
        roomy = model("coder-small:7b")
        tight = model("coder-big:12b", size_bytes=int(6.6 * GIB), parameter_count=12_000_000_000)
        report = evaluate(inventory(roomy, tight), apple())
        self.assertEqual(report.recommendation.recommended.model, "coder-small:7b")

    def test_larger_model_wins_only_on_a_full_tie(self) -> None:
        """Use parameter count as a late tie-breaker."""
        small = model("coder-a:7b", parameter_count=7_000_000_000)
        large = model("coder-b:8b", parameter_count=8_000_000_000)
        report = evaluate(inventory(small, large), apple(64))
        self.assertEqual(report.recommendation.recommended.model, "coder-b:8b")

    def test_no_installed_models(self) -> None:
        """Explain that nothing is installed."""
        report = evaluate(inventory(), apple())
        self.assertIsNone(report.recommendation.recommended)
        self.assertIn("No models are installed", report.recommendation.message)
        self.assertIn("nothing to assess", format_compatibility(report))

    def test_no_suitable_model(self) -> None:
        """Explain when every installed model is rejected."""
        report = evaluate(inventory(bare("x:1"), model(remote=True, name="y:cloud")), apple())
        self.assertIsNone(report.recommendation.recommended)
        self.assertIn("No installed model is suitable", report.recommendation.message)
        self.assertEqual(len(report.recommendation.rejected), 2)
        self.assertIn("Assessed models:", format_recommendation(report))

    def test_json_output_is_valid_and_complete(self) -> None:
        """Serialize assessments and the recommendation with all required fields."""
        data = json.loads(json.dumps(evaluate(inventory(model()), apple()).to_dict()))
        self.assertEqual(data["schema_version"], 1)
        item = data["assessments"][0]
        for key in ("model", "classification", "summary", "reasons", "limitations", "unknowns",
                    "hardware_facts", "model_facts", "memory", "tool_support", "confidence"):
            self.assertIn(key, item)
        self.assertEqual(data["recommendation"]["recommended"], "qwen2.5-coder:7b")
        self.assertIn("not runtime guarantees", data["disclaimer"])

    def test_report_text(self) -> None:
        """Show the table columns and the recommendation sections."""
        report = evaluate(inventory(model(), model("llama3:8b", capabilities=("completion",))),
                          apple())
        table = format_compatibility(report)
        for text in ("MODEL", "CLASSIFICATION", "TOOLS", "MEMORY", "MAIN REASON", "yes", "no"):
            self.assertIn(text, table)
        text = format_recommendation(report)
        for part in ("Recommended model  qwen2.5-coder:7b", "Why:", "Alternatives:",
                     "llama3:8b", "configured model was not changed"):
            self.assertIn(part, text)


if __name__ == "__main__":
    unittest.main()
