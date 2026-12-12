"""Safely change CODER AI configuration files: validated, atomic writes only.

Each change is a critical audit event (ADR-021): it is recorded before the file is written,
and not written if it cannot be recorded. Only the setting's key and a safe value are kept.
"""

import json
import os
import re
import tempfile
import tomllib
from pathlib import Path
from typing import Any

from coder_ai import audit
from coder_ai.audit import AuditEvent, Outcome, Resource, ResourceKind
from coder_ai.config.settings import DEFAULT_CONFIG_TEMPLATE, ConfigError

_SECTION = re.compile(r"^\s*\[([^\]]+)\]\s*(#.*)?$")
_MODEL_LINE = re.compile(r"^\s*model\s*=")
_COMMENTED_MODEL_LINE = re.compile(r"^\s*#\s*model\s*=")
_PROVIDER_LINE = re.compile(r"^\s*provider\s*=")
_COMMENTED_PROVIDER_LINE = re.compile(r"^\s*#\s*provider\s*=")


def atomic_write_text(path: Path, text: str) -> None:
    """Write text to path atomically, so readers see the old or new file only."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    temp = Path(temp_name)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        if path.exists():
            os.chmod(temp, path.stat().st_mode & 0o777)
        os.replace(temp, path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


def _change(key: str, value: str) -> AuditEvent:
    """Return the audit intent for changing an allowlisted setting to value."""
    return AuditEvent("config.changed", Outcome.REQUESTED, audit.actor("config_editor"),
                      resource=Resource(ResourceKind.CONFIG, key),
                      metadata={"key": key,
                                "value": audit.identifier(audit.without_credentials(value))})


def _write_change(path: Path, text: str, key: str, value: str) -> None:
    """Record the change, write the file atomically, then record the outcome.

    Raises AuditUnavailable, without writing, if the change cannot be recorded first.
    """
    with audit.get_journal().critical(_change(key, value)):
        atomic_write_text(path, text)


def with_model(text: str, model: str) -> str:
    """Return config text with [ollama] model set, keeping all other lines."""
    line = f"model = {json.dumps(model)}"
    lines = text.splitlines()
    section = None
    header_index = commented_index = None
    for index, current in enumerate(lines):
        match = _SECTION.match(current)
        if match:
            section = match.group(1).strip()
            if section == "ollama":
                header_index = index
            continue
        if section != "ollama":
            continue
        if _MODEL_LINE.match(current):
            lines[index] = line
            return "\n".join(lines) + "\n"
        if commented_index is None and _COMMENTED_MODEL_LINE.match(current):
            commented_index = index

    if commented_index is not None:
        lines[commented_index] = line
    elif header_index is not None:
        lines.insert(header_index + 1, line)
    else:
        lines += ["", "[ollama]", line]
    return "\n".join(lines) + "\n"


def set_configured_model(path: Path, model: str) -> None:
    """Save the model to the config file; raise without writing if invalid."""
    original = path.read_text(encoding="utf-8") if path.exists() else DEFAULT_CONFIG_TEMPLATE
    updated = with_model(original, model)
    try:
        parsed: dict[str, Any] = tomllib.loads(updated)
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"Refusing to write an invalid config file: {error}") from error
    if parsed.get("ollama", {}).get("model") != model:
        raise ConfigError("Refusing to write: the model setting did not round-trip.")
    _write_change(path, updated, "ollama.model", model)


def with_provider(text: str, provider: str) -> str:
    """Return config text with the top-level provider set, keeping all other lines."""
    line = f"provider = {json.dumps(provider)}"
    lines = text.splitlines()
    first_section = commented_index = None
    for index, current in enumerate(lines):
        if _SECTION.match(current):
            first_section = index
            break
        if _PROVIDER_LINE.match(current):
            lines[index] = line
            return "\n".join(lines) + "\n"
        if commented_index is None and _COMMENTED_PROVIDER_LINE.match(current):
            commented_index = index

    if commented_index is not None:
        lines[commented_index] = line
    elif first_section is not None:
        lines[first_section:first_section] = [line, ""]
    else:
        lines.append(line)
    return "\n".join(lines) + "\n"


def set_configured_provider(path: Path, provider: str) -> None:
    """Save the active provider to the config file; raise without writing if invalid."""
    original = path.read_text(encoding="utf-8") if path.exists() else DEFAULT_CONFIG_TEMPLATE
    updated = with_provider(original, provider)
    try:
        parsed: dict[str, Any] = tomllib.loads(updated)
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"Refusing to write an invalid config file: {error}") from error
    if parsed.get("provider") != provider:
        raise ConfigError("Refusing to write: the provider setting did not round-trip.")
    _write_change(path, updated, "provider", provider)
