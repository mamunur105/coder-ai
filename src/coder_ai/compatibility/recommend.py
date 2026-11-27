"""Rank assessed models and pick the best installed model for CODER AI."""

from collections.abc import Mapping

from coder_ai.compatibility.assess import assess_model
from coder_ai.compatibility.memory import parameter_count
from coder_ai.compatibility.schema import (
    COMPATIBLE,
    CONFIDENCE_HIGH,
    CONFIDENCE_MEDIUM,
    EXEC_DEDICATED_GPU,
    EXEC_PARTIAL_GPU,
    EXEC_UNIFIED_GPU,
    SUITABLE,
    Assessment,
    CompatibilityReport,
    Recommendation,
)
from coder_ai.hardware.models import HardwareProfile
from coder_ai.models.schema import ModelInfo, ModelInventory

# Tool-call validation outranks everything when it is supplied: a verified model
# is preferred, then untested models, then models that failed the test.
TOOL_RANK = {"verified": 0, None: 1, "not_tested": 1}

RANKING_ORDER = (
    "classification (compatible first)",
    "tool support (yes, then unknown, then no)",
    "GPU execution (full GPU, then partial, then CPU)",
    "coding specialization",
    "confidence",
    "memory headroom (up to 60%, up to 80%, above 80% of the budget)",
    "parameter count (larger first, only after all of the above)",
    "name (alphabetical)",
)


def _rank_key(assessment: Assessment, model: ModelInfo,
              tool_status: Mapping[str, str] | None = None) -> tuple:
    """Return a deterministic sort key; lower sorts first."""
    validated = 0 if tool_status is None else TOOL_RANK.get(tool_status.get(assessment.model), 2)
    tools = {True: 0, None: 1, False: 2}[assessment.tool_support]
    execution = {EXEC_UNIFIED_GPU: 0, EXEC_DEDICATED_GPU: 0, EXEC_PARTIAL_GPU: 1}.get(
        assessment.memory.execution, 2)
    confidence = {CONFIDENCE_HIGH: 0, CONFIDENCE_MEDIUM: 1}.get(assessment.confidence, 2)
    ratio = assessment.memory.usage_ratio
    pressure = 2 if ratio is None or ratio > 0.8 else (1 if ratio > 0.6 else 0)
    params = parameter_count(model)
    return (
        validated,
        0 if assessment.classification == COMPATIBLE else 1,
        tools,
        execution,
        0 if assessment.coding_specialized else 1,
        confidence,
        pressure,
        -(params or 0),
        assessment.model,
    )


def _rationale(best: Assessment, candidates: int) -> tuple[str, ...]:
    """Explain why the top-ranked model was chosen."""
    lines = list(best.reasons)
    if candidates > 1:
        lines.append(f"Ranked first of {candidates} suitable models by "
                     f"{', '.join(RANKING_ORDER[:6])}.")
    return tuple(lines)


def recommend(assessments: tuple[Assessment, ...], models: tuple[ModelInfo, ...],
              tool_status: Mapping[str, str] | None = None) -> Recommendation:
    """Pick the best suitable model, listing alternatives and rejected models.

    With tool_status (model name to validation status), models that passed the
    structured tool-call test rank first. Hardware suitability is still required.
    """
    by_name = {model.name: model for model in models}
    suitable = sorted((item for item in assessments if item.classification in SUITABLE),
                      key=lambda item: _rank_key(item, by_name[item.model], tool_status))
    rejected = tuple(sorted((item for item in assessments if item.classification not in SUITABLE),
                            key=lambda item: item.model))

    if not assessments:
        return Recommendation(None, (), (), (), "No models are installed in Ollama.")
    if not suitable:
        return Recommendation(None, (), (), rejected,
                              "No installed model is suitable for CODER AI on this hardware.")

    best = suitable[0]
    return Recommendation(
        recommended=best,
        rationale=_rationale(best, len(suitable)),
        alternatives=tuple(suitable[1:]),
        rejected=rejected,
        message=f"{best.model} is the most suitable installed model ({best.classification}).",
    )


def ollama_summary(inventory: ModelInventory) -> dict[str, object]:
    """Return the Ollama facts included with compatibility results."""
    return {"state": inventory.status.state, "message": inventory.status.message,
            "host": inventory.status.host, "model_count": inventory.count,
            "complete": inventory.complete, "errors": list(inventory.errors)}


def evaluate(inventory: ModelInventory, profile: HardwareProfile) -> CompatibilityReport:
    """Assess every installed model and build the recommendation; read-only."""
    models = tuple(sorted(inventory.models, key=lambda model: model.name))
    assessments = tuple(assess_model(model, profile) for model in models)
    return CompatibilityReport(
        assessments=assessments,
        recommendation=recommend(assessments, models),
        ollama=ollama_summary(inventory),
    )
