"""File create, replace and edit tools. They run only through the central executor.

Every call needs one approval (ADR-022). Replacing or editing an existing file is
destructive, so the approval dialog asks for typed confirmation. Paths are opened from
the workspace root with O_NOFOLLOW, one component at a time, so a symlink cannot point
the write outside the project (Architecture R-08). The new bytes are written to a
temporary file in the same directory and published with commit_or_abort, which refuses
to publish after the tool's time limit.

Successful writes are recorded as changesets (Phase 4.4). Rollback removes AI-created
files or restores prior bytes; it does not create folders.
"""

from __future__ import annotations

import difflib
import errno
import hashlib
import os
import secrets
import stat
from pathlib import PurePosixPath
from typing import Any

from coder_ai.changesets.record import ChangesetError, record_successful_write
from coder_ai.tools.commit import commit_or_abort
from coder_ai.tools.permissions import PermissionLevel
from coder_ai.tools.schema import ParamSpec, ToolError, ToolSpec
from coder_ai.tools.workspace import SENSITIVE_DIRECTORIES, Workspace, WorkspaceError

MAX_WRITE_CHARS = 65_536
DIFF_PREVIEW_CHARS = 4_000
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)

PATH_PARAM = ParamSpec("path", "string", "File path relative to the project folder.",
                       required=True, max_length=1024)
CONTENT_PARAM = ParamSpec("content", "string", "The full new text of the file, UTF-8.",
                          required=True, max_length=MAX_WRITE_CHARS)
OLD_PARAM = ParamSpec("old_text", "string", "The exact existing text to replace. It must occur once.",
                      required=True, max_length=MAX_WRITE_CHARS)
NEW_PARAM = ParamSpec("new_text", "string", "The text that replaces old_text.",
                      required=True, max_length=MAX_WRITE_CHARS)


class _Parent:
    """A directory fd reached from the workspace root without following symlinks."""

    def __init__(self, fd: int) -> None:
        """Store the open directory fd."""
        self.fd = fd

    def close(self) -> None:
        """Close the directory fd if it is still open."""
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1

    def __enter__(self) -> _Parent:
        """Return the open directory."""
        return self

    def __exit__(self, *exc: object) -> None:
        """Close the directory fd."""
        self.close()


def _display(relative: str) -> str:
    """Return the path the model asked for, shortened for messages."""
    return relative.strip()[:200] or "(empty)"


def _parts(relative: str) -> tuple[str, ...]:
    """Return the slash-separated parts of a relative file path, or raise ToolError."""
    if not isinstance(relative, str) or not relative.strip():
        raise WorkspaceError("Use a file path relative to the project folder.")
    if "\x00" in relative or "\\" in relative or relative.startswith("~"):
        raise WorkspaceError("Use a path relative to the project folder.")
    posix = PurePosixPath(relative)
    if posix.is_absolute():
        raise WorkspaceError("Use a path relative to the project folder.")
    parts = posix.parts
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise WorkspaceError(f"'{_display(relative)}' is outside the project folder.")
    return parts


def _check_names(workspace: Workspace, relative: str, parts: tuple[str, ...]) -> None:
    """Refuse sensitive files and ignored or sensitive parent folders."""
    logical = workspace.root.joinpath(*parts)
    if workspace.is_sensitive(logical):
        raise WorkspaceError(f"'{_display(relative)}' may contain secrets, so it is not written.")
    for part in parts[:-1]:
        if workspace.is_ignored_directory(part) or part.lower() in SENSITIVE_DIRECTORIES:
            raise WorkspaceError(
                f"'{_display(relative)}' is inside a folder CODER AI does not change.")


def _open_parent(workspace: Workspace, relative: str) -> tuple[_Parent, str]:
    """Open the parent directory of relative without following a symlink.

    The returned fd is the directory inode reached from the workspace root. A symlink
    anywhere in the path fails the open instead of being followed.
    """
    if not _NOFOLLOW:
        raise WorkspaceError(
            "Writes are refused on this system because files cannot be opened without "
            "following symlinks.")
    parts = _parts(relative)
    _check_names(workspace, relative, parts)
    flags = os.O_RDONLY | os.O_DIRECTORY | _NOFOLLOW
    try:
        current = os.open(workspace.root, flags)
    except OSError as error:
        raise WorkspaceError(
            f"'{_display(relative)}' cannot be written inside this project.") from error
    try:
        for part in parts[:-1]:
            try:
                nxt = os.open(part, flags, dir_fd=current)
            except OSError as error:
                raise _open_error(relative, error) from error
            os.close(current)
            current = nxt
    except Exception:
        os.close(current)
        raise
    return _Parent(current), parts[-1]


def _open_error(relative: str, error: OSError) -> WorkspaceError:
    """Map an open failure to a message that does not include a symlink target."""
    shown = _display(relative)
    if error.errno == errno.ENOENT:
        return WorkspaceError(
            f"The folder for '{shown}' does not exist. CODER AI does not create folders.")
    if error.errno in (errno.ELOOP, errno.ENOTDIR, errno.EPERM, errno.EACCES):
        return WorkspaceError(
            f"'{shown}' cannot be written: symlinks are not followed, and the path must "
            "be a real folder inside the project.")
    return WorkspaceError(f"'{shown}' cannot be written inside this project.")


def _lstat(parent: _Parent, name: str) -> os.stat_result | None:
    """Return lstat of name in parent, or None if it is absent. Never follow a symlink."""
    try:
        return os.lstat(name, dir_fd=parent.fd)
    except FileNotFoundError:
        return None
    except OSError as error:
        raise WorkspaceError("The path cannot be inspected without following a symlink.") from error


def _read_regular(parent: _Parent, name: str, relative: str) -> tuple[bytes, int]:
    """Return (bytes, permission bits) of a regular file.

    Symlinks, directories and binary files are refused. The permission bits are 0o777
    only, so a later replace does not keep setuid or setgid.
    """
    info = _lstat(parent, name)
    if info is None:
        raise WorkspaceError(f"'{_display(relative)}' does not exist.")
    if stat.S_ISLNK(info.st_mode):
        raise WorkspaceError(f"'{_display(relative)}' is a symlink, so it is not written.")
    if not stat.S_ISREG(info.st_mode):
        raise WorkspaceError(f"'{_display(relative)}' is not a file.")
    if info.st_size > MAX_WRITE_CHARS:
        raise WorkspaceError(
            f"'{_display(relative)}' is larger than {MAX_WRITE_CHARS} characters.")
    try:
        fd = os.open(name, os.O_RDONLY | _NOFOLLOW, dir_fd=parent.fd)
    except OSError as error:
        raise WorkspaceError(
            f"'{_display(relative)}' is a symlink, so it is not written.") from error
    try:
        file_stat = os.fstat(fd)
        if not stat.S_ISREG(file_stat.st_mode):
            raise WorkspaceError(f"'{_display(relative)}' is not a file.")
        chunks: list[bytes] = []
        remaining = MAX_WRITE_CHARS + 1
        while remaining:
            piece = os.read(fd, remaining)
            if not piece:
                break
            chunks.append(piece)
            remaining -= len(piece)
        data = b"".join(chunks)
        mode = stat.S_IMODE(file_stat.st_mode) & 0o777
    finally:
        os.close(fd)
    if b"\x00" in data:
        raise WorkspaceError(f"'{_display(relative)}' is a binary file, so it is not written.")
    if len(data) > MAX_WRITE_CHARS:
        raise WorkspaceError(
            f"'{_display(relative)}' is larger than {MAX_WRITE_CHARS} characters.")
    return data, mode


def _sha256(data: bytes) -> str:
    """Return the hex SHA-256 of data."""
    return hashlib.sha256(data).hexdigest()


def _decode(data: bytes, relative: str) -> str:
    """Return data as UTF-8 text, or raise if it is not text."""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise WorkspaceError(
            f"'{_display(relative)}' is not UTF-8 text, so it is not written.") from error


def _preview(path: str, old: str, new: str, intro: str) -> str:
    """Return a short unified diff for the approval dialog."""
    if old == new:
        return intro + "\nThe file already has these contents."
    diff = "".join(difflib.unified_diff(
        old.splitlines(keepends=True), new.splitlines(keepends=True),
        fromfile=path, tofile=path, n=2))
    if not diff:
        diff = f"(no line difference; {len(old)} characters become {len(new)})\n"
    if len(diff) > DIFF_PREVIEW_CHARS:
        diff = diff[:DIFF_PREVIEW_CHARS] + "\n[... diff truncated; approval covers the full text]"
    return intro + "\n" + diff


def _bind_hash(arguments: dict[str, Any], digest: str) -> None:
    """Record the file hash the approval is bound to. The model cannot supply this."""
    arguments["base_sha256"] = digest


def _expected_hash(arguments: dict[str, Any]) -> str | None:
    """Return the hash bound at approval time, if prepare() stored one."""
    value = arguments.get("base_sha256")
    if value is None:
        return None
    if not isinstance(value, str) or len(value) != 64:
        raise WorkspaceError("The file change no longer matches the approval, so it was not written.")
    return value


def _write_temp(parent: _Parent, data: bytes) -> str:
    """Write data to a new temporary file in parent and return its name."""
    name = f".coder-ai-{secrets.token_hex(8)}.tmp"
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | _NOFOLLOW
    try:
        fd = os.open(name, flags, 0o644, dir_fd=parent.fd)
    except OSError as error:
        raise WorkspaceError("The temporary file could not be created in the project.") from error
    try:
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise WorkspaceError("The file could not be written.")
            view = view[written:]
        os.fsync(fd)
    except Exception:
        os.close(fd)
        _unlink(parent, name)
        raise
    os.close(fd)
    return name


def _unlink(parent: _Parent, name: str) -> None:
    """Remove name if it is still there. Ignore a missing file."""
    try:
        os.unlink(name, dir_fd=parent.fd)
    except FileNotFoundError:
        return
    except OSError as error:
        raise WorkspaceError("A temporary file could not be removed.") from error


def _fsync_dir(parent: _Parent) -> None:
    """Flush the directory entry. Some filesystems refuse this; the rename already happened."""
    try:
        os.fsync(parent.fd)
    except OSError:
        return


def _publish_create(parent: _Parent, temp: str, name: str, relative: str) -> None:
    """Link the temporary file onto name, which must not exist."""
    if _lstat(parent, name) is not None:
        raise WorkspaceError(f"'{_display(relative)}' already exists, so it was not overwritten.")
    try:
        os.link(temp, name, src_dir_fd=parent.fd, dst_dir_fd=parent.fd, follow_symlinks=False)
    except FileExistsError as error:
        raise WorkspaceError(
            f"'{_display(relative)}' already exists, so it was not overwritten.") from error
    _unlink(parent, temp)
    _fsync_dir(parent)


def _publish_replace(parent: _Parent, temp: str, name: str, relative: str,
                     expected: str) -> None:
    """Replace a regular file whose bytes still match expected."""
    current, mode = _read_regular(parent, name, relative)
    if _sha256(current) != expected:
        raise WorkspaceError(
            f"'{_display(relative)}' changed after approval, so it was not written.")
    os.chmod(temp, mode, dir_fd=parent.fd, follow_symlinks=False)
    os.replace(temp, name, src_dir_fd=parent.fd, dst_dir_fd=parent.fd)
    _fsync_dir(parent)


class FileWrites:
    """Handlers for create_file, write_file and edit_file."""

    def __init__(self, workspace: Workspace) -> None:
        """Bind the tools to one workspace."""
        self.workspace = workspace

    def _create_plan(self, arguments: dict[str, Any]) -> str:
        """Refuse a create that would overwrite anything. Return the relative path."""
        relative = arguments["path"]
        parent, name = _open_parent(self.workspace, relative)
        try:
            if _lstat(parent, name) is not None:
                raise WorkspaceError(
                    f"'{_display(relative)}' already exists, so it was not overwritten.")
        finally:
            parent.close()
        return relative

    def prepare_create(self, arguments: dict[str, Any]) -> None:
        """Reject a create whose path is illegal or already exists. Do not write."""
        self._create_plan(arguments)

    def describe_create(self, arguments: dict[str, Any]) -> tuple[str, str, str]:
        """Describe a new file for the approval dialog."""
        relative = self._create_plan(arguments)
        content = arguments["content"]
        shown = content if len(content) <= 2_000 else content[:2_000] + "\n[... truncated]"
        impact = (f"Creates a new file ({len(content)} characters). "
                  f"An existing file is never overwritten.\n{shown}")
        return "Create a new file", relative, impact

    def create_file(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """Create one new text file. Fail if the name exists at publish time."""
        relative = arguments["path"]
        data = arguments["content"].encode("utf-8")
        parent, name = _open_parent(self.workspace, relative)
        temp: str | None = None
        try:
            if _lstat(parent, name) is not None:
                raise WorkspaceError(
                    f"'{_display(relative)}' already exists, so it was not overwritten.")
            temp = _write_temp(parent, data)

            def publish() -> None:
                """Publish the new name only if it is still absent."""
                assert temp is not None
                _publish_create(parent, temp, name, relative)

            commit_or_abort(publish)
            temp = None
        finally:
            if temp is not None:
                _unlink(parent, temp)
            parent.close()
        try:
            record_successful_write(
                self.workspace.root, tool="create_file", relative_path=relative,
                before=None, after=data, mode=0o644)
        except ChangesetError as error:
            raise WorkspaceError(str(error)) from error
        return {"path": "/".join(_parts(relative)), "bytes_written": len(data), "created": True}

    def _replace_plan(self, arguments: dict[str, Any]) -> tuple[str, str, str]:
        """Return (relative, current text, digest) for a full-file replace."""
        relative = arguments["path"]
        parent, name = _open_parent(self.workspace, relative)
        try:
            current, _mode = _read_regular(parent, name, relative)
        finally:
            parent.close()
        text = _decode(current, relative)
        digest = _sha256(current)
        expected = _expected_hash(arguments)
        if expected is not None and expected != digest:
            raise WorkspaceError(
                f"'{_display(relative)}' changed after approval, so it was not written.")
        return relative, text, digest

    def prepare_replace(self, arguments: dict[str, Any]) -> None:
        """Bind the approval to the file's current bytes. Do not write."""
        _relative, text, digest = self._replace_plan(arguments)
        if text == arguments["content"]:
            raise WorkspaceError("The file already has these contents, so it was not changed.")
        _bind_hash(arguments, digest)

    def describe_replace(self, arguments: dict[str, Any]) -> tuple[str, str, str]:
        """Show a diff of the whole-file replacement."""
        relative, text, _digest = self._replace_plan(arguments)
        impact = _preview(relative, text, arguments["content"],
                          "Replaces the whole file. This discards the current contents.")
        return "Replace the whole file", relative, impact

    def write_file(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """Replace one existing text file, only if its bytes still match the approval."""
        relative = arguments["path"]
        expected = _expected_hash(arguments)
        if expected is None:
            raise WorkspaceError("The file change was not bound to its current contents.")
        data = arguments["content"].encode("utf-8")
        parent, name = _open_parent(self.workspace, relative)
        temp: str | None = None
        try:
            before_bytes, mode = _read_regular(parent, name, relative)
            if _sha256(before_bytes) != expected:
                raise WorkspaceError(
                    f"'{_display(relative)}' changed after approval, so it was not written.")
            temp = _write_temp(parent, data)

            def publish() -> None:
                """Replace the file only while it still matches the approved hash."""
                assert temp is not None
                _publish_replace(parent, temp, name, relative, expected)

            commit_or_abort(publish)
            temp = None
        finally:
            if temp is not None:
                _unlink(parent, temp)
            parent.close()
        try:
            record_successful_write(
                self.workspace.root, tool="write_file", relative_path=relative,
                before=before_bytes, after=data, mode=mode)
        except ChangesetError as error:
            raise WorkspaceError(str(error)) from error
        return {"path": "/".join(_parts(relative)), "bytes_written": len(data), "created": False}

    def _edit_plan(self, arguments: dict[str, Any]) -> tuple[str, str, str, str]:
        """Return (relative, current, updated, digest) for a single exact replacement."""
        relative = arguments["path"]
        old, new = arguments["old_text"], arguments["new_text"]
        if old == "":
            raise WorkspaceError("old_text must not be empty.")
        if old == new:
            raise WorkspaceError("The edit does not change the file, so it was not written.")
        parent, name = _open_parent(self.workspace, relative)
        try:
            current, _mode = _read_regular(parent, name, relative)
        finally:
            parent.close()
        text = _decode(current, relative)
        count = text.count(old)
        if count == 0:
            raise WorkspaceError(f"'{_display(relative)}' does not contain that text.")
        if count != 1:
            raise WorkspaceError(
                f"'{_display(relative)}' contains that text {count} times. "
                "The edit must match exactly once, so it was not written.")
        updated = text.replace(old, new, 1)
        if len(updated) > MAX_WRITE_CHARS:
            raise WorkspaceError(
                f"The edited file would be larger than {MAX_WRITE_CHARS} characters.")
        digest = _sha256(current)
        expected = _expected_hash(arguments)
        if expected is not None and expected != digest:
            raise WorkspaceError(
                f"'{_display(relative)}' changed after approval, so it was not written.")
        return relative, text, updated, digest

    def prepare_edit(self, arguments: dict[str, Any]) -> None:
        """Bind the approval to the file's current bytes. Do not write."""
        _relative, _text, _updated, digest = self._edit_plan(arguments)
        _bind_hash(arguments, digest)

    def describe_edit(self, arguments: dict[str, Any]) -> tuple[str, str, str]:
        """Show a diff of the single replacement."""
        relative, text, updated, _digest = self._edit_plan(arguments)
        impact = _preview(relative, text, updated,
                          "Edits the file by replacing one exact occurrence.")
        return "Edit the file", relative, impact

    def edit_file(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """Replace one exact occurrence, only if the file's bytes still match the approval."""
        relative, _text, updated, _digest = self._edit_plan(arguments)
        expected = _expected_hash(arguments)
        if expected is None:
            raise WorkspaceError("The file change was not bound to its current contents.")
        data = updated.encode("utf-8")
        parent, name = _open_parent(self.workspace, relative)
        temp: str | None = None
        try:
            before_bytes, mode = _read_regular(parent, name, relative)
            if _sha256(before_bytes) != expected:
                raise WorkspaceError(
                    f"'{_display(relative)}' changed after approval, so it was not written.")
            temp = _write_temp(parent, data)

            def publish() -> None:
                """Publish the edit only while the file still matches the approved hash."""
                assert temp is not None
                _publish_replace(parent, temp, name, relative, expected)

            commit_or_abort(publish)
            temp = None
        finally:
            if temp is not None:
                _unlink(parent, temp)
            parent.close()
        try:
            record_successful_write(
                self.workspace.root, tool="edit_file", relative_path=relative,
                before=before_bytes, after=data, mode=mode)
        except ChangesetError as error:
            raise WorkspaceError(str(error)) from error
        return {"path": "/".join(_parts(relative)), "bytes_written": len(data), "created": False}


def write_tool_specs(workspace: Workspace) -> list[ToolSpec]:
    """Return the file-writing tool definitions for this workspace."""
    tools = FileWrites(workspace)
    write = PermissionLevel.WRITE_REQUIRES_APPROVAL
    return [
        ToolSpec(
            "create_file",
            "Create a new text file in the project. Fails if the file already exists. "
            "Needs approval. Does not overwrite, delete or create folders.",
            write, tools.create_file, (PATH_PARAM, CONTENT_PARAM),
            describe=tools.describe_create, prepare=tools.prepare_create),
        ToolSpec(
            "write_file",
            "Replace the entire contents of an existing text file. Needs approval and "
            "typed confirmation. Refuses if the file changed since the approval was prepared.",
            write, tools.write_file, (PATH_PARAM, CONTENT_PARAM), destructive=True,
            describe=tools.describe_replace, prepare=tools.prepare_replace),
        ToolSpec(
            "edit_file",
            "Replace one exact occurrence of text in an existing text file. Needs approval "
            "and typed confirmation. Refuses if the text is missing, repeated, or the file changed.",
            write, tools.edit_file, (PATH_PARAM, OLD_PARAM, NEW_PARAM), destructive=True,
            describe=tools.describe_edit, prepare=tools.prepare_edit),
    ]
