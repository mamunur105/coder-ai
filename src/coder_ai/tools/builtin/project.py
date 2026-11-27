"""Read-only project information tools."""

import os
import shutil
import subprocess
from collections import Counter
from typing import Any

from coder_ai.tools.permissions import PermissionLevel
from coder_ai.tools.schema import ToolError, ToolSpec
from coder_ai.tools.workspace import Workspace

MAX_FILES_COUNTED = 5000
MAX_STATUS_ENTRIES = 500
GIT_TIMEOUT_SECONDS = 10.0
PROJECT_MARKERS = {
    "pyproject.toml": "Python", "setup.py": "Python", "requirements.txt": "Python",
    "package.json": "JavaScript/TypeScript", "Cargo.toml": "Rust", "go.mod": "Go",
    "pom.xml": "Java", "build.gradle": "Java/Kotlin", "Gemfile": "Ruby",
    "composer.json": "PHP", "CMakeLists.txt": "C/C++", "Makefile": "Make",
    "Dockerfile": "Docker",
}


def _git_environment() -> dict[str, str]:
    """Return an environment that keeps git read-only and non-interactive."""
    return {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}


class ProjectTools:
    """Handlers for the read-only project information tools."""

    def __init__(self, workspace: Workspace) -> None:
        """Bind the tools to one workspace."""
        self.workspace = workspace

    def get_project_info(self, args: dict[str, Any]) -> dict[str, Any]:
        """Summarize project type, file extensions and git presence."""
        del args
        root = self.workspace.root
        markers = {name: kind for name, kind in PROJECT_MARKERS.items() if (root / name).is_file()}
        extensions: Counter[str] = Counter()
        counted = 0
        for _, _, files in self.workspace.walk(root):
            for name in files:
                counted += 1
                extensions[os.path.splitext(name)[1].lower() or "(none)"] += 1
                if counted >= MAX_FILES_COUNTED:
                    break
            if counted >= MAX_FILES_COUNTED:
                break
        return {
            "name": root.name,
            "project_files": sorted(markers),
            "project_types": sorted(set(markers.values())),
            "files_counted": counted,
            "count_truncated": counted >= MAX_FILES_COUNTED,
            "top_extensions": dict(extensions.most_common(10)),
            "git_repository": (root / ".git").exists(),
        }

    def get_git_status(self, args: dict[str, Any]) -> dict[str, Any]:
        """Run `git status` read-only and return the branch and changed files."""
        del args
        git = shutil.which("git")
        if git is None:
            raise ToolError("git is not installed.")
        command = [git, "-C", str(self.workspace.root), "status", "--porcelain=v1", "--branch",
                   "--", "."]
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=GIT_TIMEOUT_SECONDS,
                                    stdin=subprocess.DEVNULL, env=_git_environment(), check=False)
        except subprocess.TimeoutExpired as error:
            raise ToolError(f"git status timed out after {GIT_TIMEOUT_SECONDS:g}s.") from error
        except OSError as error:
            raise ToolError(f"Could not run git: {error}") from error
        if result.returncode != 0:
            if "not a git repository" in result.stderr.lower():
                return {"git_repository": False}
            raise ToolError(f"git status failed: {result.stderr.strip()[:200]}")

        lines = result.stdout.splitlines()
        branch = lines[0][3:] if lines and lines[0].startswith("## ") else None
        changes = [{"status": line[:2], "path": line[3:]} for line in lines if not line.startswith("## ")]
        return {"git_repository": True, "branch": branch,
                "changes": changes[:MAX_STATUS_ENTRIES],
                "truncated": len(changes) > MAX_STATUS_ENTRIES, "clean": not changes}


def project_tool_specs(workspace: Workspace) -> list[ToolSpec]:
    """Return the read-only project information tool definitions."""
    tools = ProjectTools(workspace)
    read = PermissionLevel.READ_ONLY
    return [
        ToolSpec("get_project_info", "Summarize the project: type, main files and languages.",
                 read, tools.get_project_info, timeout_seconds=20.0),
        ToolSpec("get_git_status", "Show the git branch and changed files (read-only).",
                 read, tools.get_git_status, timeout_seconds=GIT_TIMEOUT_SECONDS + 2),
    ]
