"""The saved project index: file metadata, scan limits and the detected profile."""

from dataclasses import dataclass, field
from typing import Any

from coder_ai.context.schema import FileEntry, ProjectProfile

INDEX_VERSION = 1


@dataclass
class ScanChanges:
    """What changed since the previous scan."""

    added: list[str] = field(default_factory=list)
    modified: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    renamed: list[tuple[str, str]] = field(default_factory=list)
    reused: int = 0

    @property
    def changed(self) -> bool:
        """Return True if any file was added, modified, deleted or renamed."""
        return bool(self.added or self.modified or self.deleted or self.renamed)

    def summary(self) -> str:
        """Return a one-line description of the changes."""
        parts = [f"{len(items)} {label}" for label, items in (
            ("added", self.added), ("modified", self.modified), ("deleted", self.deleted),
            ("renamed", self.renamed)) if items]
        parts.append(f"{self.reused} unchanged")
        return ", ".join(parts)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible dictionary."""
        return {"added": self.added, "modified": self.modified, "deleted": self.deleted,
                "renamed": [list(pair) for pair in self.renamed], "unchanged": self.reused}


@dataclass
class ProjectIndex:
    """Metadata for every scanned file plus how complete the scan was."""

    root: str
    entries: dict[str, FileEntry]
    scanned_at: float
    complete: bool = True
    limits_hit: list[str] = field(default_factory=list)
    skipped: dict[str, int] = field(default_factory=dict)
    profile: ProjectProfile | None = None

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible dictionary."""
        return {
            "schema_version": INDEX_VERSION,
            "root": self.root,
            "scanned_at": self.scanned_at,
            "complete": self.complete,
            "limits_hit": self.limits_hit,
            "skipped": self.skipped,
            "profile": self.profile.to_dict() if self.profile else None,
            "files": [entry.to_dict() for entry in sorted(self.entries.values(), key=lambda e: e.path)],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ProjectIndex":
        """Rebuild an index, raising TypeError/ValueError/KeyError on malformed data."""
        if data.get("schema_version") != INDEX_VERSION:
            raise ValueError("unsupported index version")
        entries = {}
        for item in data["files"]:
            entry = FileEntry.from_dict(item)
            entries[entry.path] = entry
        profile = data.get("profile")
        return cls(
            root=str(data["root"]),
            entries=entries,
            scanned_at=float(data["scanned_at"]),
            complete=bool(data.get("complete", False)),
            limits_hit=[str(item) for item in data.get("limits_hit", [])],
            skipped={str(key): int(value) for key, value in dict(data.get("skipped", {})).items()},
            profile=ProjectProfile.from_dict(profile) if isinstance(profile, dict) else None,
        )
