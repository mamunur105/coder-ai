"""Persist tool-call validation results per provider and model, tied to the exact build.

Schema version 2 (ADR-020) keys records by provider id, then model id:
``{"schema_version": 2, "providers": {"ollama": {"qwen2.5-coder:7b": {...}}}}``. Version 1
files (``{"schema_version": 1, "models": {...}}``) predate provider ids; every record in them
came from Ollama, so they are read as Ollama records and written back as version 2 on the next
save. An older CODER AI ignores a version 2 file and simply tests the model again.
"""

import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

from coder_ai.config.editor import atomic_write_text
from coder_ai.config.settings import config_dir
from coder_ai.tools.validation import PROTOCOL_VERSION, STATUSES, ValidationResult

STORE_FILENAME = "tool-validation.json"
STORE_VERSION = 2
LEGACY_STORE_VERSION = 1
# Version 1 records were all made through Ollama, the only provider at the time.
LEGACY_PROVIDER_ID = "ollama"


@dataclass(frozen=True)
class ValidationRecord:
    """A saved validation result; it only applies to the same provider, build and protocol."""

    model: str
    digest: str
    status: str
    reason: str
    validated_at: str
    protocol: int
    ollama_version: str | None = None
    provider: str = LEGACY_PROVIDER_ID


def store_path() -> Path:
    """Return the validation store next to the config file."""
    return config_dir() / STORE_FILENAME


def _record(provider: str, name: str, entry: object) -> ValidationRecord | None:
    """Return a valid record for provider and model name, or None if the entry is malformed."""
    if not isinstance(entry, dict):
        return None
    try:
        values = {key: entry[key] for key in ValidationRecord.__dataclass_fields__
                  if key in entry and key != "provider"}
        record = ValidationRecord(**values, provider=provider)
    except (TypeError, KeyError):
        return None
    if record.model == name and record.status in STATUSES and record.digest:
        return record
    return None


class ValidationStore:
    """Read and write validation records; corrupt or old data is ignored."""

    def __init__(self, path: Path | None = None) -> None:
        """Use the given file, or the default next to the config file."""
        self.path = store_path() if path is None else path

    def _load_all(self) -> dict[str, dict[str, ValidationRecord]]:
        """Return valid records by provider id, then model name; anything malformed is dropped."""
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            version = data.get("schema_version")
        except (OSError, ValueError, AttributeError):
            return {}
        if version == LEGACY_STORE_VERSION:
            groups = {LEGACY_PROVIDER_ID: data.get("models", {})}
        elif version == STORE_VERSION:
            groups = data.get("providers", {})
        else:
            return {}
        result: dict[str, dict[str, ValidationRecord]] = {}
        for provider, entries in groups.items() if isinstance(groups, dict) else ():
            if not isinstance(provider, str) or not isinstance(entries, dict):
                continue
            records = {name: record for name, entry in entries.items()
                       if (record := _record(provider, name, entry)) is not None}
            if records:
                result[provider] = records
        return result

    def all(self, provider: str = LEGACY_PROVIDER_ID) -> dict[str, ValidationRecord]:
        """Return every readable record for one provider, current or not.

        The default provider keeps callers that predate provider ids (Ollama model
        management) working unchanged.
        """
        return self._load_all().get(provider, {})

    def current(self, model: str, digest: str | None,
                provider: str = LEGACY_PROVIDER_ID) -> ValidationRecord | None:
        """Return the record only if it matches this provider, exact model build and protocol."""
        record = self.all(provider).get(model)
        if record is None or not digest or record.digest != digest:
            return None
        if record.protocol != PROTOCOL_VERSION:
            return None
        return record

    def save(self, result: ValidationResult, digest: str, ollama_version: str | None,
             provider: str = LEGACY_PROVIDER_ID) -> ValidationRecord:
        """Store a result for one provider's model build, replacing older records for it."""
        record = ValidationRecord(
            model=result.model, digest=digest, status=result.status, reason=result.reason,
            validated_at=datetime.now(UTC).replace(microsecond=0).isoformat(),
            protocol=result.protocol, ollama_version=ollama_version, provider=provider,
        )
        groups = self._load_all()
        groups.setdefault(provider, {})[record.model] = record
        payload = {"schema_version": STORE_VERSION,
                   "providers": {
                       group: {name: {key: value for key, value in asdict(item).items()
                                      if key != "provider"}
                               for name, item in sorted(records.items())}
                       for group, records in sorted(groups.items())}}
        atomic_write_text(self.path, json.dumps(payload, indent=2) + "\n")
        return record
