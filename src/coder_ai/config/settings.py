"""Load CODER AI settings from defaults, the environment and a config file."""

import ipaddress
import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import platformdirs

from coder_ai.core.ollama_client import DEFAULT_BASE_URL, DEFAULT_MODEL

APP_NAME = "coder-ai"
CONFIG_FILENAME = "config.toml"
OLLAMA_DEFAULT_PORT = 11434

DEFAULT_CONFIG_TEMPLATE = f"""\
# CODER AI configuration.
#
# Uncomment a setting to override its default. Settings are applied in
# this order, later ones winning:
#   1. built-in defaults
#   2. the OLLAMA_HOST environment variable
#   3. this file
#   4. CODER_AI_OLLAMA_HOST / CODER_AI_MODEL environment variables
#
# Never put API keys, tokens or passwords in this file.

[ollama]
# host = "{DEFAULT_BASE_URL}"
# model = "{DEFAULT_MODEL}"
"""


class ConfigError(Exception):
    """Raised when configuration values or the config file are invalid."""


@dataclass(frozen=True)
class Settings:
    """Hold the effective CODER AI settings."""

    ollama_host: str = DEFAULT_BASE_URL
    model: str = DEFAULT_MODEL


def config_dir() -> Path:
    """Return the per-user configuration directory for this platform."""
    return Path(platformdirs.user_config_dir(APP_NAME, appauthor=False))


def log_dir() -> Path:
    """Return the per-user log directory for this platform."""
    return Path(platformdirs.user_log_dir(APP_NAME, appauthor=False))


def config_path() -> Path:
    """Return the path of the user's configuration file."""
    return config_dir() / CONFIG_FILENAME


def normalize_host(value: str) -> str:
    """Convert an Ollama host value into a base URL such as http://host:port."""
    value = value.strip()
    if not value:
        raise ConfigError("Ollama host must not be empty.")

    # Ollama's own OLLAMA_HOST convention allows "host" or "host:port".
    bare = "://" not in value
    if bare:
        value = f"http://{value}"

    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError as error:
        raise ConfigError(f"Invalid Ollama host {value!r}: {error}") from error

    if bare and port is None:
        port = OLLAMA_DEFAULT_PORT

    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ConfigError(
            f"Invalid Ollama host {value!r}: expected http(s)://host[:port]."
        )

    hostname = parts.hostname
    # 0.0.0.0 is a server bind address; clients must connect to loopback.
    if hostname == "0.0.0.0":
        hostname = "127.0.0.1"
    if ":" in hostname:
        hostname = f"[{hostname}]"

    netloc = hostname if port is None else f"{hostname}:{port}"
    return f"{parts.scheme}://{netloc}{parts.path.rstrip('/')}"


def is_loopback_host(base_url: str) -> bool:
    """Return True when the base URL points at this machine."""
    hostname = urlsplit(base_url).hostname or ""
    if hostname == "localhost":
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def _read_config_file(path: Path) -> dict[str, str]:
    """Read the [ollama] table from the config file, if the file exists."""
    if not path.is_file():
        return {}

    try:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"Invalid TOML in {path}: {error}") from error
    except OSError as error:
        raise ConfigError(f"Cannot read {path}: {error}") from error

    section = data.get("ollama", {})
    if not isinstance(section, dict):
        raise ConfigError(f"{path}: [ollama] must be a table.")

    values: dict[str, str] = {}
    for key in ("host", "model"):
        if key in section:
            value = section[key]
            if not isinstance(value, str) or not value.strip():
                raise ConfigError(f"{path}: ollama.{key} must be a non-empty string.")
            values[key] = value.strip()
    return values


def resolve_settings(
    path: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> tuple[Settings, dict[str, str]]:
    """Return the effective settings and where each value came from."""
    path = config_path() if path is None else path
    environ = os.environ if environ is None else environ

    host, host_source = DEFAULT_BASE_URL, "default"
    model, model_source = DEFAULT_MODEL, "default"

    if environ.get("OLLAMA_HOST", "").strip():
        host, host_source = environ["OLLAMA_HOST"], "OLLAMA_HOST"

    file_values = _read_config_file(path)
    if "host" in file_values:
        host, host_source = file_values["host"], str(path)
    if "model" in file_values:
        model, model_source = file_values["model"], str(path)

    if environ.get("CODER_AI_OLLAMA_HOST", "").strip():
        host, host_source = environ["CODER_AI_OLLAMA_HOST"], "CODER_AI_OLLAMA_HOST"
    if environ.get("CODER_AI_MODEL", "").strip():
        model, model_source = environ["CODER_AI_MODEL"].strip(), "CODER_AI_MODEL"

    settings = Settings(ollama_host=normalize_host(host), model=model)
    return settings, {"ollama_host": host_source, "model": model_source}


def load_settings(
    path: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> Settings:
    """Return the effective settings, raising ConfigError when invalid."""
    return resolve_settings(path, environ)[0]


def write_default_config(path: Path | None = None) -> bool:
    """Create the commented default config file; never overwrite an existing one."""
    path = config_path() if path is None else path
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as handle:
            handle.write(DEFAULT_CONFIG_TEMPLATE)
    except FileExistsError:
        return False
    return True
