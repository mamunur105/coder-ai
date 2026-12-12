"""Reviewer role configuration (Phase 8.1, ADR-008)."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

from coder_ai.config.settings import ConfigError, config_path, reject_secret_keys
from coder_ai.review.registry import REVIEW_PROVIDER_IDS, normalize_review_provider

AUTO_PROVIDER = "auto"


@dataclass(frozen=True)
class ReviewerSettings:
    """Configured external reviewer preferences for plan tasks."""

    enabled: bool = False
    provider: str = AUTO_PROVIDER

    def resolved_explicit_provider(self) -> str | None:
        """Return a fixed provider id, or None when routing should choose."""
        if self.provider == AUTO_PROVIDER:
            return None
        return self.provider


def _parse_bool(value: object, name: str) -> bool:
    """Parse a config boolean."""
    if isinstance(value, bool):
        return value
    raise ConfigError(f"{name} must be true or false.")


def load_reviewer_settings(
    path: Path | None = None,
    environ: dict[str, str] | None = None,
) -> ReviewerSettings:
    """Load reviewer settings from config and environment."""
    path = config_path() if path is None else path
    environ = dict(os.environ) if environ is None else environ
    enabled = False
    provider = AUTO_PROVIDER

    if path.is_file():
        try:
            with path.open("rb") as handle:
                data = tomllib.load(handle)
        except tomllib.TOMLDecodeError as error:
            raise ConfigError(f"Invalid TOML in {path}: {error}") from error
        reject_secret_keys(data, path)
        section = data.get("reviewer")
        if section is not None:
            if not isinstance(section, dict):
                raise ConfigError(f"{path}: [reviewer] must be a table.")
            if "enabled" in section:
                enabled = _parse_bool(section["enabled"], f"{path} reviewer.enabled")
            if "provider" in section:
                if not isinstance(section["provider"], str) or not section["provider"].strip():
                    raise ConfigError(f"{path}: reviewer.provider must be a non-empty string.")
                provider = section["provider"].strip().lower()

    if environ.get("CODER_AI_REVIEWER_ENABLED", "").strip().lower() in ("1", "true", "yes"):
        enabled = True
    if environ.get("CODER_AI_REVIEWER_PROVIDER", "").strip():
        provider = environ["CODER_AI_REVIEWER_PROVIDER"].strip().lower()

    if provider != AUTO_PROVIDER:
        try:
            provider = normalize_review_provider(provider)
        except ValueError as error:
            raise ConfigError(str(error)) from error
        if provider not in REVIEW_PROVIDER_IDS and provider != AUTO_PROVIDER:
            raise ConfigError(f"Unknown reviewer provider {provider!r}.")
    return ReviewerSettings(enabled, provider)