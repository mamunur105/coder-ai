"""Format compatibility assessments and recommendations as readable text."""

from coder_ai.compatibility.memory import GIB
from coder_ai.compatibility.schema import (
    DISCLAIMER,
    EXEC_CPU,
    EXEC_DEDICATED_GPU,
    EXEC_PARTIAL_GPU,
    EXEC_UNIFIED_GPU,
    Assessment,
    CompatibilityReport,
)
from coder_ai.models.report import clean

_EXECUTION_LABELS = {
    EXEC_UNIFIED_GPU: "GPU",
    EXEC_DEDICATED_GPU: "GPU",
    EXEC_PARTIAL_GPU: "GPU+RAM",
    EXEC_CPU: "CPU",
}


def tool_label(assessment: Assessment) -> str:
    """Return yes, no or unknown for tool support."""
    return {True: "yes", False: "no", None: "unknown"}[assessment.tool_support]


def memory_label(assessment: Assessment) -> str:
    """Return 'need / budget GiB (path)' or 'unknown'."""
    memory = assessment.memory
    if memory.required_bytes is None or memory.budget_bytes is None:
        return "unknown"
    path = _EXECUTION_LABELS.get(memory.execution, "CPU?")
    return (f"{memory.required_bytes / GIB:.1f} / {memory.budget_bytes / GIB:.1f} GiB "
            f"({path})")


def compatibility_table(report: CompatibilityReport) -> str:
    """Return the compatibility table, or a note when nothing is installed."""
    if not report.assessments:
        return "No models are installed in Ollama, so there is nothing to assess."
    rows = [("MODEL", "CLASSIFICATION", "TOOLS", "MEMORY (NEED / BUDGET)", "MAIN REASON")]
    rows += [(clean(item.model), item.classification, tool_label(item), memory_label(item),
              clean(item.summary)) for item in report.assessments]
    widths = [max(len(row[column]) for row in rows) for column in range(4)]
    return "\n".join("  ".join(cell.ljust(width) for cell, width in zip(row, widths))
                     + "  " + row[4] for row in rows)


def format_compatibility(report: CompatibilityReport) -> str:
    """Return the table plus each model's unknowns and the disclaimer."""
    lines = [compatibility_table(report)]
    unknown = [(item.model, item.unknowns) for item in report.assessments if item.unknowns]
    if unknown:
        lines += ["", "Unknown information:"]
        lines += [f"  - {clean(name)}: {'; '.join(items)}" for name, items in unknown]
    lines += ["", f"Note: {DISCLAIMER}"]
    return "\n".join(lines)


def _bullets(title: str, items: tuple[str, ...] | list[str]) -> list[str]:
    """Return a titled bullet list, or nothing if empty."""
    return [title, *(f"  - {clean(item)}" for item in items)] if items else []


def format_recommendation(report: CompatibilityReport) -> str:
    """Return the recommended model, its reasoning, limitations and alternatives."""
    recommendation = report.recommendation
    best = recommendation.recommended
    if best is None:
        lines = [recommendation.message]
        lines += _bullets("Assessed models:", [f"{item.model}: {item.summary}"
                                               for item in recommendation.rejected])
        lines += ["", f"Note: {DISCLAIMER}"]
        return "\n".join(lines)

    lines = [
        f"Recommended model  {clean(best.model)}",
        f"Classification     {best.classification} (confidence: {best.confidence})",
        f"Memory             {memory_label(best)}",
        "",
        *_bullets("Why:", recommendation.rationale),
    ]
    if best.limitations or best.unknowns:
        lines += ["", *_bullets("Limitations:", [*best.limitations,
                                                 *(f"Unknown: {item}" for item in best.unknowns)])]
    lines += ["", *(_bullets("Alternatives:", [f"{item.model} ({item.classification}): "
                                                f"{item.summary}" for item in recommendation.alternatives])
                    or ["Alternatives: none"])]
    if recommendation.rejected:
        lines += ["", *_bullets("Not recommended:", [f"{item.model} ({item.classification}): "
                                                     f"{item.summary}"
                                                     for item in recommendation.rejected])]
    lines += ["", "CODER AI's configured model was not changed.", f"Note: {DISCLAIMER}"]
    return "\n".join(lines)
