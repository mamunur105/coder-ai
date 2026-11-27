"""Scan a project folder read-only, reusing metadata for unchanged files."""

import os
import stat
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import PurePosixPath

from coder_ai.context.files import describe_file
from coder_ai.context.ignore import IgnoreRules
from coder_ai.context.index import ProjectIndex, ScanChanges
from coder_ai.context.schema import FileEntry
from coder_ai.tools.workspace import Workspace

# Dependency, generated-output and platform-core folders skipped in addition to
# the workspace's own ignored folders.
CONTEXT_SKIPPED_DIRECTORIES = frozenset({
    "vendor", "bower_components", "coverage", "htmlcov", ".nuxt", ".svelte-kit", ".turbo",
    ".parcel-cache", ".output", ".expo", "Pods", "DerivedData", ".dart_tool", "wp-admin",
    "wp-includes",
})
CONTEXT_SKIPPED_PATHS = frozenset({"wp-content/uploads", "storage/framework", "storage/logs",
                                   "public/build", "public/hot"})


@dataclass(frozen=True)
class ScanLimits:
    """Bounds that keep a scan cheap; hitting one marks the index partial."""

    max_files: int = 5000
    max_depth: int = 12
    max_file_bytes: int = 256 * 1024
    max_total_bytes: int = 16 * 1024 * 1024
    max_seconds: float = 20.0


def _skipped_directory(relative: str, name: str) -> bool:
    """Return True for dependency and generated folders the context never needs."""
    return name in CONTEXT_SKIPPED_DIRECTORIES or relative in CONTEXT_SKIPPED_PATHS


def _join(base: str, name: str) -> str:
    """Join a relative folder and a name with forward slashes."""
    return f"{base}/{name}" if base else name


def scan_project(workspace: Workspace, previous: ProjectIndex | None = None,
                 limits: ScanLimits | None = None,
                 clock: Callable[[], float] = time.monotonic) -> tuple[ProjectIndex, ScanChanges]:
    """Walk the workspace and return a fresh index plus what changed.

    Never follows symlinks, never reads sensitive files, and never writes to the project.
    """
    limits = limits or ScanLimits()
    old = previous.entries if previous is not None else {}
    rules = IgnoreRules()
    entries: dict[str, FileEntry] = {}
    skipped: Counter[str] = Counter()
    limits_hit: list[str] = []
    changes = ScanChanges()
    started = clock()
    read_bytes = 0
    stop = False

    def hit(reason: str) -> None:
        """Record a limit once."""
        if reason not in limits_hit:
            limits_hit.append(reason)

    for folder, directories, files in workspace.walk(workspace.root):
        relative_folder = workspace.relative(folder)
        base = "" if relative_folder == "." else relative_folder
        if ".gitignore" in files:
            rules.add_file(folder / ".gitignore", base)

        depth = len(PurePosixPath(base).parts) if base else 0
        kept = []
        for name in directories:
            relative = _join(base, name)
            if _skipped_directory(relative, name):
                skipped["dependency or generated folders"] += 1
            elif rules.ignored(relative, True):
                skipped["ignored by .gitignore"] += 1
            elif depth + 1 > limits.max_depth:
                hit(f"folder depth limit ({limits.max_depth})")
            else:
                kept.append(name)
        directories[:] = kept

        for name in files:
            relative = _join(base, name)
            path = folder / name
            if rules.ignored(relative, False):
                skipped["ignored by .gitignore"] += 1
                continue
            try:
                info = os.lstat(path)
            except OSError:
                skipped["unreadable"] += 1
                continue
            if stat.S_ISLNK(info.st_mode):
                skipped["symlinks (not followed)"] += 1
                continue
            if not stat.S_ISREG(info.st_mode):
                continue
            if workspace.is_sensitive(path):
                skipped["possible secrets (never read)"] += 1
                continue
            if len(entries) >= limits.max_files:
                hit(f"file limit ({limits.max_files})")
                stop = True
                break
            if clock() - started > limits.max_seconds:
                hit(f"time limit ({limits.max_seconds:g}s)")
                stop = True
                break

            earlier = old.get(relative)
            if earlier is not None and earlier.size == info.st_size \
                    and earlier.mtime_ns == info.st_mtime_ns:
                entries[relative] = earlier
                changes.reused += 1
                continue
            allowed = read_bytes + info.st_size <= limits.max_total_bytes
            entry = describe_file(path, relative, info, allowed, limits.max_file_bytes)
            if entry.skipped == "budget":
                hit(f"content budget ({limits.max_total_bytes // (1024 * 1024)} MiB)")
            elif entry.sha256:
                read_bytes += info.st_size
            entries[relative] = entry
            (changes.modified if earlier is not None else changes.added).append(relative)
        if stop:
            break

    if not stop:
        deleted = sorted(set(old) - set(entries))
        by_hash = {entries[path].sha256: path for path in changes.added if entries[path].sha256}
        for path in deleted:
            new_path = by_hash.pop(old[path].sha256, None) if old[path].sha256 else None
            if new_path is not None:
                changes.renamed.append((path, new_path))
                changes.added.remove(new_path)
            else:
                changes.deleted.append(path)

    index = ProjectIndex(root=str(workspace.root), entries=entries, scanned_at=time.time(),
                         complete=not limits_hit, limits_hit=limits_hit, skipped=dict(skipped))
    return index, changes
