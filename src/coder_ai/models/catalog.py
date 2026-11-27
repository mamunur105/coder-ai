"""A small catalog of known models that setup may offer to download.

Values are approximate figures for Ollama's default (Q4_K_M) tags, recorded
with the source "catalog". They are replaced by Ollama's own metadata once a
model is installed. Capabilities, including structured tool calling, stay
unknown until a model is installed and actually tested.
"""

from dataclasses import dataclass

from coder_ai.models.schema import ModelInfo

SOURCE_CATALOG = "catalog"


@dataclass(frozen=True)
class CatalogEntry:
    """Approximate facts about one downloadable model tag."""

    name: str
    download_bytes: int
    parameter_size: str
    parameter_count: int
    block_count: int
    head_count: int
    head_count_kv: int
    embedding_length: int
    context_length: int = 32768
    family: str = "qwen2"
    quantization_level: str = "Q4_K_M"
    note: str = ""


CATALOG: tuple[CatalogEntry, ...] = (
    CatalogEntry("qwen2.5-coder:1.5b", 986_000_000, "1.5B", 1_540_000_000, 28, 12, 2, 1536),
    CatalogEntry("qwen2.5-coder:3b", 1_900_000_000, "3.1B", 3_090_000_000, 36, 16, 2, 2048),
    CatalogEntry("qwen2.5-coder:7b", 4_683_087_561, "7.6B", 7_615_616_512, 28, 28, 4, 3584),
    CatalogEntry("qwen2.5-coder:14b", 9_000_000_000, "14.8B", 14_770_000_000, 48, 40, 8, 5120),
    CatalogEntry("qwen2.5-coder:32b", 19_900_000_000, "32.8B", 32_760_000_000, 64, 40, 8, 5120),
    # General-purpose models listed as tool-calling candidates. Whether they make
    # structured tool calls is unknown until they are downloaded and tested.
    CatalogEntry("qwen2.5:7b", 4_700_000_000, "7.6B", 7_615_616_512, 28, 28, 4, 3584,
                 note="general-purpose model; tool calling untested until downloaded"),
    CatalogEntry("llama3.1:8b", 4_900_000_000, "8.0B", 8_030_000_000, 32, 32, 8, 4096,
                 context_length=131072, family="llama",
                 note="general-purpose model; tool calling untested until downloaded"),
)


def catalog_entry(name: str) -> CatalogEntry | None:
    """Return the catalog entry for a model name, if listed."""
    return next((entry for entry in CATALOG if entry.name == name), None)


def catalog_model(entry: CatalogEntry) -> ModelInfo:
    """Describe a catalog entry as a not-yet-installed ModelInfo."""
    base, _, tag = entry.name.partition(":")
    fields = ("size_bytes", "family", "parameter_size", "parameter_count",
              "quantization_level", "context_length", "block_count", "head_count",
              "head_count_kv", "embedding_length")
    return ModelInfo(
        name=entry.name, model=base, tag=tag, size_bytes=entry.download_bytes,
        family=entry.family, architecture=entry.family, parameter_size=entry.parameter_size,
        parameter_count=entry.parameter_count, quantization_level=entry.quantization_level,
        context_length=entry.context_length, block_count=entry.block_count,
        head_count=entry.head_count, head_count_kv=entry.head_count_kv,
        embedding_length=entry.embedding_length, capabilities=None, remote=False,
        sources={field: SOURCE_CATALOG for field in fields},
    )


def catalog_models(exclude: set[str] | frozenset[str] = frozenset()) -> tuple[ModelInfo, ...]:
    """Return catalog models whose names are not in exclude (e.g. installed ones)."""
    return tuple(catalog_model(entry) for entry in CATALOG if entry.name not in exclude)
