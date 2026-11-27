"""Classify project files and extract short, bounded summaries and excerpts."""

import hashlib
import os
import re
from pathlib import Path, PurePosixPath

from coder_ai.context.privacy import redact_secrets
from coder_ai.context.schema import (
    BINARY,
    CONFIG,
    DOC,
    LOCK,
    MANIFEST,
    OTHER,
    SOURCE,
    TEST,
    Excerpt,
    FileEntry,
)
from coder_ai.tools.workspace import Workspace, WorkspaceError

BINARY_SNIFF_BYTES = 8192
MAX_SYMBOLS = 40
MAX_HEADLINE_CHARS = 160
MAX_EXCERPT_FILE_BYTES = 1024 * 1024
EXCERPT_CONTEXT_LINES = 6
MAX_EXCERPT_LINE_CHARS = 240

LANGUAGES = {
    ".py": "Python", ".pyi": "Python", ".js": "JavaScript", ".mjs": "JavaScript",
    ".cjs": "JavaScript", ".jsx": "JavaScript", ".ts": "TypeScript", ".tsx": "TypeScript",
    ".php": "PHP", ".rb": "Ruby", ".go": "Go", ".rs": "Rust", ".java": "Java", ".kt": "Kotlin",
    ".kts": "Kotlin", ".swift": "Swift", ".c": "C", ".h": "C/C++", ".cpp": "C++", ".cc": "C++",
    ".hpp": "C++", ".cs": "C#", ".vue": "Vue", ".svelte": "Svelte", ".html": "HTML",
    ".htm": "HTML", ".css": "CSS", ".scss": "SCSS", ".sass": "SCSS", ".less": "Less",
    ".sql": "SQL", ".sh": "Shell", ".bash": "Shell", ".zsh": "Shell", ".ps1": "PowerShell",
    ".md": "Markdown", ".rst": "reStructuredText", ".txt": "Text", ".json": "JSON",
    ".toml": "TOML", ".yaml": "YAML", ".yml": "YAML", ".xml": "XML", ".ini": "INI",
    ".cfg": "INI", ".twig": "Twig", ".dart": "Dart", ".lua": "Lua", ".r": "R", ".scala": "Scala",
}
# Languages that count as programming languages when naming the primary ones.
CODE_LANGUAGES = frozenset({
    "Python", "JavaScript", "TypeScript", "PHP", "Ruby", "Go", "Rust", "Java", "Kotlin", "Swift",
    "C", "C/C++", "C++", "C#", "Vue", "Svelte", "Shell", "PowerShell", "SQL", "Dart", "Lua", "R",
    "Scala", "HTML", "CSS", "SCSS", "Less", "Twig",
})
BINARY_EXTENSIONS = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".bmp", ".tiff", ".psd", ".pdf", ".zip",
    ".gz", ".tgz", ".tar", ".bz2", ".xz", ".7z", ".rar", ".jar", ".war", ".class", ".so",
    ".dylib", ".dll", ".exe", ".bin", ".o", ".a", ".pyc", ".pyo", ".whl", ".mp3", ".mp4",
    ".mov", ".avi", ".wav", ".ogg", ".webm", ".woff", ".woff2", ".ttf", ".otf", ".eot",
    ".sqlite", ".sqlite3", ".db", ".dat", ".iso", ".dmg", ".gguf", ".safetensors", ".pt", ".onnx",
})
MANIFESTS = frozenset({
    "pyproject.toml", "setup.py", "setup.cfg", "pipfile", "package.json", "composer.json",
    "cargo.toml", "go.mod", "pom.xml", "build.gradle", "build.gradle.kts", "gemfile",
    "cmakelists.txt",
})
LOCKFILES = frozenset({
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "composer.lock", "poetry.lock",
    "cargo.lock", "gemfile.lock", "uv.lock", "pipfile.lock", "go.sum", "bun.lockb",
})
CONFIG_NAMES = frozenset({
    "dockerfile", "makefile", "tsconfig.json", "jsconfig.json", "phpunit.xml",
    "phpunit.xml.dist", "docker-compose.yml", "docker-compose.yaml", "compose.yaml",
    "pytest.ini", "tox.ini", ".editorconfig", ".gitignore", ".gitattributes", "artisan",
})
CONFIG_EXTENSIONS = frozenset({".toml", ".yaml", ".yml", ".ini", ".cfg", ".json", ".xml", ".conf",
                               ".neon", ".lock"})
DOC_PREFIXES = ("readme", "changelog", "contributing", "license", "licence", "authors", "history",
                "security", "code_of_conduct")
TEST_DIRECTORIES = frozenset({"test", "tests", "__tests__", "spec", "specs", "testing", "e2e"})

_SYMBOL_PATTERNS: dict[str, tuple[tuple[re.Pattern[str], str], ...]] = {
    "Python": (
        (re.compile(r"^\s*class\s+(\w+)"), "class {}"),
        (re.compile(r"^\s*(?:async\s+)?def\s+(\w+)"), "def {}"),
        (re.compile(r"^\s*@\w+\.(?:get|post|put|patch|delete|route)\(\s*['\"]([^'\"]+)"), "route {}"),
    ),
    "JavaScript": (
        (re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?class\s+(\w+)"), "class {}"),
        (re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*(\w+)"),
         "function {}"),
        (re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+(\w+)\s*=\s*(?:async\s*)?(?:\([^)]*\)|\w+)\s*=>"),
         "function {}"),
        (re.compile(r"^\s*export\s+(?:const|let|var)\s+(\w+)"), "export {}"),
        (re.compile(r"^\s*(?:export\s+)?(?:interface|type|enum)\s+(\w+)"), "type {}"),
        (re.compile(r"^\s*(?:app|router)\.(?:get|post|put|patch|delete|use)\(\s*['\"]([^'\"]+)"),
         "route {}"),
    ),
    "PHP": (
        (re.compile(r"^\s*(?:(?:abstract|final|readonly)\s+)*(?:class|interface|trait|enum)\s+(\w+)"),
         "class {}"),
        (re.compile(r"^\s*(?:(?:public|private|protected|static|abstract|final)\s+)*function\s+&?(\w+)"),
         "function {}"),
        (re.compile(r"Route::(?:get|post|put|patch|delete|any|match|resource|apiResource)\(\s*['\"]([^'\"]+)"),
         "route {}"),
        (re.compile(r"add_(?:action|filter)\(\s*['\"]([^'\"]+)"), "hook {}"),
    ),
    "Ruby": ((re.compile(r"^\s*(?:class|module)\s+([\w:]+)"), "class {}"),
             (re.compile(r"^\s*def\s+([\w.?!]+)"), "def {}")),
    "Go": ((re.compile(r"^func\s+(?:\([^)]*\)\s*)?(\w+)"), "func {}"),
           (re.compile(r"^type\s+(\w+)"), "type {}")),
    "Rust": ((re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?fn\s+(\w+)"), "fn {}"),
             (re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:struct|enum|trait)\s+(\w+)"), "type {}")),
    "Java": ((re.compile(r"^\s*(?:public\s+|private\s+|protected\s+)?(?:abstract\s+|final\s+)?"
                         r"(?:class|interface|enum|record)\s+(\w+)"), "class {}"),),
    "Markdown": ((re.compile(r"^#{1,3}\s+(.+?)\s*#*$"), "# {}"),),
}
_SYMBOL_PATTERNS["TypeScript"] = _SYMBOL_PATTERNS["JavaScript"]
_SYMBOL_PATTERNS["Vue"] = _SYMBOL_PATTERNS["JavaScript"]
_SYMBOL_PATTERNS["Svelte"] = _SYMBOL_PATTERNS["JavaScript"]
_SYMBOL_PATTERNS["Kotlin"] = _SYMBOL_PATTERNS["Java"]
_SYMBOL_PATTERNS["C#"] = _SYMBOL_PATTERNS["Java"]


def language_of(name: str) -> str | None:
    """Return the language for a file name, or None if unknown."""
    lowered = name.lower()
    if lowered == "dockerfile":
        return "Dockerfile"
    if lowered == "makefile":
        return "Make"
    return LANGUAGES.get(os.path.splitext(lowered)[1])


def is_test_path(relative: str) -> bool:
    """Return True for files in test folders or named like tests."""
    path = PurePosixPath(relative.lower())
    name = path.name
    if any(part in TEST_DIRECTORIES for part in path.parts[:-1]):
        return True
    return (name.startswith("test_") and name.endswith(".py")) or name.endswith("_test.py") \
        or name.endswith("_test.go") or re.search(r"\.(test|spec)\.[jt]sx?$", name) is not None \
        or name.endswith("test.php")


def categorize(relative: str) -> str:
    """Return the category of a project file from its path alone."""
    path = PurePosixPath(relative)
    name = path.name.lower()
    extension = path.suffix.lower()
    if extension in BINARY_EXTENSIONS:
        return BINARY
    if name in LOCKFILES:
        return LOCK
    if name in MANIFESTS or (name.startswith("requirements") and extension == ".txt"):
        return MANIFEST
    language = language_of(name)
    if language in CODE_LANGUAGES and is_test_path(relative):
        return TEST
    if name.startswith(DOC_PREFIXES) or extension in (".md", ".rst") \
            or (extension == ".txt" and "docs" in (part.lower() for part in path.parts)):
        return DOC
    if name in CONFIG_NAMES or extension in CONFIG_EXTENSIONS \
            or re.search(r"\.config\.[cm]?[jt]s$", name) or (name.startswith(".") and not extension):
        return CONFIG
    if language in CODE_LANGUAGES:
        return SOURCE
    return OTHER


def _headline(language: str | None, lines: list[str]) -> str | None:
    """Return a short description from the file's first docstring, comment or heading."""
    for index, line in enumerate(lines[:40]):
        stripped = line.strip()
        if not stripped or stripped.startswith("#!") or stripped in ("<?php", "'use strict';",
                                                                      '"use strict";'):
            continue
        header = re.match(r"^\s*\*?\s*(Plugin Name|Theme Name|Description):\s*(.+)", line)
        if header:
            return f"{header[1]}: {header[2].strip()}"
        if language == "Python" and stripped[:3] in ('"""', "'''"):
            text = stripped[3:].rstrip("\"'").strip()
            if not text and index + 1 < len(lines):
                text = lines[index + 1].strip()
            return text or None
        if language == "Markdown" and stripped.startswith("#"):
            return stripped.lstrip("#").strip() or None
        for marker in ("//", "#", "/**", "/*", "*", "--"):
            if stripped.startswith(marker):
                text = stripped[len(marker):].strip().rstrip("*/").strip()
                if text and not text.startswith(("-*-", "@", "eslint", "type:", "noqa")):
                    return text
                break
        else:
            return None
    return None


def symbols_of(language: str | None, lines: list[str]) -> tuple[str, ...]:
    """Return up to MAX_SYMBOLS definitions found with simple line patterns."""
    patterns = _SYMBOL_PATTERNS.get(language or "", ())
    found: list[str] = []
    for line in lines:
        for regex, template in patterns:
            match = regex.search(line)
            if match:
                symbol = template.format(match[1].strip()[:80])
                if symbol not in found:
                    found.append(symbol)
                break
        if len(found) >= MAX_SYMBOLS:
            break
    return tuple(found)


def describe_file(path: Path, relative: str, stat: os.stat_result, read_allowed: bool,
                  max_bytes: int) -> FileEntry:
    """Return metadata and a short summary for one regular file, reading at most max_bytes."""
    category = categorize(relative)
    language = language_of(path.name)
    base = {"path": relative, "size": stat.st_size, "mtime_ns": stat.st_mtime_ns,
            "category": category, "language": language}
    if category == BINARY:
        return FileEntry(**base, skipped="binary")
    if category == LOCK:
        return FileEntry(**base, skipped="lock file")
    if stat.st_size > max_bytes:
        return FileEntry(**base, skipped="large")
    if not read_allowed:
        return FileEntry(**base, skipped="budget")
    try:
        with path.open("rb") as handle:
            data = handle.read(max_bytes + 1)
    except OSError:
        return FileEntry(**base, skipped="unreadable")
    if b"\x00" in data[:BINARY_SNIFF_BYTES]:
        return FileEntry(**{**base, "category": BINARY}, skipped="binary")
    lines = data.decode("utf-8", errors="replace").splitlines()
    headline = _headline(language, lines)
    if headline:
        headline = redact_secrets(headline)[:MAX_HEADLINE_CHARS]
    return FileEntry(**base, sha256=hashlib.sha256(data).hexdigest(),
                     symbols=symbols_of(language, lines), headline=headline)


def read_text(workspace: Workspace, relative: str, max_bytes: int = MAX_EXCERPT_FILE_BYTES) -> str | None:
    """Return a project file's current text, or None if it must not or cannot be read."""
    try:
        path = workspace.resolve(relative)
        if path.is_symlink() or not path.is_file() or workspace.is_sensitive(path):
            return None
        if path.stat().st_size > max_bytes:
            return None
        data = path.read_bytes()
    except (OSError, ValueError, WorkspaceError):
        return None
    if b"\x00" in data[:BINARY_SNIFF_BYTES]:
        return None
    return data.decode("utf-8", errors="replace")


_DEFINITION = re.compile(r"\s*(?:async\s+)?(?:def|class|function|func|fn|public|private|protected|export)\b")
MAX_DEFINITION_LINES = 60


def _definition_end(lines: list[str], number: int) -> int:
    """Return the line after a definition's body: the next line indented no deeper, capped."""
    indent = len(lines[number]) - len(lines[number].lstrip())
    limit = min(len(lines), number + MAX_DEFINITION_LINES)
    for index in range(number + 1, limit):
        text = lines[index]
        if text.strip() and len(text) - len(text.lstrip()) <= indent \
                and not text.lstrip().startswith((")", "]", "}")):
            return index
    return limit


def _windows(lines: list[str], terms: list[str], max_windows: int = 3) -> list[tuple[int, int]]:
    """Return line ranges around the lines that mention the most query terms."""
    if not terms:
        return []
    scored = []
    for number, line in enumerate(lines):
        lowered = line.lower()
        hits = sum(1 for term in terms if term in lowered)
        if hits:
            definition = bool(_DEFINITION.match(line))
            scored.append((hits + (1 if definition else 0), number))
    scored.sort(key=lambda item: (-item[0], item[1]))
    windows: list[tuple[int, int]] = []
    for _, number in scored:
        start = max(0, number - EXCERPT_CONTEXT_LINES)
        end = min(len(lines), number + EXCERPT_CONTEXT_LINES * 2)
        if _DEFINITION.match(lines[number]):
            end = _definition_end(lines, number)
        if any(start <= other_end and end >= other_start for other_start, other_end in windows):
            continue
        windows.append((start, end))
        if len(windows) >= max_windows:
            break
    return sorted(windows)


def excerpt(workspace: Workspace, entry: FileEntry, terms: list[str], max_chars: int) -> Excerpt | None:
    """Return redacted, numbered lines from the file's current contents within max_chars."""
    text = read_text(workspace, entry.path)
    if text is None:
        return None
    changed = False
    try:
        stat = workspace.resolve(entry.path).stat()
        changed = stat.st_size != entry.size or stat.st_mtime_ns != entry.mtime_ns
    except (OSError, ValueError, WorkspaceError):
        pass
    lines = redact_secrets(text).splitlines()
    windows = _windows(lines, terms) or [(0, len(lines))]
    chunks: list[str] = []
    used = 0
    first = last = 0
    for start, end in windows:
        if chunks:
            chunks.append("...")
        for number in range(start, end):
            line = lines[number]
            if len(line) > MAX_EXCERPT_LINE_CHARS:
                line = line[:MAX_EXCERPT_LINE_CHARS] + "..."
            rendered = f"{number + 1}| {line}"
            if used + len(rendered) + 1 > max_chars:
                break
            chunks.append(rendered)
            used += len(rendered) + 1
            first = first or number + 1
            last = number + 1
        if used >= max_chars:
            break
    if lines and not last:
        return None
    return Excerpt(entry.path, "\n".join(chunks), first, last, len(lines), changed)
