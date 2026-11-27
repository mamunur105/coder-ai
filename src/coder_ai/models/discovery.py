"""Discover models through the Ollama API and parse their metadata, read-only."""

from collections.abc import Collection, Mapping
from typing import Any

import httpx

from coder_ai.core.ollama_client import OllamaClient
from coder_ai.models.schema import (
    SOURCE_INFERRED,
    SOURCE_SHOW,
    SOURCE_TAGS,
    STATE_READY,
    ModelInfo,
    ModelInventory,
    OllamaStatus,
)

_REQUEST_ERRORS = (httpx.HTTPError, ValueError, KeyError, TypeError)


def _text(value: object) -> str | None:
    """Return a non-empty string, or None."""
    return value.strip() if isinstance(value, str) and value.strip() else None


def _count(value: object) -> int | None:
    """Return a non-negative integer (not a bool), or None."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _strings(value: object) -> tuple[str, ...] | None:
    """Return a tuple of strings from a list, or None if it is not a list."""
    if not isinstance(value, list):
        return None
    return tuple(item for item in value if isinstance(item, str))


def _http_error(error: Exception) -> str:
    """Describe a request failure, including Ollama's error message if any."""
    if isinstance(error, httpx.HTTPStatusError):
        try:
            detail = error.response.json().get("error")
        except (ValueError, AttributeError):
            detail = None
        status = error.response.status_code
        return f"HTTP {status}: {detail}" if detail else f"HTTP {status}"
    return str(error) or type(error).__name__


def split_name(name: str) -> tuple[str, str, bool]:
    """Split 'model:tag' and report whether the tag was inferred as 'latest'."""
    base, sep, tag = name.rpartition(":")
    # A colon inside a registry host (host:port/model) is not a tag separator.
    if sep and "/" not in tag:
        return base, tag, False
    return name, "latest", True


def parse_model(entry: Mapping[str, Any], show: Mapping[str, Any] | None = None,
                inspection_error: str | None = None) -> ModelInfo:
    """Build ModelInfo from a /api/tags entry and an optional /api/show reply."""
    name = _text(entry.get("name")) or _text(entry.get("model")) or ""
    base, tag, tag_inferred = split_name(name)
    sources: dict[str, str] = {}
    values: dict[str, Any] = {}

    def record(field: str, value: object, source: str) -> None:
        """Keep a reported value and remember where it came from."""
        if value is not None:
            values[field] = value
            sources[field] = source

    if tag_inferred:
        sources["tag"] = SOURCE_INFERRED

    details = entry.get("details") if isinstance(entry.get("details"), dict) else {}
    record("digest", _text(entry.get("digest")), SOURCE_TAGS)
    record("size_bytes", _count(entry.get("size")), SOURCE_TAGS)
    record("modified_at", _text(entry.get("modified_at")), SOURCE_TAGS)
    for field in ("format", "family", "parameter_size", "quantization_level"):
        record(field, _text(details.get(field)), SOURCE_TAGS)
    record("families", _strings(details.get("families")) or None, SOURCE_TAGS)
    record("context_length", _count(details.get("context_length")), SOURCE_TAGS)
    record("embedding_length", _count(details.get("embedding_length")), SOURCE_TAGS)
    record("capabilities", _strings(entry.get("capabilities")), SOURCE_TAGS)

    if show is not None:
        show_details = show.get("details") if isinstance(show.get("details"), dict) else {}
        for field in ("format", "family", "parameter_size", "quantization_level"):
            record(field, _text(show_details.get(field)), SOURCE_SHOW)
        record("families", _strings(show_details.get("families")) or None, SOURCE_SHOW)
        record("capabilities", _strings(show.get("capabilities")), SOURCE_SHOW)

        info = show.get("model_info") if isinstance(show.get("model_info"), dict) else {}
        architecture = _text(info.get("general.architecture"))
        record("architecture", architecture, SOURCE_SHOW)
        record("parameter_count", _count(info.get("general.parameter_count")), SOURCE_SHOW)
        if architecture:
            record("context_length", _count(info.get(f"{architecture}.context_length")),
                   SOURCE_SHOW)
            record("embedding_length", _count(info.get(f"{architecture}.embedding_length")),
                   SOURCE_SHOW)
            record("block_count", _count(info.get(f"{architecture}.block_count")), SOURCE_SHOW)
            record("head_count", _count(info.get(f"{architecture}.attention.head_count")),
                   SOURCE_SHOW)
            record("head_count_kv",
                   _count(info.get(f"{architecture}.attention.head_count_kv")), SOURCE_SHOW)

    # Ollama marks cloud models with remote_* fields; the name suffix is a fallback.
    if _text(entry.get("remote_host")) or _text(entry.get("remote_model")):
        record("remote", True, SOURCE_TAGS)
    else:
        record("remote", name.endswith(("-cloud", ":cloud")), SOURCE_INFERRED)

    return ModelInfo(
        name=name, model=base, tag=tag, **values,
        inspected=show is not None, inspection_error=inspection_error, sources=sources,
    )


def discover_models(
    client: OllamaClient,
    status: OllamaStatus,
    inspect: bool | Collection[str] = True,
) -> ModelInventory:
    """List models and inspect them; one failed inspection never aborts the rest."""
    if status.state != STATE_READY:
        return ModelInventory(status, (), complete=False,
                              errors=("Ollama is not available; no models listed.",))

    try:
        entries = client.tags().get("models")
    except _REQUEST_ERRORS as error:
        return ModelInventory(status, (), complete=False,
                              errors=(f"Could not list models: {_http_error(error)}",))
    if not isinstance(entries, list):
        return ModelInventory(status, (), complete=False,
                              errors=("Malformed /api/tags response: 'models' is not a list.",))

    models: list[ModelInfo] = []
    errors: list[str] = []
    for index, entry in enumerate(entries):
        name = None
        if isinstance(entry, dict):
            name = _text(entry.get("name")) or _text(entry.get("model"))
        if not name:
            errors.append(f"Skipped malformed model entry #{index + 1} in /api/tags.")
            continue

        should_inspect = inspect is True or (not isinstance(inspect, bool) and name in inspect)
        show, error_text = None, None
        if should_inspect:
            try:
                show = client.show(name)
            except _REQUEST_ERRORS as error:
                error_text = _http_error(error)
                errors.append(f"Could not inspect {name}: {error_text}")
        models.append(parse_model(entry, show, error_text))

    return ModelInventory(status, tuple(models), complete=True, errors=tuple(errors))
