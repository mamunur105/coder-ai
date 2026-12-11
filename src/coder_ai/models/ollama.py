"""Detect the Ollama CLI and check the configured Ollama API, read-only."""

import os
import platform
import re
import shutil
import subprocess
from pathlib import Path

import httpx

from coder_ai.config.settings import Settings, is_loopback_host
from coder_ai.core.ollama_client import OllamaClient
from coder_ai.hardware.detector import display_path
from coder_ai.providers.credentials import child_environment
from coder_ai.models.schema import (
    STATE_MISCONFIGURED,
    STATE_NOT_INSTALLED,
    STATE_READY,
    STATE_STOPPED,
    STATE_UNREACHABLE,
    OllamaStatus,
)

OLLAMA_DOWNLOAD_URL = "https://ollama.com/download"
CLI_VERSION_TIMEOUT = 5.0
_VERSION_PATTERN = re.compile(r"version is\s+v?(\d[\w.+-]*)")


def known_cli_locations(system: str | None = None) -> list[Path]:
    """Return standard Ollama install locations for when ollama is not on PATH."""
    system = platform.system() if system is None else system
    if system == "Darwin":
        return [Path("/Applications/Ollama.app/Contents/Resources/ollama"),
                Path("/opt/homebrew/bin/ollama"), Path("/usr/local/bin/ollama")]
    if system == "Windows":
        local = os.environ.get("LOCALAPPDATA")
        return [Path(local) / "Programs" / "Ollama" / "ollama.exe"] if local else []
    return [Path("/usr/local/bin/ollama"), Path("/usr/bin/ollama")]


def find_cli() -> Path | None:
    """Return the Ollama executable on PATH or in a standard location."""
    found = shutil.which("ollama")
    if found:
        return Path(found)
    return next((path for path in known_cli_locations() if path.is_file()), None)


def cli_version(path: Path, notes: list[str]) -> str | None:
    """Return the client version printed by `ollama --version`, read-only."""
    try:
        result = subprocess.run(
            [str(path), "--version"], capture_output=True, text=True,
            timeout=CLI_VERSION_TIMEOUT, stdin=subprocess.DEVNULL, env=child_environment(),
        )
    except subprocess.TimeoutExpired:
        notes.append(f"`ollama --version` timed out after {CLI_VERSION_TIMEOUT:g}s")
        return None
    except OSError as error:
        notes.append(f"could not run `ollama --version`: {error}")
        return None

    # The client prints its version even when no server is running.
    match = _VERSION_PATTERN.search(f"{result.stdout}\n{result.stderr}")
    if not match:
        notes.append("could not read a version from `ollama --version`")
    return match.group(1) if match else None


def _check_api(client: OllamaClient) -> tuple[str | None, str | None, str | None]:
    """Return (version, error kind, error message) for the Ollama API."""
    host = client.base_url
    try:
        return client.version(), None, None
    except httpx.ConnectError:
        return None, "refused", f"Cannot connect to {host}"
    except httpx.TimeoutException:
        return None, "timeout", f"Timed out connecting to {host}"
    except httpx.HTTPStatusError as error:
        return None, "invalid", f"{host} returned HTTP {error.response.status_code}"
    except httpx.HTTPError as error:
        return None, "error", f"HTTP error talking to {host}: {error}"
    except (ValueError, KeyError, TypeError) as error:
        return None, "invalid", f"{host} did not respond like an Ollama server: {error}"


def misconfigured_status(error: Exception) -> OllamaStatus:
    """Return the status for an invalid Ollama host configuration."""
    cli = find_cli()
    return OllamaStatus(
        state=STATE_MISCONFIGURED,
        message=f"The Ollama host configuration is invalid: {error}",
        host=None, host_source=None, local=None,
        cli_installed=cli is not None,
        cli_path=display_path(cli) if cli else None,
        cli_version=None, api_reachable=False, api_version=None, api_error=str(error),
    )


def detect_ollama(
    settings: Settings,
    host_source: str | None = None,
    client: OllamaClient | None = None,
) -> OllamaStatus:
    """Check the CLI and the configured endpoint independently; changes nothing."""
    host = settings.ollama_host
    local = is_loopback_host(host)
    client = OllamaClient(model=settings.model, base_url=host) if client is None else client
    notes: list[str] = []

    cli = find_cli()
    version_of_cli = cli_version(cli, notes) if cli else None
    api_version, error_kind, error_message = _check_api(client)

    if api_version is not None:
        state = STATE_READY
        message = f"Ollama {api_version} is running at {host}."
        if local and cli is None:
            notes.append("The API answers, but no Ollama CLI was found on this computer "
                         "(it may run in a container or under another user).")
    elif error_kind == "invalid":
        state = STATE_MISCONFIGURED
        message = (f"{error_message}. Check that the configured host points at Ollama, "
                   "or run `coder doctor`.")
    elif local and error_kind == "refused":
        if cli is not None:
            state = STATE_STOPPED
            message = (f"Ollama is installed but not running at {host}. Start it by "
                       "opening the Ollama app or running `ollama serve`.")
        else:
            state = STATE_NOT_INSTALLED
            message = (f"Ollama was not found on this computer and nothing answers at "
                       f"{host}. Install it from {OLLAMA_DOWNLOAD_URL}.")
    else:
        state = STATE_UNREACHABLE
        where = "this computer" if local else "the remote host"
        message = f"{error_message}. Check that Ollama is running on {where} and reachable."

    return OllamaStatus(
        state=state,
        message=message,
        host=host,
        host_source=host_source,
        local=local,
        cli_installed=cli is not None,
        cli_path=display_path(cli) if cli else None,
        cli_version=version_of_cli,
        api_reachable=api_version is not None,
        api_version=api_version,
        api_error=error_message,
        notes=tuple(notes),
    )
