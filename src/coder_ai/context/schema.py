"""Data records for project context, retrieval and built prompts."""

from dataclasses import asdict, dataclass, field
from typing import Any

CONFIRMED = "confirmed"
INFERRED = "inferred"

# File categories.
SOURCE, TEST, DOC, CONFIG, MANIFEST, LOCK, BINARY, OTHER = (
    "source", "test", "doc", "config", "manifest", "lock", "binary", "other")


@dataclass(frozen=True)
class FileEntry:
    """Metadata and a short summary for one project file; never its full contents."""

    path: str
    size: int
    mtime_ns: int
    category: str
    language: str | None = None
    sha256: str | None = None
    symbols: tuple[str, ...] = ()
    headline: str | None = None
    skipped: str | None = None  # why contents were not read: large, binary, budget, unreadable

    @property
    def readable(self) -> bool:
        """Return True if the file's text was read and can be quoted."""
        return self.skipped is None and self.category not in (BINARY, LOCK)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible dictionary."""
        data = asdict(self)
        data["symbols"] = list(self.symbols)
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "FileEntry":
        """Rebuild an entry, raising TypeError/ValueError on malformed data."""
        entry = cls(**{key: data[key] for key in cls.__dataclass_fields__ if key in data})
        if not isinstance(entry.path, str) or not isinstance(entry.size, int) \
                or not isinstance(entry.mtime_ns, int):
            raise ValueError("malformed file entry")
        return cls(**{**asdict(entry), "symbols": tuple(str(item) for item in entry.symbols)})


@dataclass(frozen=True)
class Fact:
    """One statement about the project and how it is known."""

    label: str
    value: str
    basis: str = CONFIRMED  # confirmed from a file, or inferred from names and counts
    source: str | None = None

    def describe(self) -> str:
        """Return the value with its basis and source."""
        where = f" in {self.source}" if self.source else ""
        if self.basis == CONFIRMED:
            return f"{self.value} (found{where})"
        return f"{self.value} (inferred{where})"


@dataclass
class ProjectProfile:
    """What CODER AI learned about a project from safely inspected files."""

    name: str
    types: list[Fact] = field(default_factory=list)
    languages: list[tuple[str, int]] = field(default_factory=list)
    frameworks: list[Fact] = field(default_factory=list)
    dependencies: list[Fact] = field(default_factory=list)
    manifests: list[str] = field(default_factory=list)
    entry_points: list[Fact] = field(default_factory=list)
    source_dirs: list[str] = field(default_factory=list)
    test_dirs: list[str] = field(default_factory=list)
    docs: list[str] = field(default_factory=list)
    config_files: list[str] = field(default_factory=list)
    description: Fact | None = None
    git: dict[str, Any] | None = None
    unknown: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible dictionary."""
        data = asdict(self)
        data["languages"] = [list(item) for item in self.languages]
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ProjectProfile":
        """Rebuild a profile, raising TypeError/ValueError on malformed data."""
        facts = {key: [Fact(**item) for item in data.get(key, [])]
                 for key in ("types", "frameworks", "dependencies", "entry_points")}
        description = data.get("description")
        return cls(
            name=str(data["name"]),
            languages=[(str(name), int(count)) for name, count in data.get("languages", [])],
            manifests=[str(item) for item in data.get("manifests", [])],
            source_dirs=[str(item) for item in data.get("source_dirs", [])],
            test_dirs=[str(item) for item in data.get("test_dirs", [])],
            docs=[str(item) for item in data.get("docs", [])],
            config_files=[str(item) for item in data.get("config_files", [])],
            description=Fact(**description) if isinstance(description, dict) else None,
            git=data.get("git") if isinstance(data.get("git"), dict) else None,
            unknown=[str(item) for item in data.get("unknown", [])],
            **facts,
        )


@dataclass(frozen=True)
class Match:
    """A file the retriever considers relevant, with its score and why."""

    path: str
    score: float
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class Excerpt:
    """Current lines from one file, already redacted and numbered."""

    path: str
    text: str
    first_line: int
    last_line: int
    total_lines: int
    changed_since_scan: bool = False

    def heading(self) -> str:
        """Return a one-line title for the excerpt."""
        lines = (f"lines {self.first_line}-{self.last_line} of {self.total_lines}"
                 if self.total_lines else "empty file")
        changed = ", changed since the last scan" if self.changed_since_scan else ""
        return f"{self.path} ({lines}{changed})"


@dataclass
class BuiltContext:
    """The messages sent to the model and an honest account of what fit.

    system_text holds only trusted instructions; context_text is the separate data message
    with everything gathered from the project (untrusted, Phase 4.2), or "" if none.
    """

    messages: list[dict[str, Any]]
    system_text: str
    context_text: str
    history: list[dict[str, Any]]
    estimated_tokens: int
    budget_tokens: int
    window_tokens: int
    window_source: str
    included: list[str] = field(default_factory=list)
    omitted: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)

    def summary(self) -> str:
        """Return a short description of context usage."""
        text = (f"~{self.estimated_tokens:,} of ~{self.window_tokens:,} tokens "
                f"({self.window_source} window)")
        if self.omitted:
            text += "; did not fit: " + "; ".join(self.omitted)
        return text
