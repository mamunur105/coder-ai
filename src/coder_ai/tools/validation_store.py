"""Persist tool-call validation results per model, tied to model identity."""

import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

from coder_ai.config.editor import atomic_write_text
from coder_ai.config.settings import config_dir
from coder_ai.tools.validation import PROTOCOL_VERSION, STATUSES, ValidationResult

STORE_FILENAME = "tool-validation.json"
STORE_VERSION = 1


@dataclass(frozen=True)
class ValidationRecord:
    """A saved validation result; it only applies to the same digest and protocol."""

    model: str
    digest: str
    status: str
    reason: str
    validated_at: str
    protocol: int
    ollama_version: str | None = None


def store_path() -> Path:
    """Return the validation store next to the config file."""
    return config_dir() / STORE_FILENAME


class ValidationStore:
    """Read and write validation records; corrupt or old data is ignored."""

    def __init__(self, path: Path | None = None) -> None:
        """Use the given file, or the default next to the config file."""
        self.path = store_path() if path is None else path

    def _load(self) -> dict[str, ValidationRecord]:
        """Return valid records by model name; anything malformed is dropped."""
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            entries = data.get("models", {}) if data.get("schema_version") == STORE_VERSION else {}
        except (OSError, ValueError, AttributeError):
            return {}
        records = {}
        for name, entry in entries.items() if isinstance(entries, dict) else ():
            try:
                record = ValidationRecord(**{key: entry[key] for key in ValidationRecord.__dataclass_fields__
                                             if key in entry})
            except (TypeError, KeyError):
                continue
            if record.model == name and record.status in STATUSES and record.digest:
                records[name] = record
        return records

    def all(self) -> dict[str, ValidationRecord]:
        """Return every readable record, current or not."""
        return self._load()

    def current(self, model: str, digest: str | None) -> ValidationRecord | None:
        """Return the record only if it matches this exact model build and protocol."""
        record = self._load().get(model)
        if record is None or not digest or record.digest != digest:
            return None
        if record.protocol != PROTOCOL_VERSION:
            return None
        return record

    def save(self, result: ValidationResult, digest: str, ollama_version: str | None) -> ValidationRecord:
        """Store a result for one model build, replacing older records for it."""
        record = ValidationRecord(
            model=result.model, digest=digest, status=result.status, reason=result.reason,
            validated_at=datetime.now(UTC).replace(microsecond=0).isoformat(),
            protocol=result.protocol, ollama_version=ollama_version,
        )
        records = self._load()
        records[record.model] = record
        payload = {"schema_version": STORE_VERSION,
                   "models": {name: asdict(item) for name, item in sorted(records.items())}}
        atomic_write_text(self.path, json.dumps(payload, indent=2) + "\n")
        return record
