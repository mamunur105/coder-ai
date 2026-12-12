"""Security regression tests for running Git in untrusted repositories (Phase 3.0, R-05).

Every attack uses a harmless marker script inside a temporary folder. Where possible a
control step first shows that plain git *does* run the marker for the same repository,
so a passing test cannot be explained by an ineffective setup.
"""

import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import audit_isolation  # noqa: F401  Keeps tests off the real audit journal.

from coder_ai.context.manager import ContextManager
from coder_ai.context.store import ContextStore
from coder_ai.tools import safe_git
from coder_ai.tools.builtin.project import ProjectTools
from coder_ai.tools.safe_git import (
    GitError,
    GitSafetyError,
    SafeGit,
    config_sections,
    run_bounded,
)
from coder_ai.tools.schema import ToolError
from coder_ai.tools.workspace import Workspace

GIT = shutil.which("git")
POSIX_WITH_GIT = GIT is not None and os.name == "posix"
# Deadline for the fake-git process tests. Long enough for a freshly written script to
# start and record its process IDs before it is killed, even on a slow first launch.
DEADLINE = 3.0
# The call must return within the deadline plus the kill wait (2s) and a small margin.
MAX_RETURN_SECONDS = DEADLINE + safe_git.KILL_WAIT_SECONDS + 2.0


def write_executable(path: Path, text: str) -> Path:
    """Write a script and make it executable."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def make_stale(path: Path, text: str) -> None:
    """Change a tracked file without changing its size, so git must hash it again."""
    path.write_text(text)
    info = path.stat()
    os.utime(path, (info.st_atime, info.st_mtime + 10))


def process_gone(pid: int, wait: float = 2.0) -> bool:
    """Return True once no process with this ID exists (or only an unreaped zombie of ours)."""
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


class GitTestCase(unittest.TestCase):
    """Temporary folders, an isolated git for test setup, and marker scripts."""

    def setUp(self) -> None:
        """Create a private temporary base folder and an isolated git environment."""
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name).resolve()
        (self.base / "home").mkdir()
        self.env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(self.base / "home"),
                    "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "LC_ALL": "C"}

    def tearDown(self) -> None:
        """Remove the temporary folder."""
        self._tmp.cleanup()

    def git(self, repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        """Run plain git for test setup or as a control, never on a real repository."""
        return subprocess.run([GIT, "-C", str(repo), *args], env=self.env, check=check,
                              capture_output=True, timeout=30)

    def make_repo(self, name: str, files: dict[str, str] | None = None) -> Path:
        """Create a committed repository inside the temporary folder."""
        repo = self.base / name
        repo.mkdir(parents=True)
        self.git(repo, "init", "-q")
        for relative, text in (files or {"a.txt": "one\n"}).items():
            (repo / relative).write_text(text)
        self.git(repo, "add", "-A")
        self.git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
        return repo

    def marker(self, name: str) -> tuple[Path, Path]:
        """Return a marker path and a script that creates it when anything runs it."""
        marker = self.base / f"MARKER-{name}"
        script = write_executable(self.base / "scripts" / f"{name}.sh",
                                  f'#!/bin/sh\ntouch "{marker}"\nexit 0\n')
        return marker, script

    def assert_control_runs(self, repo: Path, marker: Path, *status_args: str) -> None:
        """Show that plain git runs the marker for this repository, then reset it."""
        self.git(repo, "status", "--porcelain", *status_args, check=False)
        self.assertTrue(marker.exists(), "control failed: plain git did not run the marker")
        marker.unlink()

    def status(self, root: Path) -> dict:
        """Run the real get_git_status tool for a project folder."""
        return ProjectTools(Workspace(root)).get_git_status({})


@unittest.skipUnless(POSIX_WITH_GIT, "needs git on a POSIX system")
class MaliciousRepositoryTests(GitTestCase):
    """Repository-controlled configuration must never make CODER AI run a program."""

    def test_fsmonitor_program_is_not_run(self) -> None:
        """core.fsmonitor is overridden; status still works."""
        repo = self.make_repo("fsmonitor")
        marker, script = self.marker("fsmonitor")
        self.git(repo, "config", "core.fsmonitor", str(script))
        self.assert_control_runs(repo, marker)
        content = self.status(repo)
        self.assertTrue(content["git_repository"])
        self.assertFalse(marker.exists())

    def test_startup_context_scan_does_not_run_repository_programs(self) -> None:
        """The automatic project scan (the original S1 path) runs no repository program."""
        repo = self.make_repo("startup")
        marker, script = self.marker("startup")
        self.git(repo, "config", "core.fsmonitor", str(script))
        self.assert_control_runs(repo, marker)
        manager = ContextManager(Workspace(repo), ContextStore(self.base / "context-store"))
        manager.ensure_fresh()
        self.assertFalse(marker.exists())
        self.assertTrue(manager.index.profile.git["repository"])

    def test_filter_drivers_are_refused(self) -> None:
        """Repositories defining clean, smudge or process filters are refused before git runs."""
        for kind in ("clean", "process", "smudge"):
            with self.subTest(kind=kind):
                repo = self.make_repo(f"filter-{kind}", {".gitattributes": "*.txt filter=evil\n",
                                                         "a.txt": "one\n"})
                marker, script = self.marker(f"filter-{kind}")
                self.git(repo, "config", f"filter.evil.{kind}", str(script))
                make_stale(repo / "a.txt", "two\n")
                if kind != "smudge":  # smudge only runs on checkout, not on status
                    self.assert_control_runs(repo, marker)
                    make_stale(repo / "a.txt", "one\n")
                with self.assertRaises(GitSafetyError) as caught:
                    self.status(repo)
                self.assertIn("[filter]", str(caught.exception))
                self.assertFalse(marker.exists())

    def test_legacy_section_syntax_is_refused(self) -> None:
        """The old [filter.name] form is recognised as a filter section."""
        repo = self.make_repo("legacy")
        marker, script = self.marker("legacy")
        with open(repo / ".git" / "config", "a") as handle:
            handle.write(f"[filter.evil]\n\tclean = {script}\n")
        with self.assertRaises(GitSafetyError):
            self.status(repo)
        self.assertFalse(marker.exists())

    def test_include_and_includeif_are_refused_without_reading_the_included_file(self) -> None:
        """Includes are refused; the included file's content and path never appear."""
        secret = self.base / "outside" / "secret.cfg"
        secret.parent.mkdir()
        marker, script = self.marker("include")
        secret.write_text(f"[core]\n\tfsmonitor = {script}\n[user]\n\ttoken = FAKE-SECRET-VALUE\n")
        for key in ("include.path", "includeIf.gitdir:/.path"):
            with self.subTest(key=key):
                repo = self.make_repo(f"include-{key.split('.')[0]}")
                self.git(repo, "config", key, str(secret))
                with self.assertRaises(GitSafetyError) as caught:
                    self.status(repo)
                message = str(caught.exception)
                self.assertNotIn("FAKE-SECRET-VALUE", message)
                self.assertNotIn(str(secret), message)
                self.assertFalse(marker.exists())

    def test_submodule_programs_are_not_run(self) -> None:
        """A submodule's own fsmonitor and filter configuration is never reached."""
        sub = self.make_repo("sub-origin")
        repo = self.make_repo("with-submodule")
        self.git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(sub), "sm")
        self.git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "sm")
        marker, script = self.marker("submodule")
        self.git(repo / "sm", "config", "core.fsmonitor", str(script))
        self.assert_control_runs(repo, marker)
        (repo / "sm" / ".gitattributes").write_text("*.txt filter=subf\n")
        self.git(repo / "sm", "config", "filter.subf.clean", str(script))
        make_stale(repo / "sm" / "a.txt", "two\n")
        content = self.status(repo)
        self.assertTrue(content["git_repository"])
        self.assertFalse(marker.exists())

    def test_hooks_are_not_run(self) -> None:
        """Index hooks never run, whether in .git/hooks or in a configured hooks folder."""
        repo = self.make_repo("hooks")
        marker, script = self.marker("hook")
        shutil.copy(script, repo / ".git" / "hooks" / "post-index-change")
        make_stale(repo / "a.txt", "one\n")
        self.git(repo, "status", "--porcelain", check=False)  # control: index refresh runs the hook
        self.assertTrue(marker.exists(), "control failed: plain git did not run the hook")
        marker.unlink()
        make_stale(repo / "a.txt", "one\n")
        self.status(repo)
        self.assertFalse(marker.exists())
        hooks = self.base / "custom-hooks"
        hooks.mkdir()
        shutil.copy(script, hooks / "post-index-change")
        self.git(repo, "config", "core.hooksPath", str(hooks))
        make_stale(repo / "a.txt", "one\n")
        self.status(repo)
        self.assertFalse(marker.exists())

    def test_core_worktree_cannot_redirect_outside_the_project(self) -> None:
        """core.worktree is ignored because the work tree is passed explicitly."""
        repo = self.make_repo("worktree")
        outside = self.base / "outside-tree"
        outside.mkdir()
        (outside / "outside-file.txt").write_text("x")
        self.git(repo, "config", "core.worktree", str(outside))
        paths = [change["path"] for change in self.status(repo)["changes"]]
        self.assertNotIn("outside-file.txt", paths)

    def test_bare_repository_layout_in_the_project_folder_is_not_used(self) -> None:
        """A project folder that only looks like a bare repository is not treated as one."""
        project = self.base / "bare-looking"
        subprocess.run([GIT, "init", "-q", "--bare", str(project)], env=self.env, check=True)
        marker, script = self.marker("bare")
        self.git(project, "config", "core.fsmonitor", str(script))
        self.git(project, "config", "filter.evil.clean", str(script))
        self.assertEqual(self.status(project), {"git_repository": False})
        self.assertFalse(marker.exists())

    def test_symlinked_dot_git_is_refused(self) -> None:
        """A .git symlink could point anywhere, so it is refused."""
        real = self.make_repo("real")
        project = self.base / "linked"
        project.mkdir()
        (project / ".git").symlink_to(real / ".git")
        with self.assertRaises(GitSafetyError):
            self.status(project)

    def test_gitdir_file_is_followed_and_its_configuration_checked(self) -> None:
        """A .git file (separate git folder) works, and its configuration is still checked."""
        project = self.base / "separate"
        project.mkdir()
        subprocess.run([GIT, "init", "-q", f"--separate-git-dir={self.base / 'elsewhere.git'}",
                        str(project)], env=self.env, check=True)
        (project / "a.txt").write_text("x\n")
        self.assertTrue(self.status(project)["git_repository"])
        marker, script = self.marker("separate")
        self.git(project, "config", "filter.evil.clean", str(script))
        with self.assertRaises(GitSafetyError):
            self.status(project)
        self.assertFalse(marker.exists())

    def test_malformed_repositories_fail_closed(self) -> None:
        """Unreadable configuration or a broken .git file is refused; nothing crashes."""
        cases = {
            "bad-config": ("[core\n\tbare = false\n", None),
            "unterminated-quote": ('[core]\n\teditor = "vim\n', None),
            "bad-gitdir-file": (None, "not a gitdir line\n"),
            "missing-gitdir": (None, "gitdir: does/not/exist\n"),
        }
        for name, (config, dot_git_file) in cases.items():
            with self.subTest(name=name):
                project = self.base / name
                project.mkdir()
                if dot_git_file is not None:
                    (project / ".git").write_text(dot_git_file)
                else:
                    (project / ".git").mkdir()
                    (project / ".git" / "config").write_text(config)
                with self.assertRaises(GitSafetyError):
                    self.status(project)

    def test_broken_repository_reports_a_clean_error(self) -> None:
        """A repository git itself cannot read gives a ToolError, not a crash."""
        project = self.base / "broken"
        (project / ".git").mkdir(parents=True)
        (project / ".git" / "config").write_text("[core]\n\trepositoryformatversion = 99\n")
        (project / ".git" / "HEAD").write_text("garbage\n")
        try:
            content = self.status(project)
        except ToolError as error:
            self.assertNotIn("Traceback", str(error))
        else:
            self.assertEqual(content, {"git_repository": False})


@unittest.skipUnless(POSIX_WITH_GIT, "needs git on a POSIX system")
class EnvironmentIsolationTests(GitTestCase):
    """Inherited Git variables and user configuration never influence the run."""

    def test_dangerous_git_environment_variables_are_not_inherited(self) -> None:
        """GIT_CONFIG_*, GIT_DIR, GIT_EXTERNAL_DIFF, GIT_TRACE and global config are ignored."""
        repo = self.make_repo("env", {".gitattributes": "*.txt filter=envf\n", "a.txt": "one\n"})
        decoy = self.make_repo("decoy")
        marker, script = self.marker("env")
        trace = self.base / "trace.log"
        global_config = self.base / "global.cfg"
        global_config.write_text(f"[filter \"envf\"]\n\tclean = {script}\n[core]\n\tfsmonitor = {script}\n")
        make_stale(repo / "a.txt", "two\n")
        hostile = {"GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": "core.fsmonitor",
                   "GIT_CONFIG_VALUE_0": str(script), "GIT_CONFIG_KEY_1": "filter.envf.clean",
                   "GIT_CONFIG_VALUE_1": str(script),
                   "GIT_CONFIG_PARAMETERS": f"'core.fsmonitor'='{script}'",
                   "GIT_CONFIG_GLOBAL": str(global_config), "GIT_DIR": str(decoy / ".git"),
                   "GIT_WORK_TREE": str(decoy), "GIT_EXTERNAL_DIFF": str(script),
                   "GIT_TRACE": str(trace), "GIT_TRACE2": str(trace)}
        control = subprocess.run([GIT, "-C", str(self.base / "env"), "status", "--porcelain"],
                                 env={**self.env, **{k: v for k, v in hostile.items()
                                                     if k.startswith("GIT_CONFIG_")}},
                                 capture_output=True, timeout=30, check=False)
        self.assertEqual(control.returncode, 0)
        self.assertTrue(marker.exists(), "control failed: injected variables had no effect")
        marker.unlink()
        make_stale(repo / "a.txt", "two\n")
        with mock.patch.dict(os.environ, hostile):
            content = self.status(repo)
        self.assertFalse(marker.exists())
        self.assertFalse(trace.exists())
        self.assertIn("a.txt", [change["path"] for change in content["changes"]])

    def test_git_is_started_without_a_shell_and_with_a_minimal_environment(self) -> None:
        """Popen gets an argument list, shell=False and only the documented variables."""
        repo = self.make_repo("popen")
        with mock.patch.dict(os.environ, {"SECRET_TOKEN": "do-not-pass"}), \
                mock.patch.object(safe_git.subprocess, "Popen", wraps=subprocess.Popen) as popen:
            self.status(repo)
        argv, kwargs = popen.call_args.args[0], popen.call_args.kwargs
        self.assertIsInstance(argv, list)
        self.assertIs(kwargs["shell"], False)
        self.assertTrue(kwargs["start_new_session"])
        self.assertEqual(set(kwargs["env"]), {
            "PATH", "HOME", "LC_ALL", "LANG", "GIT_CONFIG_NOSYSTEM", "GIT_CONFIG_GLOBAL",
            "GIT_ATTR_NOSYSTEM", "GIT_DIR", "GIT_WORK_TREE", "GIT_OPTIONAL_LOCKS",
            "GIT_TERMINAL_PROMPT", "GIT_NO_LAZY_FETCH", "GIT_NO_REPLACE_OBJECTS", "GIT_PAGER"})
        self.assertNotEqual(kwargs["env"]["HOME"], os.environ.get("HOME"))
        for expected in ("core.fsmonitor=false", "--ignore-submodules=all", "--no-optional-locks"):
            self.assertIn(expected, argv)


@unittest.skipUnless(POSIX_WITH_GIT, "needs git on a POSIX system")
class StatusBehaviourTests(GitTestCase):
    """Ordinary repositories still report the same information as before."""

    def test_branch_changes_renames_and_unusual_names(self) -> None:
        """Branch, renames, untracked files and names with newlines are parsed correctly."""
        repo = self.make_repo("normal", {"old.txt": "a\n", "keep.txt": "k\n"})
        self.git(repo, "mv", "old.txt", "new.txt")
        (repo / "odd\nname.txt").write_text("x")
        content = self.status(repo)
        self.assertTrue(content["git_repository"])
        self.assertTrue(content["branch"])
        changes = {change["path"]: change["status"] for change in content["changes"]}
        self.assertEqual(changes["old.txt -> new.txt"], "R ")
        self.assertEqual(changes["odd\nname.txt"], "??")
        self.assertFalse(content["clean"])

    def test_not_a_repository_and_parent_repository(self) -> None:
        """Plain folders are not repositories; a subfolder of a repository still is one."""
        plain = self.base / "plain"
        plain.mkdir()
        self.assertEqual(self.status(plain), {"git_repository": False})
        repo = self.make_repo("parent")
        (repo / "pkg").mkdir()
        (repo / "pkg" / "new.txt").write_text("x")
        content = self.status(repo / "pkg")
        self.assertTrue(content["git_repository"])
        self.assertEqual(content["changes"], [{"status": "??", "path": "pkg/"}])

    def test_missing_or_untrusted_git_executable(self) -> None:
        """A missing git, or a git inside the project, is reported and never run."""
        repo = self.make_repo("exe")
        with mock.patch("coder_ai.tools.builtin.project.shutil.which", return_value=None):
            with self.assertRaises(GitError) as caught:
                self.status(repo)
        self.assertEqual(str(caught.exception), "git is not installed.")
        marker, _ = self.marker("fake-git")
        fake = write_executable(repo / "bin" / "git", f'#!/bin/sh\ntouch "{marker}"\n')
        with mock.patch("coder_ai.tools.builtin.project.shutil.which", return_value=str(fake)):
            with self.assertRaises(GitSafetyError):
                self.status(repo)
        self.assertFalse(marker.exists())


@unittest.skipUnless(os.name == "posix", "process groups are POSIX")
class BoundedProcessTests(unittest.TestCase):
    """The process lifecycle is bounded: timeouts, output limits and detached children."""

    def setUp(self) -> None:
        """Create a temporary project with a minimal .git folder and a fake git folder."""
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name).resolve()
        self.project = self.base / "project"
        (self.project / ".git").mkdir(parents=True)
        (self.project / ".git" / "config").write_text("[core]\n\tbare = false\n")
        self.pids: list[int] = []

    def tearDown(self) -> None:
        """Kill any helper process a failing test may have left, then clean up."""
        for pid in self.pids:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        self._tmp.cleanup()

    def fake_git(self, body: str) -> str:
        """Return a fake git script outside the project."""
        return str(write_executable(self.base / "bin" / "git", "#!/bin/sh\n" + body))

    def read_pids(self, path: Path) -> list[int]:
        """Read process IDs a fake git wrote, remembering them for cleanup."""
        deadline = time.monotonic() + 2
        while not path.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        pids = [int(line) for line in path.read_text().split()]
        self.pids += pids
        return pids

    def test_timeout_stops_git_and_its_children(self) -> None:
        """A hanging git and its child are killed and the call returns promptly."""
        pid_file = self.base / "pids"
        git = self.fake_git(f'sleep 30 &\necho $! > "{pid_file}"\necho $$ >> "{pid_file}"\nwait\n')
        started = time.monotonic()
        with self.assertRaises(GitError) as caught:
            SafeGit(self.project, git, timeout=DEADLINE).status()
        self.assertLess(time.monotonic() - started, MAX_RETURN_SECONDS)
        self.assertIn("did not finish", str(caught.exception))
        for pid in self.read_pids(pid_file):
            self.assertTrue(process_gone(pid), f"process {pid} survived the timeout")

    def test_output_flood_is_capped(self) -> None:
        """Endless output is cut at the limit; the result says it was truncated."""
        git = self.fake_git("while :; do printf '?? flood.txt\\000'; done\n")
        started = time.monotonic()
        output = run_bounded([git], self.project, {"PATH": "/usr/bin:/bin"}, timeout=10,
                             max_stdout=64 * 1024)
        self.assertLess(time.monotonic() - started, 5)
        self.assertTrue(output.truncated)
        self.assertEqual(len(output.stdout), 64 * 1024)
        status = SafeGit(self.project, git, timeout=10).status()
        self.assertTrue(status.truncated)
        self.assertTrue(all(change["path"] == "flood.txt" for change in status.changes))

    def test_detached_child_holding_the_pipes_cannot_hang_the_call(self) -> None:
        """A child in its own session that keeps stdout open does not block past the deadline."""
        pid_file = self.base / "detached"
        spawn = (f'"{sys.executable}" -c "import subprocess, sys; '
                 "p = subprocess.Popen(['sleep', '30'], start_new_session=True); "
                 f"open(sys.argv[1], 'w').write(str(p.pid))\" \"{pid_file}\"\n")
        git = self.fake_git(spawn + "printf '## main\\000'\nexit 0\n")
        started = time.monotonic()
        with self.assertRaises(GitError):
            SafeGit(self.project, git, timeout=DEADLINE).status()
        self.assertLess(time.monotonic() - started, MAX_RETURN_SECONDS)
        self.read_pids(pid_file)


@unittest.skipUnless(POSIX_WITH_GIT, "needs git to cross-check the parser")
class ConfigParserTests(unittest.TestCase):
    """The configuration parser must agree with git about which sections exist."""

    SAMPLES = {
        "plain": "[core]\n\tbare = false\n[remote \"origin\"]\n\turl = x\n",
        "quoted-subsection": "[remote \"a]b\\\"[filter\"]\n\turl = x\n",
        "comment-hides-nothing": "[core]\n\t# [filter \"x\"]\n\ta = b ; c\n",
        "continued-value": "[core]\n\ta = one \\\n[filter \"x\"]\n",
        "backslash-in-comment": "[core]\n\ta = b ; c \\\n[filter \"x\"]\n\tclean = y\n",
        "legacy": "[filter.evil]\n\tclean = y\n",
        "key-on-header-line": "[core] bare = false\n[include] path = x\n",
        "crlf-and-bom": "\ufeff[core]\r\n\tbare = false\r\n",
        "quoted-hash": "[core]\n\ta = \"x # y\" ; z\n",
        "unterminated-quote": "[core]\n\ta = \"x\n[filter \"x\"]\n",
        "bad-escape": "[core]\n\ta = \\q\n",
        "key-before-section": "a = b\n[core]\n",
        "broken-header": "[core\n",
    }

    def git_sections(self, text: str) -> set[str] | None:
        """Return the sections git sees in a standalone file, or None if git rejects it."""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config"
            path.write_bytes(text.encode("utf-8"))
            result = subprocess.run([GIT, "config", "--file", str(path), "--list", "--name-only"],
                                    env={"PATH": os.environ.get("PATH", ""), "HOME": folder,
                                         "GIT_CONFIG_NOSYSTEM": "1"},
                                    capture_output=True, text=True, timeout=30)
        if result.returncode != 0:
            return None
        return {line.split(".", 1)[0].lower() for line in result.stdout.splitlines() if line}

    def test_parser_agrees_with_git_or_refuses(self) -> None:
        """Never report fewer sections than git; refuse whatever git rejects."""
        for name, text in self.SAMPLES.items():
            with self.subTest(name=name):
                expected = self.git_sections(text)
                try:
                    ours = config_sections(text)
                except GitSafetyError:
                    continue  # refusing is always safe
                self.assertIsNotNone(expected, "accepted a file git rejects")
                self.assertTrue(expected <= ours, f"missed sections {expected - ours}")


if __name__ == "__main__":
    unittest.main()
