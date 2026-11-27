"""Safely change CODER AI configuration files: validated, atomic writes only."""

import json
import os
import re
import tempfile
import tomllib
from pathlib import Path
from typing import Any

from coder_ai.config.settings import DEFAULT_CONFIG_TEMPLATE, ConfigError

_SECTION = re.compile(r"^\s*\[([^\]]+)\]\s*(#.*)?$")
_MODEL_LINE = re.compile(r"^\s*model\s*=")
_COMMENTED_MODEL_LINE = re.compile(r"^\s*#\s*model\s*=")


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
    atomic_write_text(path, updated)
