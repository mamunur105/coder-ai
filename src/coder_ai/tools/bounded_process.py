"""Run a program without a shell, with a deadline, output limits and process-group kill.

Used by hardened Git (Phase 3.0) and allowlisted project commands (Phase 4.5). When the
deadline passes, the whole process group is killed, including a detached child that keeps a
pipe open.
"""

from __future__ import annotations

import os
import selectors
import signal
import subprocess
import time
from dataclasses import dataclass

KILL_WAIT_SECONDS = 2.0
READ_CHUNK_BYTES = 65536
DEFAULT_MAX_STDOUT = 4 * 1024 * 1024
DEFAULT_MAX_STDERR = 64 * 1024


@dataclass(frozen=True)
class BoundedOutput:
    """What a bounded subprocess produced."""

    returncode: int | None
    stdout: bytes
    stderr: bytes
    truncated: bool
    timed_out: bool = False


def stop_process_group(process: subprocess.Popen) -> None:
    """Kill the process and its whole group, then collect its exit status."""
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


def run_bounded(argv: list[str], cwd: os.PathLike[str] | str, env: dict[str, str],
                timeout: float, *, max_stdout: int = DEFAULT_MAX_STDOUT,
                max_stderr: int = DEFAULT_MAX_STDERR) -> BoundedOutput:
    """Run argv without a shell and return its output within deadline and size limits."""
    options: dict = {"cwd": os.fspath(cwd), "env": env, "stdin": subprocess.DEVNULL,
                     "stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "shell": False,
                     "close_fds": True}
    if os.name == "posix":
        options["start_new_session"] = True
    else:
        options["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    try:
        process = subprocess.Popen(argv, **options)
    except OSError as error:
        raise error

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
        stop_process_group(process)
        process.stdout.close()
        process.stderr.close()
    return BoundedOutput(process.returncode, bytes(buffers[out_fd]), bytes(buffers[err_fd]),
                         truncated, timed_out)