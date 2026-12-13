"""Load and validate autonomy settings (Phase 9.1)."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

from coder_ai.autonomy.levels import AUTONOMY_LEVELS, DEFAULT_AUTONOMY_LEVEL, validate_level
from coder_ai.config.settings import ConfigError, config_path, reject_secret_keys


@dataclass(frozen=True)
class AutonomySettings:
    """Effective autonomy configuration."""

    level: str = DEFAULT_AUTONOMY_LEVEL

    def describe(self) -> str:
        """Return level id and short label."""
        from coder_ai.autonomy.levels import describe_level

        return f"{self.level} ({describe_level(self.level)})"


def load_autonomy_settings(
    path: Path | None = None,
    environ: dict[str, str] | None = None,
) -> AutonomySettings:
    """Load autonomy level from config file and environment."""
    path = config_path() if path is None else path
    environ = dict(os.environ) if environ is None else environ
    level = DEFAULT_AUTONOMY_LEVEL

    if path.is_file():
        try:
            with path.open("rb") as handle:
                data = tomllib.load(handle)
        except tomllib.TOMLDecodeError as error:
            raise ConfigError(f"Invalid TOML in {path}: {error}") from error
        reject_secret_keys(data, path)
        section = data.get("autonomy")
        if section is not None:
            if not isinstance(section, dict):
                raise ConfigError(f"{path}: [autonomy] must be a table.")
            if "level" in section:
                if not isinstance(section["level"], str) or not section["level"].strip():
                    raise ConfigError(f"{path}: autonomy.level must be a non-empty string.")
                try:
                    level = validate_level(section["level"])
                except ValueError as error:
                    raise ConfigError(f"{path}: {error}") from error

    env_level = environ.get("CODER_AI_AUTONOMY_LEVEL", "").strip()
    if env_level:
        try:
            level = validate_level(env_level)
        except ValueError as error:
            raise ConfigError(str(error)) from error

    return AutonomySettings(level)


def supported_levels_text() -> str:
    """Return comma-separated supported level ids."""
    return ", ".join(AUTONOMY_LEVELS)


def save_autonomy_level(level: str, path: Path | None = None) -> AutonomySettings:
    """Persist a validated autonomy level to the config file."""
    from coder_ai.autonomy.audit import record_level_changed
    from coder_ai.config.editor import atomic_write_text
    from coder_ai.config.settings import config_path, write_default_config

    level = validate_level(level)
    path = config_path() if path is None else path
    previous = load_autonomy_settings(path).level
    if not path.exists():
        write_default_config(path)
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    lines = text.splitlines()
    section = "[autonomy]"
    if section not in text:
        lines.extend(["", "# Autonomy level (Phase 9.1)", section, f'level = "{level}"'])
    else:
        in_section = False
        found = False
        for index, line in enumerate(lines):
            if line.strip() == section:
                in_section = True
                continue
            if in_section and line.strip().startswith("["):
                if not found:
                    lines.insert(index, f'level = "{level}"')
                in_section = False
                found = True
                break
            if in_section and line.strip().startswith("level"):
                lines[index] = f'level = "{level}"'
                found = True
        if in_section and not found:
            lines.append(f'level = "{level}"')
    updated = "\n".join(lines).rstrip() + "\n"
    if previous != level:
        record_level_changed(previous, level, source="cli")
    atomic_write_text(path, updated)
    return AutonomySettings(level)