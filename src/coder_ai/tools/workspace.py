"""The project workspace boundary: path validation, ignored and sensitive files."""

import fnmatch
import os
from collections.abc import Iterator
from pathlib import Path, PurePosixPath

from coder_ai.tools.schema import ToolError

# Directories that are skipped while walking: tooling output and dependencies.
IGNORED_DIRECTORIES = frozenset({
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".mypy_cache", ".pytest_cache",
    ".ruff_cache", ".tox", ".nox", ".venv", "venv", "env", ".idea", ".vscode", "dist",
    "build", ".next", ".cache", "target", ".gradle", ".terraform",
})
IGNORED_DIRECTORY_PATTERNS = (".venv*", "*.egg-info")
# Files and directories whose contents are never read by default.
SENSITIVE_NAME_PATTERNS = (
    ".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "*.keystore", "*.jks",
    "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*", ".netrc", ".npmrc", ".pypirc",
    ".htpasswd", "credentials", "credentials.*", "secrets", "secrets.*", "*.secret",
    ".git-credentials", "*.kdbx", "*.tfstate", "*.tfstate.*",
    "wp-config.php", "auth.json", ".pgpass", ".my.cnf", "*.ppk",
)
SENSITIVE_DIRECTORIES = frozenset({".ssh", ".aws", ".gnupg", ".kube", ".docker", ".git"})


class WorkspaceError(ToolError):
    """Raised when a path or workspace is not allowed."""


def _matches(name: str, patterns: tuple[str, ...]) -> bool:
    """Return True if a file name matches any pattern, case-insensitively."""
    lowered = name.lower()
    return any(fnmatch.fnmatchcase(lowered, pattern) for pattern in patterns)


class Workspace:
    """A project folder that tools may read inside, and nowhere else."""

    def __init__(self, root: Path) -> None:
        """Resolve and check the workspace root."""
        resolved = root.expanduser().resolve()
        if not resolved.is_dir():
            raise WorkspaceError(f"{root} is not a folder.")
        if resolved == Path(resolved.anchor) or resolved == Path.home().resolve():
            raise WorkspaceError(
                f"{resolved} is too broad to use as a project. Start CODER AI from a "
                "project folder instead.")
        self.root = resolved

    def resolve(self, relative: str) -> Path:
        """Return a real path inside the workspace, rejecting anything outside."""
        if not relative.strip():
            relative = "."
        if relative.startswith("~") or Path(relative).is_absolute() or PurePosixPath(relative).is_absolute():
            raise WorkspaceError("Use a path relative to the project folder.")
        candidate = (self.root / relative).resolve()
        if candidate != self.root and not candidate.is_relative_to(self.root):
            raise WorkspaceError(f"'{relative}' is outside the project folder.")
        return candidate

    def relative(self, path: Path) -> str:
        """Return a path relative to the workspace root, using forward slashes."""
        return path.relative_to(self.root).as_posix() or "."

    def is_sensitive(self, path: Path) -> bool:
        """Return True for secret-looking files or anything in a sensitive folder."""
        try:
            parts = path.relative_to(self.root).parts
        except ValueError:
            return True
        if any(part.lower() in SENSITIVE_DIRECTORIES for part in parts[:-1]):
            return True
        return bool(parts) and (_matches(parts[-1], SENSITIVE_NAME_PATTERNS)
                                or parts[-1].lower() in SENSITIVE_DIRECTORIES)

    @staticmethod
    def is_ignored_directory(name: str) -> bool:
        """Return True for folders that tools skip while walking."""
        return name in IGNORED_DIRECTORIES or _matches(name, IGNORED_DIRECTORY_PATTERNS)

    def is_inside(self, path: Path) -> bool:
        """Return True if the path's real location is inside the workspace."""
        try:
            real = path.resolve()
        except OSError:
            return False
        return real == self.root or real.is_relative_to(self.root)

    def walk(self, start: Path, max_depth: int | None = None) -> Iterator[tuple[Path, list[str], list[str]]]:
        """Walk folders without following symlinks or entering ignored folders."""
        base_depth = len(start.relative_to(self.root).parts)
        for folder, directories, files in os.walk(start, followlinks=False):
            current = Path(folder)
            depth = len(current.relative_to(self.root).parts) - base_depth
            directories[:] = sorted(
                name for name in directories
                if not self.is_ignored_directory(name)
                and name.lower() not in SENSITIVE_DIRECTORIES
                and not (current / name).is_symlink()
                and (max_depth is None or depth < max_depth))
            yield current, directories, sorted(files)
