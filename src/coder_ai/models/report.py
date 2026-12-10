"""Format Ollama status and model inventories as readable text."""

import json
import re
from typing import Any

from coder_ai.models.schema import (
    STATE_MISCONFIGURED,
    STATE_NOT_INSTALLED,
    STATE_READY,
    STATE_STOPPED,
    ModelInfo,
    ModelInventory,
    OllamaStatus,
)

UNKNOWN = "-"
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f]")
# The same characters except newline and tab, which only lay out text.
_CONTROL_CHARS_EXCEPT_LAYOUT = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
# json.dumps escapes C0 itself; DEL and C1 are left raw when ensure_ascii is off.
_JSON_RAW_CONTROLS = re.compile(r"[\x7f-\x9f]")
_SERVICE_TEXT = {
    STATE_READY: "running",
    STATE_STOPPED: "not running",
    STATE_NOT_INSTALLED: "not running",
    STATE_MISCONFIGURED: "not responding like Ollama",
}


def clean(text: str) -> str:
    """Remove control characters so API data cannot inject terminal escapes."""
    return _CONTROL_CHARS.sub("", text)


def clean_lines(text: str) -> str:
    """Remove terminal control characters from multi-line text, keeping newlines and tabs.

    Strips C0 controls (ESC, BEL, CR, ...), DEL and C1 controls, so escape sequences in untrusted
    text cannot act on the terminal; their printable remainder stays visible.
    """
    return _CONTROL_CHARS_EXCEPT_LAYOUT.sub("", text)


def json_text(data: Any, indent: int | None = 2) -> str:
    """Serialize data as readable JSON whose control characters are all \\u escapes.

    Non-ASCII text stays readable and parsing the result gives back exactly the same data.
    """
    text = json.dumps(data, indent=indent, ensure_ascii=False)
    return _JSON_RAW_CONTROLS.sub(lambda match: f"\\u{ord(match.group()):04x}", text)


def format_model_size(value: int | None) -> str:
    """Format bytes in decimal GB/MB, matching `ollama list`."""
    if value is None:
        return UNKNOWN
    if value >= 1000**3:
        return f"{value / 1000**3:.1f} GB"
    return f"{value / 1000**2:.0f} MB"


def status_lines(status: OllamaStatus) -> list[tuple[str, str]]:
    """Return labelled lines describing the CLI, service and endpoint."""
    if status.cli_installed:
        version = f", version {status.cli_version}" if status.cli_version else ""
        cli = f"installed ({status.cli_path}{version})"
    else:
        cli = "not found"

    service = _SERVICE_TEXT.get(status.state, "unreachable")
    if status.api_version:
        service += f" (Ollama {status.api_version})"

    if status.host:
        where = "local" if status.local else "remote"
        source = f", from {status.host_source}" if status.host_source else ""
        endpoint = f"{status.host} ({where}{source})"
    else:
        endpoint = "invalid configuration"

    return [("Ollama CLI", cli), ("Ollama service", service), ("Endpoint", endpoint)]


def _capabilities(model: ModelInfo) -> str:
    """Return the capability list, or '-' when Ollama did not report it."""
    if model.capabilities is None:
        return UNKNOWN
    return ", ".join(model.capabilities) or "none reported"


def model_table(models: tuple[ModelInfo, ...]) -> str:
    """Return an aligned table of models."""
    header = ("NAME", "FAMILY", "PARAMS", "QUANT", "SIZE", "MAX CONTEXT", "CAPABILITIES")
    rows = [header]
    for model in models:
        rows.append((
            clean(model.name) + (" (cloud)" if model.remote else ""),
            clean(model.family or UNKNOWN),
            clean(model.parameter_size or UNKNOWN),
            clean(model.quantization_level or UNKNOWN),
            format_model_size(model.size_bytes),
            str(model.context_length) if model.context_length is not None else UNKNOWN,
            clean(_capabilities(model)),
        ))
    widths = [max(len(row[column]) for row in rows) for column in range(len(header) - 1)]
    return "\n".join(
        "  ".join(cell.ljust(width) for cell, width in zip(row, widths)) + "  " + row[-1]
        for row in rows
    )


def format_inventory(inventory: ModelInventory, include_status: bool = True) -> str:
    """Return the status summary (optional), model count, table and problems."""
    lines: list[str] = []
    if include_status:
        rows = status_lines(inventory.status)
        rows.append(("Models", f"{inventory.count} installed" if inventory.complete
                     else "unknown"))
        width = max(len(label) for label, _ in rows)
        lines.extend(f"{label:<{width}}  {value}" for label, value in rows)
        lines.append("")

    if inventory.status.state != STATE_READY:
        lines.append(inventory.status.message)
    elif not inventory.complete:
        lines.append("The model list could not be read.")
    elif not inventory.models:
        lines.append("No models are installed. Download one with, for example: "
                     "ollama pull qwen2.5-coder:7b")
    else:
        if not include_status:
            lines.append(f"{inventory.count} model(s) available through "
                         f"{inventory.status.host}")
            lines.append("")
        lines.append(model_table(inventory.models))

    problems = list(inventory.status.notes)
    if inventory.status.state == STATE_READY:
        problems.extend(inventory.errors)
    if problems:
        lines.append("")
        lines.append("Notes:")
        lines.extend(f"  - {clean(problem)}" for problem in problems)
    return "\n".join(lines)
