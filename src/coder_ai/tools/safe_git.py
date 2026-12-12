"""Run fixed, read-only Git operations safely, even inside a hostile repository.

A repository's own configuration is untrusted: it can name programs for Git to run
(fsmonitor, filter drivers, hooks, pagers) or pull in other configuration files. This
module therefore:

1. finds the repository itself, without running Git, and refuses symlinked or
   foreign-owned repository folders;
2. reads the repository's configuration files without running Git and refuses
   configuration that could run programs or load other files (filter drivers and
   includes), failing closed on anything it cannot parse;
3. runs Git with a minimal environment (no inherited GIT_* variables), global and
   system configuration disabled, the repository passed explicitly through GIT_DIR and
   GIT_WORK_TREE, and command-line overrides that switch off fsmonitor, hooks, pagers
   and submodule recursion;
4. bounds the process: no shell, a deadline, output limits and a kill of the whole
   process group, including when a detached child keeps the output pipes open.
"""

import os
import re
import selectors
import signal
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from coder_ai.tools.schema import ToolError

GIT_TIMEOUT_SECONDS = 10.0
MAX_STDOUT_BYTES = 4 * 1024 * 1024
MAX_STDERR_BYTES = 64 * 1024
MAX_CONFIG_BYTES = 1024 * 1024
MAX_GITDIR_FILE_BYTES = 4096
KILL_WAIT_SECONDS = 2.0
READ_CHUNK_BYTES = 65536

# Configuration sections that can make Git run programs (filter drivers) or load other
# configuration files (include, includeIf). Repositories that use them are refused.
REFUSED_SECTIONS = frozenset({"filter", "include", "includeif"})

# Applied to every Git call, whatever the repository's configuration says.
SAFE_CONFIG_OVERRIDES = (
    "core.fsmonitor=false",
    f"core.hooksPath={os.devnull}",
    "core.pager=cat",
    "submodule.recurse=false",
    "protocol.allow=never",
    "color.ui=false",
)

# Folders searched for programs Git itself may start; the folder holding git is added.
BASE_PATH = ("/usr/bin", "/bin") if os.name == "posix" else ()

_SECTION_NAME = re.compile(r"^[A-Za-z0-9.-]+$")
_KEY_NAME = re.compile(r"[A-Za-z][A-Za-z0-9-]*")
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_SPACES = " \t\r\v\f"


class GitError(ToolError):
    """Git could not be run, or did not finish properly."""


class GitSafetyError(GitError):
    """Git was not run because the repository or the environment could not be trusted."""


@dataclass(frozen=True)
class GitRepository:
    """Where a repository's work tree, Git folder and shared Git folder are."""

    work_tree: Path
    git_dir: Path
    common_dir: Path


@dataclass(frozen=True)
class GitOutput:
    """What a bounded Git process produced."""

    returncode: int | None
    stdout: bytes
    stderr: bytes
    truncated: bool


@dataclass(frozen=True)
class GitStatus:
    """The branch line and changed paths reported by `git status`."""

    branch: str | None
    changes: list[dict[str, str]]
    truncated: bool


def clean_message(text: str, limit: int = 200) -> str:
    """Return text without control characters, shortened for an error message."""
    return _CONTROL_CHARS.sub("", text).strip()[:limit]


# Repository discovery -------------------------------------------------------


def _device(path: Path) -> int | None:
    """Return the device a path is on, or None if it cannot be checked."""
    try:
        return os.stat(path).st_dev
    except OSError:
        return None


def find_repository(start: Path) -> GitRepository | None:
    """Return the repository Git would use for start, found without running Git.

    Like Git, the search walks up from start and stops at a filesystem boundary. Only
    a `.git` entry counts: a folder that merely looks like a bare repository is not used.
    """
    current = start
    device = _device(start)
    while True:
        dot_git = current / ".git"
        if os.path.lexists(dot_git):
            return _repository_at(current, dot_git)
        parent = current.parent
        if parent == current or _device(parent) != device:
            return None
        current = parent


def _read_small(path: Path, limit: int) -> str:
    """Return a small text file, refusing anything larger than limit bytes."""
    try:
        with open(path, "rb") as handle:
            data = handle.read(limit + 1)
    except OSError as error:
        raise GitSafetyError(f"Git status was not read: {path.name} could not be read "
                             f"({error.strerror or error}).") from error
    if len(data) > limit:
        raise GitSafetyError(f"Git status was not read: {path.name} is unexpectedly large.")
    return data.decode("utf-8", "surrogateescape")


def _linked_folder(base: Path, value: str, what: str) -> Path:
    """Resolve a path written inside a Git file and require an existing folder."""
    value = value.strip()
    if not value or "\n" in value or "\x00" in value:
        raise GitSafetyError(f"Git status was not read: the {what} reference is malformed.")
    target = (base / value).resolve()
    if not target.is_dir():
        raise GitSafetyError(f"Git status was not read: the {what} reference does not point "
                             "to a folder.")
    return target


def _repository_at(work_tree: Path, dot_git: Path) -> GitRepository:
    """Describe the repository whose `.git` entry is dot_git, refusing unsafe layouts."""
    if dot_git.is_symlink():
        raise GitSafetyError("Git status was not read: .git is a symbolic link.")
    if dot_git.is_dir():
        git_dir = dot_git.resolve()
    elif dot_git.is_file():
        text = _read_small(dot_git, MAX_GITDIR_FILE_BYTES).rstrip("\r\n")
        if not text.startswith("gitdir:"):
            raise GitSafetyError("Git status was not read: the .git file is malformed.")
        git_dir = _linked_folder(work_tree, text[len("gitdir:"):], ".git file")
    else:
        raise GitSafetyError("Git status was not read: .git is neither a folder nor a file.")
    common_dir = git_dir
    commondir_file = git_dir / "commondir"
    if commondir_file.is_file():
        common_dir = _linked_folder(git_dir, _read_small(commondir_file, MAX_GITDIR_FILE_BYTES),
                                    "commondir")
    repository = GitRepository(work_tree.resolve(), git_dir, common_dir)
    _check_owner(repository)
    return repository


def _check_owner(repository: GitRepository) -> None:
    """Refuse repositories owned by another user, as Git's own safety check does."""
    if not hasattr(os, "geteuid"):
        return
    me = os.geteuid()
    for path in {repository.work_tree, repository.git_dir, repository.common_dir}:
        try:
            owner = os.stat(path).st_uid
        except OSError as error:
            raise GitSafetyError(f"Git status was not read: the repository could not be "
                                 f"checked ({error.strerror or error}).") from error
        if owner != me:
            raise GitSafetyError("Git status was not read: the repository is owned by another "
                                 "user.")


# Configuration inspection (no Git is run) ---------------------------------------


def config_files(repository: GitRepository) -> list[Path]:
    """Return the repository-level configuration files Git would read."""
    candidates = [repository.common_dir / "config", repository.common_dir / "config.worktree",
                  repository.git_dir / "config.worktree"]
    found: list[Path] = []
    for path in candidates:
        if path not in found and os.path.lexists(path):
            found.append(path)
    return found


def _header_end(line: str, number: int) -> int:
    """Return the index of the `]` closing a section header that starts the line."""
    quoted = False
    index = 1
    while index < len(line):
        char = line[index]
        if quoted and char == "\\":
            index += 2
            continue
        if char == '"':
            quoted = not quoted
        elif char == "]" and not quoted:
            return index
        index += 1
    raise _unreadable(number)


def _section_name(header: str, number: int) -> str:
    """Return the lower-case section name from the text inside `[...]`."""
    name = header.split('"', 1)[0].strip(_SPACES)
    if '"' in header and not header.rstrip(_SPACES).endswith('"'):
        raise _unreadable(number)
    if not _SECTION_NAME.match(name):
        raise _unreadable(number)
    # The legacy form [section.subsection] names the section before the first dot.
    return name.split(".", 1)[0].lower()


def _value_continues(text: str, quoted: bool, number: int) -> tuple[bool, bool]:
    """Scan a value; return (continues on the next line, still inside quotes)."""
    index = 0
    while index < len(text):
        char = text[index]
        if char == "\\":
            if index == len(text) - 1:
                return True, quoted
            if text[index + 1] not in 'ntb"\\':
                raise _unreadable(number)
            index += 2
            continue
        if char == '"':
            quoted = not quoted
        elif char in "#;" and not quoted:
            break
        index += 1
    if quoted:
        raise _unreadable(number)
    return False, False


def _unreadable(number: int) -> GitSafetyError:
    """Return the error for configuration that cannot be checked safely."""
    return GitSafetyError(f"Git status was not read: the repository configuration (line "
                          f"{number}) could not be checked safely.")


def config_sections(text: str) -> set[str]:
    """Return the lower-case section names in Git configuration text.

    Anything this conservative parser cannot read raises GitSafetyError, so a
    configuration it does not understand is never trusted.
    """
    sections: set[str] = set()
    continuing, quoted = False, False
    has_section = False
    for number, raw in enumerate(text.removeprefix("﻿").split("\n"), start=1):
        if continuing:
            continuing, quoted = _value_continues(raw.rstrip("\r"), quoted, number)
            continue
        line = raw.strip(_SPACES)
        if line.startswith("["):
            end = _header_end(line, number)
            sections.add(_section_name(line[1:end], number))
            has_section = True
            line = line[end + 1:].strip(_SPACES)
        if not line or line[0] in "#;":
            continue
        key = _KEY_NAME.match(line)
        if key is None or not has_section:
            raise _unreadable(number)
        rest = line[key.end():].lstrip(_SPACES)
        if not rest or rest[0] in "#;":
            continue
        if rest[0] != "=":
            raise _unreadable(number)
        continuing, quoted = _value_continues(rest[1:], False, number)
    if continuing:
        raise _unreadable(number)
    return sections


def check_configuration(repository: GitRepository) -> None:
    """Refuse a repository whose configuration could run programs or load other files."""
    refused: set[str] = set()
    for path in config_files(repository):
        if path.is_symlink() or not path.is_file():
            raise GitSafetyError(f"Git status was not read: {path.name} is not a regular file.")
        refused |= config_sections(_read_small(path, MAX_CONFIG_BYTES)) & REFUSED_SECTIONS
    if refused:
        names = ", ".join(f"[{name}]" for name in sorted(refused))
        raise GitSafetyError(
            f"Git status was not read: the repository configuration uses {names}, which can "
            "make Git run other programs or load other configuration files. CODER AI does not "
            "run Git in such repositories; everything else still works.")


# Executable and environment --------------------------------------------------


def checked_git(executable: str | None, workspace_root: Path) -> str:
    """Return git's absolute path, refusing a missing git or one inside the project."""
    if not executable:
        raise GitError("git is not installed.")
    real = Path(os.path.realpath(executable))
    if real == workspace_root or real.is_relative_to(workspace_root):
        raise GitSafetyError("Git status was not read: the git found on PATH is inside the "
                             "project folder.")
    return os.path.abspath(executable)


def git_environment(repository: GitRepository, git: str, home: str) -> dict[str, str]:
    """Return the complete environment for Git: nothing else is inherited."""
    folders = [os.path.dirname(git), *BASE_PATH]
    path = os.pathsep.join(dict.fromkeys(folder for folder in folders if folder))
    env = {
        "PATH": path,
        "HOME": home,
        "LC_ALL": "C",
        "LANG": "C",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_ATTR_NOSYSTEM": "1",
        "GIT_DIR": str(repository.git_dir),
        "GIT_WORK_TREE": str(repository.work_tree),
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_PAGER": "cat",
    }
    if os.name == "nt" and "SYSTEMROOT" in os.environ:
        env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
    return env


def git_command(git: str, *arguments: str) -> list[str]:
    """Return a Git argument list with the safety overrides in front of the subcommand."""
    overrides = [item for setting in SAFE_CONFIG_OVERRIDES for item in ("-c", setting)]
    return [git, "--no-pager", "--no-optional-locks", *overrides, *arguments]


# Bounded process -------------------------------------------------------------


def _stop_process_group(process: subprocess.Popen) -> None:
    """Kill the process and its whole group, then collect its exit status.

    The leader is never reaped before this point, so its process group ID cannot have
    been reused by an unrelated process.
    """
    if os.name == "posix":
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    else:
        try:
            process.kill()
        except OSError:
            pass
    try:
        process.wait(timeout=KILL_WAIT_SECONDS)
    except subprocess.TimeoutExpired:
        pass


def run_bounded(argv: list[str], cwd: Path, env: dict[str, str], timeout: float,
                max_stdout: int = MAX_STDOUT_BYTES,
                max_stderr: int = MAX_STDERR_BYTES) -> GitOutput:
    """Run argv without a shell and return its output, within a deadline and size limits.

    Reading stops when both pipes close, when the deadline passes (for example because a
    detached child keeps a pipe open) or when stdout exceeds max_stdout. The whole process
    group is killed in every case.
    """
    options: dict = {"cwd": str(cwd), "env": env, "stdin": subprocess.DEVNULL,
                     "stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "shell": False,
                     "close_fds": True}
    if os.name == "posix":
        options["start_new_session"] = True
    else:
        options["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    try:
        process = subprocess.Popen(argv, **options)
    except OSError as error:
        raise GitError(f"Could not run git: {error.strerror or error}") from error

    out_fd, err_fd = process.stdout.fileno(), process.stderr.fileno()
    buffers = {out_fd: bytearray(), err_fd: bytearray()}
    limits = {out_fd: max_stdout, err_fd: max_stderr}
    deadline = time.monotonic() + timeout
    timed_out = truncated = False
    selector = selectors.DefaultSelector()
    try:
        for stream in (process.stdout, process.stderr):
            selector.register(stream, selectors.EVENT_READ)
        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                break
            for key, _ in selector.select(min(remaining, 0.25)):
                chunk = os.read(key.fd, READ_CHUNK_BYTES)
                if not chunk:
                    selector.unregister(key.fileobj)
                    continue
                buffer = buffers[key.fd]
                room = limits[key.fd] - len(buffer)
                buffer += chunk[:max(room, 0)]
                if len(chunk) > room and key.fd == out_fd:
                    truncated = True
            if truncated:
                break
    finally:
        selector.close()
        _stop_process_group(process)
        process.stdout.close()
        process.stderr.close()
    if timed_out:
        raise GitError(f"git did not finish within {timeout:g}s and was stopped.")
    return GitOutput(process.returncode, bytes(buffers[out_fd]), bytes(buffers[err_fd]), truncated)


# Operations ------------------------------------------------------------------


def parse_status(stdout: bytes, truncated: bool) -> GitStatus:
    """Parse `git status --porcelain=v1 -z --branch` output."""
    entries = stdout.split(b"\x00")
    if truncated:
        entries = entries[:-1]  # the last entry may be cut off
    branch: str | None = None
    changes: list[dict[str, str]] = []
    index = 0
    while index < len(entries):
        text = entries[index].decode("utf-8", "replace")
        index += 1
        if not text:
            continue
        if text.startswith("## "):
            branch = text[3:]
            continue
        code, path = text[:2], text[3:]
        if code[0] in "RC" and index < len(entries):
            original = entries[index].decode("utf-8", "replace")
            index += 1
            path = f"{original} -> {path}"
        changes.append({"status": code, "path": path})
    return GitStatus(branch, changes, truncated)


def _record(error: BaseException | None, status: GitStatus | None = None) -> None:
    """Record a Git inspection, or a Git safety refusal, in the audit journal.

    Inspections are diagnostic events; a safety refusal is a critical security event. Only
    the operation, outcome and a short safe message are kept, never paths or output.
    """
    from coder_ai import audit
    from coder_ai.audit import AuditEvent, ErrorSummary, Outcome, Resource, ResourceKind

    resource = Resource(ResourceKind.REPOSITORY, "project")
    if isinstance(error, GitSafetyError):
        event = AuditEvent("security.refused", Outcome.REFUSED, audit.actor("safe_git"),
                           resource=resource, error=ErrorSummary("git_safety", str(error)),
                           metadata={"reason": "git_safety"})
    elif error is not None:
        timed_out = "did not finish within" in str(error)
        event = AuditEvent("git.inspected", Outcome.TIMED_OUT if timed_out else Outcome.FAILED,
                           audit.actor("safe_git"), resource=resource,
                           error=ErrorSummary("git_error", str(error)),
                           metadata={"operation": "status"})
    else:
        event = AuditEvent("git.inspected", Outcome.SUCCEEDED, audit.actor("safe_git"),
                           resource=resource,
                           metadata={"operation": "status", "repository": status is not None,
                                     "truncated": bool(status and status.truncated)})
    audit.get_journal().record(event)


class SafeGit:
    """Fixed, read-only Git operations for one project folder; each is audited."""

    def __init__(self, root: Path, executable: str | None,
                 timeout: float = GIT_TIMEOUT_SECONDS) -> None:
        """Bind to a resolved project folder and the git found on PATH (None if missing)."""
        self.root = root
        try:
            self.git = checked_git(executable, root)
        except GitSafetyError as error:
            _record(error)
            raise
        self.timeout = timeout

    def _run(self, repository: GitRepository, *arguments: str) -> GitOutput:
        """Run one Git command against a checked repository, with a throwaway HOME."""
        git = self.git
        with tempfile.TemporaryDirectory(prefix="coder-ai-git-home-") as home:
            return run_bounded(git_command(git, *arguments), self.root,
                               git_environment(repository, git, home), self.timeout)

    def status(self) -> GitStatus | None:
        """Return the branch and changed files, or None when this is not a repository."""
        try:
            status = self._status()
        except GitError as error:
            _record(error)
            raise
        _record(None, status)
        return status

    def _status(self) -> GitStatus | None:
        """Read the status (see status)."""
        repository = find_repository(self.root)
        if repository is None:
            return None
        check_configuration(repository)
        output = self._run(repository, "status", "--porcelain=v1", "-z", "--branch",
                           "--ignore-submodules=all", "--untracked-files=normal", "--", ".")
        if output.returncode != 0 and not output.truncated:
            message = clean_message(output.stderr.decode("utf-8", "replace"))
            if "not a git repository" in message.lower():
                return None
            raise GitError(f"git status failed: {message or 'no details'}")
        return parse_status(output.stdout, output.truncated)
