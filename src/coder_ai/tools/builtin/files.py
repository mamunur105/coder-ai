"""Read-only file tools confined to the project workspace."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from coder_ai.tools.permissions import PermissionLevel
from coder_ai.tools.schema import ParamSpec, ToolError, ToolSpec
from coder_ai.tools.workspace import Workspace

MAX_READ_BYTES = 1024 * 1024
MAX_SEARCH_FILE_BYTES = 1024 * 1024
MAX_FILES_SCANNED = 5000
MAX_LINE_CHARS = 200
BINARY_SNIFF_BYTES = 8192

PATH_PARAM = ParamSpec("path", "string", "Path relative to the project folder.",
                       default=".", max_length=1024)


def _is_binary(path: Path) -> bool:
    """Return True if the start of the file contains a NUL byte."""
    with path.open("rb") as handle:
        return b"\x00" in handle.read(BINARY_SNIFF_BYTES)


def _entry_type(path: Path) -> str:
    """Return symlink, directory, file or other without following symlinks."""
    if path.is_symlink():
        return "symlink"
    if path.is_dir():
        return "directory"
    return "file" if path.is_file() else "other"


class FileTools:
    """Handlers for the read-only file tools."""

    def __init__(self, workspace: Workspace) -> None:
        """Bind the tools to one workspace."""
        self.workspace = workspace

    def _readable_file(self, relative: str) -> Path:
        """Return a regular, non-sensitive text file inside the workspace."""
        path = self.workspace.resolve(relative)
        if not path.is_file():
            raise ToolError(f"'{relative}' is not a file.")
        if self.workspace.is_sensitive(path):
            raise ToolError(f"'{relative}' may contain secrets, so it is not read.")
        if path.stat().st_size > MAX_READ_BYTES:
            raise ToolError(f"'{relative}' is larger than {MAX_READ_BYTES // 1024} KiB.")
        if _is_binary(path):
            raise ToolError(f"'{relative}' is a binary file.")
        return path

    def list_files(self, args: dict[str, Any]) -> dict[str, Any]:
        """List one folder's entries without following symlinks."""
        folder = self.workspace.resolve(args["path"])
        if not folder.is_dir():
            raise ToolError(f"'{args['path']}' is not a folder.")
        entries = []
        children = sorted(folder.iterdir(), key=lambda child: child.name.lower())
        for child in children[: args["max_entries"]]:
            kind = _entry_type(child)
            entry: dict[str, Any] = {"path": self.workspace.relative(folder / child.name), "type": kind}
            if kind == "file":
                entry["size"] = child.stat().st_size
            if kind == "directory" and self.workspace.is_ignored_directory(child.name):
                entry["ignored"] = True
            if kind == "symlink":
                entry["points_inside_project"] = self.workspace.is_inside(child)
            if self.workspace.is_sensitive(folder / child.name):
                entry["sensitive"] = True
            entries.append(entry)
        return {"path": self.workspace.relative(folder), "entries": entries,
                "truncated": len(children) > args["max_entries"]}

    def read_file(self, args: dict[str, Any]) -> dict[str, Any]:
        """Return a range of lines from one text file."""
        path = self._readable_file(args["path"])
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        start = args["start_line"]
        selected = lines[start - 1: start - 1 + args["max_lines"]]
        return {"path": self.workspace.relative(path), "start_line": start,
                "end_line": start + len(selected) - 1 if selected else start - 1,
                "total_lines": len(lines), "content": "\n".join(selected)}

    def search_files(self, args: dict[str, Any]) -> dict[str, Any]:
        """Find lines containing plain text (not a regex) in project files."""
        query = args["query"] if args["case_sensitive"] else args["query"].lower()
        start = self.workspace.resolve(args["path"])
        if not start.is_dir():
            raise ToolError(f"'{args['path']}' is not a folder.")
        matches: list[dict[str, Any]] = []
        scanned = skipped = 0
        for folder, _, files in self.workspace.walk(start):
            for name in files:
                path = folder / name
                if scanned >= MAX_FILES_SCANNED or len(matches) >= args["max_results"]:
                    return {"matches": matches, "files_scanned": scanned,
                            "files_skipped": skipped, "truncated": True}
                if (path.is_symlink() or self.workspace.is_sensitive(path)
                        or path.stat().st_size > MAX_SEARCH_FILE_BYTES or _is_binary(path)):
                    skipped += 1
                    continue
                scanned += 1
                text = path.read_text(encoding="utf-8", errors="replace")
                for number, line in enumerate(text.splitlines(), start=1):
                    haystack = line if args["case_sensitive"] else line.lower()
                    if query in haystack:
                        matches.append({"path": self.workspace.relative(path), "line": number,
                                        "text": line.strip()[:MAX_LINE_CHARS]})
                        if len(matches) >= args["max_results"]:
                            break
        return {"matches": matches, "files_scanned": scanned, "files_skipped": skipped,
                "truncated": False}

    def get_project_structure(self, args: dict[str, Any]) -> dict[str, Any]:
        """Return a depth-limited tree of folders and files."""
        start = self.workspace.resolve(args["path"])
        if not start.is_dir():
            raise ToolError(f"'{args['path']}' is not a folder.")
        items: list[str] = []
        for folder, directories, files in self.workspace.walk(start, args["max_depth"]):
            # walk() still enters the deepest listed folders; their contents are excluded.
            if len(folder.relative_to(start).parts) >= args["max_depth"]:
                continue
            for name in directories:
                items.append(self.workspace.relative(folder / name) + "/")
            for name in files:
                items.append(self.workspace.relative(folder / name))
            if len(items) >= args["max_entries"]:
                return {"root": self.workspace.relative(start), "items": items[: args["max_entries"]],
                        "truncated": True}
        return {"root": self.workspace.relative(start), "items": items, "truncated": False}

    def get_file_metadata(self, args: dict[str, Any]) -> dict[str, Any]:
        """Return size, type and modification time without reading content."""
        path = self.workspace.resolve(args["path"])
        if not path.exists():
            raise ToolError(f"'{args['path']}' does not exist.")
        stat = path.stat()
        data: dict[str, Any] = {
            "path": self.workspace.relative(path), "type": _entry_type(path),
            "size": stat.st_size,
            "modified": datetime.fromtimestamp(stat.st_mtime, UTC).replace(microsecond=0).isoformat(),
            "sensitive": self.workspace.is_sensitive(path),
        }
        if path.is_file() and not data["sensitive"]:
            data["binary"] = _is_binary(path)
        return data


def file_tool_specs(workspace: Workspace) -> list[ToolSpec]:
    """Return the read-only file tool definitions."""
    tools = FileTools(workspace)
    read = PermissionLevel.READ_ONLY
    return [
        ToolSpec("list_files", "List the files and folders directly inside a project folder.",
                 read, tools.list_files, (
                     PATH_PARAM,
                     ParamSpec("max_entries", "integer", "Maximum entries to return.",
                               default=200, minimum=1, maximum=500),
                 )),
        ToolSpec("read_file", "Read lines from a text file in the project. Secret files are refused.",
                 read, tools.read_file, (
                     ParamSpec("path", "string", "File path relative to the project folder.",
                               required=True, max_length=1024),
                     ParamSpec("start_line", "integer", "First line to read (1-based).",
                               default=1, minimum=1),
                     ParamSpec("max_lines", "integer", "Maximum number of lines to return.",
                               default=400, minimum=1, maximum=2000),
                 ), max_output_chars=60_000),
        ToolSpec("search_files", "Search project text files for lines containing plain text.",
                 read, tools.search_files, (
                     ParamSpec("query", "string", "Text to look for (not a regular expression).",
                               required=True, max_length=200),
                     PATH_PARAM,
                     ParamSpec("case_sensitive", "boolean", "Match letter case exactly.",
                               default=False),
                     ParamSpec("max_results", "integer", "Maximum matches to return.",
                               default=100, minimum=1, maximum=200),
                 ), timeout_seconds=20.0),
        ToolSpec("get_project_structure", "Show the project's folders and files as a tree.",
                 read, tools.get_project_structure, (
                     PATH_PARAM,
                     ParamSpec("max_depth", "integer", "How many folder levels to include.",
                               default=3, minimum=1, maximum=6),
                     ParamSpec("max_entries", "integer", "Maximum entries to return.",
                               default=300, minimum=1, maximum=1000),
                 )),
        ToolSpec("get_file_metadata", "Get a file's size, type and modification time.",
                 read, tools.get_file_metadata, (
                     ParamSpec("path", "string", "Path relative to the project folder.",
                               required=True, max_length=1024),
                 )),
    ]
