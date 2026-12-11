"""Combine hardware fit and tool-call validation for installed models."""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from coder_ai.compatibility import assess_model, recommend
from coder_ai.compatibility.memory import GIB, parameter_count
from coder_ai.compatibility.schema import SUITABLE, Assessment
from coder_ai.providers.base import ChatProvider
from coder_ai.hardware.models import HardwareProfile
from coder_ai.models.catalog import CatalogEntry, catalog_entry, catalog_models
from coder_ai.models.report import clean, format_model_size
from coder_ai.models.schema import ModelInfo, ModelInventory
from coder_ai.tools.validation import (
    PROTOCOL_VERSION,
    STATUSES,
    VERIFIED,
    ValidationResult,
    validate_tool_calling,
)
from coder_ai.tools.validation_store import ValidationRecord, ValidationStore

Progress = Callable[[str], None]
Validator = Callable[..., ValidationResult]


@dataclass(frozen=True)
class ModelReadiness:
    """One installed model: hardware fit plus its current tool-call test result."""

    model: ModelInfo
    assessment: Assessment
    record: ValidationRecord | None
    stale: bool
    skip_reason: str | None
    unsaved_result: ValidationResult | None = None

    @property
    def tool_status(self) -> str | None:
        """Return the current validation status, or None if untested."""
        if self.record is not None:
            return self.record.status
        return self.unsaved_result.status if self.unsaved_result else None

    @property
    def tool_reason(self) -> str | None:
        """Return the short reason for the validation status."""
        if self.record is not None:
            return self.record.reason
        return self.unsaved_result.reason if self.unsaved_result else None

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable summary."""
        model, memory = self.model, self.assessment.memory
        return {
            "model": model.name, "digest": model.digest, "size_bytes": model.size_bytes,
            "parameter_size": model.parameter_size, "parameter_count": parameter_count(model),
            "quantization_level": model.quantization_level,
            "max_context_length": model.context_length,
            "hardware_classification": self.assessment.classification,
            "estimated_memory_bytes": memory.required_bytes, "memory_budget_bytes": memory.budget_bytes,
            "ollama_reports_tools": model.has_capability("tools"),
            "tool_validation": {
                "status": self.tool_status, "reason": self.tool_reason,
                "validated_at": self.record.validated_at if self.record else None,
                "protocol": self.record.protocol if self.record else None,
                "stale_result_ignored": self.stale,
                "saved": self.record is not None,
            },
            "testable": self.skip_reason is None, "not_testable_reason": self.skip_reason,
        }


def skip_reason(model: ModelInfo, assessment: Assessment) -> str | None:
    """Return why a model must not be tested, or None if it may be."""
    if model.remote:
        return "cloud model; CODER AI never sends tests to Ollama Cloud"
    if model.capabilities is not None and "completion" not in model.capabilities:
        return "does not generate text"
    if assessment.classification not in SUITABLE:
        return f"hardware: {assessment.classification}"
    return None


def readiness_rows(inventory: ModelInventory, profile: HardwareProfile,
                   store: ValidationStore) -> list[ModelReadiness]:
    """Return one row per installed model, sorted by name."""
    saved = store.all()
    rows = []
    for model in sorted(inventory.models, key=lambda item: item.name):
        assessment = assess_model(model, profile)
        record = store.current(model.name, model.digest)
        stale = record is None and model.name in saved
        rows.append(ModelReadiness(model, assessment, record, stale, skip_reason(model, assessment)))
    return rows


def run_tests(provider: ChatProvider, rows: list[ModelReadiness], names: list[str], refresh: bool,
              store: ValidationStore, ollama_version: str | None, active_model: str,
              on_progress: Progress, validator: Validator | None = None) -> list[ModelReadiness]:
    """Test the named models, reusing current results unless refresh is set."""
    validator = validator or validate_tool_calling
    updated = []
    for row in rows:
        if row.model.name not in names:
            updated.append(row)
            continue
        name = row.model.name
        if row.skip_reason:
            on_progress(f"  {clean(name)}: not tested ({row.skip_reason})")
            updated.append(row)
            continue
        if row.record is not None and not refresh:
            on_progress(f"  {clean(name)}: {row.record.status} (saved result from "
                        f"{row.record.validated_at}; use --refresh to test again)")
            updated.append(row)
            continue
        on_progress(f"  Testing {clean(name)} with 3 harmless prompts (local, nothing is executed)...")
        # Unload models other than the active one afterwards to limit memory use.
        result = validator(provider, name, unload_after=name != active_model)
        on_progress(f"  {clean(name)}: {result.status} - {result.reason} ({result.duration_seconds}s)")
        if row.model.digest and result.status in STATUSES:
            record = store.save(result, row.model.digest, ollama_version)
            updated.append(ModelReadiness(row.model, row.assessment, record, False, None))
        else:
            on_progress(f"  {clean(name)}: Ollama reported no digest, so the result is not saved.")
            updated.append(ModelReadiness(row.model, row.assessment, None, False, None, result))
    return updated


@dataclass(frozen=True)
class ToolsRecommendation:
    """The best tool-capable installed model, plus downloadable candidates."""

    best: ModelReadiness | None
    ranked: tuple[ModelReadiness, ...]
    candidates: tuple[tuple[Assessment, CatalogEntry], ...] = field(default_factory=tuple)


def recommend_for_tools(rows: list[ModelReadiness], profile: HardwareProfile) -> ToolsRecommendation:
    """Rank installed models with verified ones first; suggest untested downloads."""
    models = tuple(row.model for row in rows)
    status = {row.model.name: row.tool_status for row in rows if row.tool_status}
    ranking = recommend(tuple(row.assessment for row in rows), models, status)
    by_name = {row.model.name: row for row in rows}
    ranked = tuple(by_name[item.model] for item in
                   ([ranking.recommended] if ranking.recommended else []) + list(ranking.alternatives))
    best = next((row for row in ranked if row.tool_status == VERIFIED), None)

    catalog = catalog_models(exclude={row.model.name for row in rows})
    catalog_pick = recommend(tuple(assess_model(model, profile) for model in catalog), catalog)
    picks = ([catalog_pick.recommended] if catalog_pick.recommended else []) + list(catalog_pick.alternatives)
    candidates = tuple((item, catalog_entry(item.model)) for item in picks if catalog_entry(item.model))
    return ToolsRecommendation(best, ranked, candidates)


def _gib(value: int | None) -> str:
    """Format bytes as GiB, or '-'."""
    return "-" if value is None else f"{value / GIB:.1f} GiB"


def readiness_table(rows: list[ModelReadiness]) -> str:
    """Return a table of installed models, hardware fit and tool test results."""
    if not rows:
        return "No models are installed in Ollama."
    header = ("MODEL", "SIZE", "PARAMS", "QUANT", "MAX CTX", "HARDWARE", "MEMORY", "TOOL TEST", "TESTED")
    table = [header]
    for row in rows:
        model = row.model
        status = row.tool_status or ("stale" if row.stale else "not tested")
        tested = row.record.validated_at[:10] if row.record else "-"
        table.append((clean(model.name), format_model_size(model.size_bytes), model.parameter_size or "-",
                      model.quantization_level or "-",
                      str(model.context_length) if model.context_length else "-",
                      row.assessment.classification, _gib(row.assessment.memory.required_bytes),
                      status, tested))
    widths = [max(len(line[column]) for line in table) for column in range(len(header))]
    return "\n".join("  ".join(cell.ljust(width) for cell, width in zip(line, widths)).rstrip()
                     for line in table)


def family_notes(rows: list[ModelReadiness]) -> dict[str, str]:
    """Map model base names to an installed relative's failed test result (a fact, not a prediction)."""
    notes = {}
    for row in rows:
        if row.tool_status not in (None, VERIFIED):
            notes.setdefault(row.model.model, f"same model family as {row.model.name}, which tested "
                                              f"{row.tool_status} here")
    return notes


def format_tools_recommendation(result: ToolsRecommendation, rows: list[ModelReadiness],
                                active_model: str) -> str:
    """Explain which model can use project tools and what to do next."""
    lines = []
    active = next((row for row in rows if row.model.name == active_model), None)
    if result.best is not None:
        best = result.best
        lines.append(f"Recommended for project tools: {clean(best.model.name)}")
        lines.append(f"  Hardware: {best.assessment.classification}; tool test: verified on "
                     f"{best.record.validated_at if best.record else 'this run'}")
        if best.model.name != active_model:
            lines.append(f"  Your active model is {clean(active_model)}. Run `coder setup` to switch; "
                         "it asks before changing anything and keeps your current model installed.")
        else:
            lines.append("  This is your active model, so project tools can be enabled.")
    else:
        lines.append("No installed model has passed the structured tool-call test, so project tools "
                     "stay disabled. Ordinary chat still works.")
        if active is not None and active.tool_status:
            lines.append(f"  {clean(active_model)}: {active.tool_status} - {active.tool_reason}")
        untested = [row.model.name for row in result.ranked if row.tool_status is None]
        if untested:
            lines.append(f"  Not tested yet: {', '.join(untested)}. Run `coder models test-tools --all`.")
    lines += ["", "Installed models:", readiness_table(rows)]

    if result.best is None and result.candidates:
        lines += ["", "Models you could try (not installed; tool calling is unknown until downloaded "
                      "and tested):"]
        relatives = family_notes(rows)
        for assessment, entry in result.candidates[:4]:
            notes = [text for text in (entry.note, relatives.get(entry.name.partition(":")[0])) if text]
            note = f"; {'; '.join(notes)}" if notes else ""
            lines.append(f"  {entry.name}: about {format_model_size(entry.download_bytes)}, "
                         f"{assessment.classification}{note}")
        lines += ["", "To try one: run `coder setup`, press m and pick it. Setup shows the size and free "
                      "space and asks before downloading, tests the model, and asks before activating "
                      "it. Nothing is deleted."]
    lines += ["", "Hardware fit is an estimate, and only the structured tool-call test shows whether "
                  "tools work."]
    return "\n".join(lines)


def readiness_json(rows: list[ModelReadiness], active_model: str,
                   result: ToolsRecommendation | None = None) -> dict[str, Any]:
    """Return rows (and optionally the recommendation) as JSON-ready data."""
    data: dict[str, Any] = {"schema_version": 1, "protocol": PROTOCOL_VERSION,
                            "active_model": active_model,
                            "models": [row.to_dict() for row in rows]}
    if result is not None:
        data["recommended_for_tools"] = result.best.model.name if result.best else None
        data["candidates_to_download"] = [
            {"model": entry.name, "download_bytes": entry.download_bytes,
             "hardware_classification": assessment.classification,
             "tool_validation": None, "note": entry.note,
             "related_installed_result": family_notes(rows).get(entry.name.partition(":")[0])}
            for assessment, entry in result.candidates]
    return data
