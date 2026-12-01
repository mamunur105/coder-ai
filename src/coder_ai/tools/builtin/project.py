"""Read-only project information tools."""

import os
import shutil
from collections import Counter
from typing import Any

from coder_ai.tools.permissions import PermissionLevel
from coder_ai.tools.safe_git import GIT_TIMEOUT_SECONDS, SafeGit
from coder_ai.tools.schema import ToolSpec
from coder_ai.tools.workspace import Workspace

MAX_FILES_COUNTED = 5000
MAX_STATUS_ENTRIES = 500
PROJECT_MARKERS = {
    "pyproject.toml": "Python", "setup.py": "Python", "requirements.txt": "Python",
    "package.json": "JavaScript/TypeScript", "Cargo.toml": "Rust", "go.mod": "Go",
    "pom.xml": "Java", "build.gradle": "Java/Kotlin", "Gemfile": "Ruby",
    "composer.json": "PHP", "CMakeLists.txt": "C/C++", "Makefile": "Make",
    "Dockerfile": "Docker",
}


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
        """Return the branch and changed files through the hardened Git runner.

        Raises a ToolError (GitError or GitSafetyError) when git is missing, fails, or the
        repository's configuration cannot be trusted; git is then not run at all.
        """
        del args
        status = SafeGit(self.workspace.root, shutil.which("git")).status()
        if status is None:
            return {"git_repository": False}
        changes = status.changes
        return {"git_repository": True, "branch": status.branch,
                "changes": changes[:MAX_STATUS_ENTRIES],
                "truncated": status.truncated or len(changes) > MAX_STATUS_ENTRIES,
                "clean": not changes and not status.truncated}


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
