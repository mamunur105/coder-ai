"""Tests for project context discovery, conversation memory, retrieval and prompt building."""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import audit_isolation  # noqa: F401  Keeps tests off the real audit journal.

from coder_ai.cli import main
from coder_ai.config.settings import ConfigError
from coder_ai.context.builder import CHAT_SYSTEM_PROMPT, build_context, format_overview
from coder_ai.context.files import categorize, describe_file, excerpt, symbols_of
from coder_ai.context.ignore import IgnoreRules, compile_rule
from coder_ai.context.limits import (
    ASSUMED_WINDOW_TOKENS,
    WINDOW_ASSUMED,
    WINDOW_CONFIGURED,
    WINDOW_RUNTIME,
    ContextOverflow,
    ContextSettings,
    ContextWindow,
    estimate_tokens,
    tool_turn_reserved_tokens,
    model_max_context,
    read_context_settings,
    resolve_window,
    runtime_context,
)
from coder_ai.context.manager import ContextManager
from coder_ai.context.memory import ASSISTANT, USER, Session, Turn
from coder_ai.context.privacy import redact_secrets
from coder_ai.context.project import detect_profile
from coder_ai.context.retrieval import KeywordRetriever, named_paths, query_terms
from coder_ai.context.scanner import ScanLimits, scan_project
from coder_ai.context.schema import BINARY, DOC, LOCK, MANIFEST, SOURCE, TEST, Excerpt
from coder_ai.context.store import ContextStore, project_id
from coder_ai.tools.workspace import Workspace

SECRET = "sk-" + "A1b2C3d4E5f6G7h8I9j0K1l2"


def write(root: Path, relative: str, text: str = "") -> Path:
    """Create a file with text, making parent folders."""
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def window(tokens: int = 4096, source: str = WINDOW_ASSUMED) -> ContextWindow:
    """Return a fixed context window."""
    return ContextWindow(tokens, source, "test window")


class FakeOllama:
    """An Ollama client for context tests: fixed /api/ps and /api/show data, scripted replies."""

    def __init__(self, model: str = "test-model:1b", runtime: int | None = None,
                 model_max: int | None = None, replies: list[str] | None = None) -> None:
        """Store what the fake server reports."""
        self.model = model
        self.base_url = "http://localhost:11434"
        self.runtime = runtime
        self.model_max = model_max
        self.replies = list(replies or [])
        self.requests: list[list[dict]] = []

    def ps(self) -> dict:
        """Report the loaded model's runtime context, if set."""
        if self.runtime is None:
            return {"models": []}
        return {"models": [{"name": self.model, "model": self.model, "context_length": self.runtime}]}

    def show(self, name: str) -> dict:
        """Report the model's trained maximum context, if set."""
        return {"model_info": {"llama.context_length": self.model_max}} if self.model_max else {}

    def tags(self) -> dict:
        """List the model as a local, installed model, as Ollama's /api/tags does."""
        return {"models": [{"name": self.model, "digest": "sha256:context"}]}

    def chat_once(self, messages, tools=None, options=None, timeout=180.0, model=None,
                  keep_alive=None) -> dict:
        """Record the messages and return the next reply."""
        self.requests.append(json.loads(json.dumps(messages)))
        return {"role": "assistant", "content": self.replies.pop(0) if self.replies else "ok"}

    async def chat_stream(self, messages, options=None, timeout=180.0, model=None,
                          keep_alive=None):
        """Record the messages and stream the next reply as two chunks and a final event."""
        self.requests.append(json.loads(json.dumps(messages)))
        text = self.replies.pop(0) if self.replies else "ok"
        middle = len(text) // 2
        for piece in (text[:middle], text[middle:]):
            yield {"message": {"role": "assistant", "content": piece}, "done": False}
        yield {"message": {"role": "assistant", "content": ""}, "done": True,
               "done_reason": "stop"}


class ProjectTestCase(unittest.TestCase):
    """Provide a temporary project folder and context store."""

    def setUp(self) -> None:
        """Create the folders."""
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name).resolve()
        self.root = base / "project"
        self.root.mkdir()
        self.outside = base / "outside"
        self.outside.mkdir()
        self.store_dir = base / "store"

    def scan(self, previous=None, limits: ScanLimits | None = None):
        """Scan the project and return (index, changes)."""
        return scan_project(Workspace(self.root), previous, limits)

    def manager(self, **kwargs) -> ContextManager:
        """Return a loaded manager for the project without git."""
        manager = ContextManager(Workspace(self.root), ContextStore(self.store_dir), use_git=False,
                                 **kwargs)
        manager.load()
        return manager

    def profile(self):
        """Scan and detect the project profile."""
        index, _ = self.scan()
        return detect_profile(Workspace(self.root), index, use_git=False)


class ProjectDetectionTests(ProjectTestCase):
    """Recognise common project types from manifests, with sources."""

    @staticmethod
    def types(profile) -> list[str]:
        """Return the detected type names."""
        return [fact.value for fact in profile.types]

    def test_python_project(self) -> None:
        """Read pyproject.toml dependencies, scripts and description."""
        write(self.root, "pyproject.toml", '[project]\nname = "demo"\ndescription = "A demo tool."\n'
              'dependencies = ["fastapi>=0.110", "httpx"]\n[project.scripts]\ndemo = "demo.cli:main"\n')
        write(self.root, "src/demo/cli.py", "def main():\n    pass\n")
        write(self.root, "tests/test_cli.py", "def test_main():\n    pass\n")
        profile = self.profile()
        self.assertEqual(self.types(profile), ["Python"])
        self.assertEqual(profile.types[0].source, "pyproject.toml")
        self.assertIn("FastAPI", [fact.value for fact in profile.frameworks])
        self.assertEqual([fact.value for fact in profile.dependencies], ["fastapi", "httpx"])
        self.assertIn("command `demo` -> demo.cli:main", [fact.value for fact in profile.entry_points])
        self.assertEqual(profile.description.value, "A demo tool.")
        self.assertEqual(profile.source_dirs, ["src"])
        self.assertEqual(profile.test_dirs, ["tests"])
        self.assertEqual(profile.languages, [("Python", 2)])

    def test_requirements_file(self) -> None:
        """Read dependency names from requirements.txt, skipping comments and options."""
        write(self.root, "requirements.txt", "# web\nflask==3.0\n-r other.txt\nrequests>=2\n")
        profile = self.profile()
        self.assertEqual(self.types(profile), ["Python"])
        self.assertEqual([fact.value for fact in profile.dependencies], ["flask", "requests"])

    def test_next_and_react_project(self) -> None:
        """Recognise Next.js, React and TypeScript from package.json."""
        write(self.root, "package.json", json.dumps({
            "name": "web", "description": "Shop front", "scripts": {"dev": "next dev"},
            "dependencies": {"next": "14", "react": "18"}, "devDependencies": {"typescript": "5"}}))
        write(self.root, "app/page.tsx", "export default function Page() { return null }\n")
        profile = self.profile()
        self.assertEqual(self.types(profile), ["Next.js", "React", "TypeScript", "Node.js"])
        self.assertIn("npm run dev: next dev", [fact.value for fact in profile.entry_points])
        self.assertEqual(profile.description.value, "Shop front")

    def test_plain_react_app_is_not_called_node(self) -> None:
        """A browser-only React app is not labelled a Node.js server project."""
        write(self.root, "package.json", json.dumps({"dependencies": {"react": "18", "vite": "5"}}))
        self.assertEqual(self.types(self.profile()), ["React", "JavaScript"])

    def test_laravel_project(self) -> None:
        """Recognise Laravel from composer.json and list route files."""
        write(self.root, "composer.json", json.dumps({"require": {"php": "^8.2",
                                                                  "laravel/framework": "^11"}}))
        write(self.root, "artisan", "#!/usr/bin/env php\n<?php\n")
        write(self.root, "routes/web.php", "<?php\nRoute::get('/orders', [OrderController::class, 'index']);\n")
        profile = self.profile()
        self.assertEqual(self.types(profile), ["PHP", "Laravel"])
        self.assertIn("routes/web.php", [fact.value for fact in profile.entry_points])
        self.assertNotIn("php", [fact.value for fact in profile.dependencies])

    def test_wordpress_plugin(self) -> None:
        """Recognise a plugin by its header comment."""
        write(self.root, "my-plugin.php", "<?php\n/**\n * Plugin Name: Order Tools\n */\n"
              "add_action('init', 'order_tools_init');\n")
        profile = self.profile()
        self.assertIn("WordPress plugin", self.types(profile))
        self.assertIn("my-plugin.php", [fact.value for fact in profile.entry_points])

    def test_wordpress_site_never_reads_wp_config(self) -> None:
        """Recognise a site but never index wp-config.php, which holds database passwords."""
        write(self.root, "wp-load.php", "<?php\n")
        write(self.root, "wp-config.php", "<?php define('DB_PASSWORD', 'hunter22');\n")
        write(self.root, "wp-content/themes/x/style.css", "/* Theme Name: X */\n")
        index, _ = self.scan()
        profile = detect_profile(Workspace(self.root), index, use_git=False)
        self.assertIn("WordPress site", self.types(profile))
        self.assertNotIn("wp-config.php", index.entries)

    def test_generic_project(self) -> None:
        """Describe unrecognised projects by their files, marked as inferred."""
        write(self.root, "tool.lua", "function run() end\n")
        profile = self.profile()
        self.assertEqual(profile.types[0].value, "Generic project, mostly Lua files")
        self.assertEqual(profile.types[0].basis, "inferred")
        self.assertIn("No README was found.", profile.unknown)

    def test_empty_project(self) -> None:
        """Say plainly when nothing is recognised."""
        profile = self.profile()
        self.assertEqual(profile.types[0].value, "Generic project")
        self.assertIn("No recognised manifest or source files were found.", profile.unknown)

    def test_readme_description_and_broken_manifest(self) -> None:
        """Use the README's first paragraph; report unparseable manifests as unknown."""
        write(self.root, "README.md", "# Demo\n\n![badge](x.svg)\n\nDemo manages invoices\nfor shops.\n\nMore.\n")
        write(self.root, "package.json", "{not json")
        profile = self.profile()
        self.assertEqual(profile.description.value, "Demo manages invoices for shops.")
        self.assertEqual(profile.description.source, "README.md")
        self.assertIn("package.json could not be parsed", profile.unknown)

    def test_git_is_optional(self) -> None:
        """Projects without git are described as such, without failing."""
        index, _ = self.scan()
        with mock.patch("coder_ai.tools.builtin.project.shutil.which", return_value=None):
            profile = detect_profile(Workspace(self.root), index, use_git=True)
        self.assertIsNone(profile.git)
        self.assertIn("Git status unavailable: git is not installed.", profile.unknown)


class IgnoreRuleTests(unittest.TestCase):
    """Match .gitignore patterns the way git does for the common cases."""

    def ignored(self, lines: list[str], path: str, is_dir: bool = False) -> bool:
        """Return whether rules from lines ignore path."""
        rules = IgnoreRules()
        with tempfile.TemporaryDirectory() as folder:
            gitignore = Path(folder) / ".gitignore"
            gitignore.write_text("\n".join(lines))
            rules.add_file(gitignore, "")
        return rules.ignored(path, is_dir)

    def test_patterns(self) -> None:
        """Cover names, globs, anchoring, directories, ** and negation."""
        cases = [
            (["*.log"], "logs/app.log", False, True),
            (["*.log"], "app.txt", False, False),
            (["/build"], "build", True, True),
            (["/build"], "src/build", True, False),
            (["build/"], "src/build", True, True),
            (["build/"], "build", False, False),
            (["docs/*.md"], "docs/a.md", False, True),
            (["docs/*.md"], "docs/sub/a.md", False, False),
            (["**/cache"], "a/b/cache", True, True),
            (["a/**/z"], "a/z", True, True),
            (["a/**/z"], "a/b/c/z", True, True),
            (["*.log", "!keep.log"], "keep.log", False, False),
            (["file[0-9].txt"], "file3.txt", False, True),
            (["# comment", "", "\\#name"], "#name", False, True),
        ]
        for lines, path, is_dir, expected in cases:
            with self.subTest(lines=lines, path=path):
                self.assertEqual(self.ignored(lines, path, is_dir), expected)

    def test_blank_and_invalid_lines_are_skipped(self) -> None:
        """Comments, blank lines and bare slashes produce no rule."""
        for line in ("", "   ", "# x", "/", "!"):
            self.assertIsNone(compile_rule(line))

    def test_nested_rules_apply_below_their_folder(self) -> None:
        """A nested .gitignore only affects its own folder."""
        rules = IgnoreRules()
        with tempfile.TemporaryDirectory() as folder:
            gitignore = Path(folder) / ".gitignore"
            gitignore.write_text("*.tmp\n")
            rules.add_file(gitignore, "pkg")
        self.assertTrue(rules.ignored("pkg/a.tmp", False))
        self.assertFalse(rules.ignored("a.tmp", False))


class ScannerSafetyTests(ProjectTestCase):
    """Scanning is read-only, bounded, and skips secrets, binaries and escapes."""

    def test_gitignore_and_dependency_folders(self) -> None:
        """Skip ignored files, nested ignore rules, node_modules, vendor and virtualenvs."""
        write(self.root, ".gitignore", "generated/\n*.log\n!important.log\n")
        write(self.root, "generated/out.py", "x = 1\n")
        write(self.root, "debug.log", "noise\n")
        write(self.root, "important.log", "keep\n")
        write(self.root, "pkg/.gitignore", "local.py\n")
        write(self.root, "pkg/local.py", "x = 1\n")
        write(self.root, "pkg/kept.py", "x = 1\n")
        for folder in ("node_modules/lib", "vendor/acme", ".venv312/lib", ".git/objects"):
            write(self.root, f"{folder}/a.py", "x = 1\n")
        index, _ = self.scan()
        self.assertEqual(sorted(index.entries), [".gitignore", "important.log", "pkg/.gitignore",
                                                 "pkg/kept.py"])
        self.assertEqual(index.skipped["ignored by .gitignore"], 3)

    def test_symlinks_are_never_followed(self) -> None:
        """Symlinked files and folders pointing outside the project are skipped."""
        write(self.outside, "secret.py", "TOKEN = 'outside'\n")
        write(self.outside, "dir/inner.py", "x = 1\n")
        try:
            os.symlink(self.outside / "secret.py", self.root / "link.py")
            os.symlink(self.outside / "dir", self.root / "linked_dir")
        except OSError:
            self.skipTest("symlinks are not available")
        write(self.root, "real.py", "x = 1\n")
        index, _ = self.scan()
        self.assertEqual(list(index.entries), ["real.py"])
        self.assertEqual(index.skipped["symlinks (not followed)"], 1)
        self.assertIsNone(excerpt(Workspace(self.root), index.entries["real.py"].__class__(
            "link.py", 1, 1, SOURCE), ["token"], 1000))

    def test_sensitive_files_are_not_indexed(self) -> None:
        """Never index .env files, keys, credentials or secret folders."""
        for name in (".env", ".env.local", "id_rsa", "server.pem", "credentials.json", "auth.json",
                     ".ssh/config", ".aws/credentials", "config/secrets.yml"):
            write(self.root, name, f"KEY={SECRET}\n")
        write(self.root, "app.py", "x = 1\n")
        index, _ = self.scan()
        self.assertEqual(list(index.entries), ["app.py"])
        self.assertGreaterEqual(index.skipped["possible secrets (never read)"], 6)
        stored = json.dumps(index.to_dict())
        self.assertNotIn(SECRET, stored)
        self.assertNotIn(".env", stored)

    def test_binary_files_are_not_read(self) -> None:
        """Known binary types are never opened; NUL bytes mark others as binary."""
        (self.root / "logo.png").write_bytes(b"\x89PNG\r\n")
        (self.root / "blob.txt").write_bytes(b"abc\x00def")
        with mock.patch("pathlib.Path.open", side_effect=AssertionError("opened")) as opened:
            entry = describe_file(self.root / "logo.png", "logo.png", os.lstat(self.root / "logo.png"),
                                  True, 1000)
        opened.assert_not_called()
        self.assertEqual((entry.category, entry.skipped), (BINARY, "binary"))
        index, _ = self.scan()
        self.assertEqual(index.entries["blob.txt"].category, BINARY)
        self.assertFalse(index.entries["blob.txt"].readable)
        self.assertIsNone(index.entries["blob.txt"].sha256)

    def test_size_file_and_depth_limits(self) -> None:
        """Large files keep metadata only; file and depth limits mark the index partial."""
        write(self.root, "big.py", "x = 1\n" * 100)
        for number in range(5):
            write(self.root, f"f{number}.py", "x = 1\n")
        write(self.root, "a/b/c/deep.py", "x = 1\n")
        index, _ = self.scan(limits=ScanLimits(max_file_bytes=100))
        self.assertEqual(index.entries["big.py"].skipped, "large")
        self.assertTrue(index.complete)

        index, _ = self.scan(limits=ScanLimits(max_files=3))
        self.assertEqual(len(index.entries), 3)
        self.assertFalse(index.complete)
        self.assertEqual(index.limits_hit, ["file limit (3)"])

        index, _ = self.scan(limits=ScanLimits(max_depth=2))
        self.assertNotIn("a/b/c/deep.py", index.entries)
        self.assertEqual(index.limits_hit, ["folder depth limit (2)"])

    def test_content_budget_and_time_limit(self) -> None:
        """Stop reading contents after the total budget, and stop scanning after the time limit."""
        write(self.root, "a.py", "x = 1\n" * 10)
        write(self.root, "b.py", "x = 1\n" * 10)
        index, _ = self.scan(limits=ScanLimits(max_total_bytes=70))
        self.assertEqual([entry.skipped for entry in index.entries.values()], [None, "budget"])
        self.assertFalse(index.complete)
        ticks = iter([0.0, 100.0, 200.0])
        index, _ = scan_project(Workspace(self.root), None, ScanLimits(max_seconds=1),
                                clock=lambda: next(ticks))
        self.assertEqual(index.limits_hit, ["time limit (1s)"])

    def test_scanning_never_writes_to_the_project(self) -> None:
        """The project tree is identical before and after a scan and refresh."""
        write(self.root, "app.py", "def run():\n    pass\n")
        write(self.root, ".gitignore", "*.log\n")
        before = {path: path.stat().st_mtime_ns for path in self.root.rglob("*")}
        manager = self.manager()
        manager.refresh()
        manager.refresh(full=True)
        after = {path: path.stat().st_mtime_ns for path in self.root.rglob("*")}
        self.assertEqual(before, after)


class FileSummaryTests(unittest.TestCase):
    """Categories, symbols, headlines and excerpts."""

    def test_categories(self) -> None:
        """Classify files from their paths."""
        cases = {"src/app.py": SOURCE, "tests/test_app.py": TEST, "web/a.test.ts": TEST,
                 "README.md": DOC, "package.json": MANIFEST, "requirements-dev.txt": MANIFEST,
                 "poetry.lock": LOCK, "img/a.png": BINARY, "tsconfig.json": "config",
                 "vite.config.ts": "config", "tests/OrderTest.php": TEST}
        for path, category in cases.items():
            with self.subTest(path=path):
                self.assertEqual(categorize(path), category)

    def test_symbols(self) -> None:
        """Find definitions and routes in several languages."""
        self.assertEqual(symbols_of("Python", ["class Cart:", "    async def total(self):",
                                               "@app.get('/items')"]),
                         ("class Cart", "def total", "route /items"))
        self.assertEqual(symbols_of("TypeScript", ["export const useCart = () => {}",
                                                   "export interface Item {}"]),
                         ("function useCart", "type Item"))
        self.assertEqual(symbols_of("PHP", ["final class OrderController", "public function index()",
                                            "Route::post('/orders', [X::class])"]),
                         ("class OrderController", "function index", "route /orders"))

    def test_excerpt_focuses_on_matching_lines_and_redacts(self) -> None:
        """Quote numbered lines around matches, with secrets redacted."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve() / "p"
            root.mkdir()
            lines = [f"line {number}" for number in range(100)]
            lines[60] = "def compute_total(cart):"
            lines[61] = f"    api_key = '{SECRET}'"
            write(root, "cart.py", "\n".join(lines))
            workspace = Workspace(root)
            index, _ = scan_project(workspace)
            found = excerpt(workspace, index.entries["cart.py"], ["total"], 2000)
        self.assertIn("61| def compute_total(cart):", found.text)
        self.assertNotIn(SECRET, found.text)
        self.assertIn("[REDACTED]", found.text)
        self.assertNotIn("1| line 0", found.text)
        self.assertEqual(found.total_lines, 100)


class PrivacyTests(unittest.TestCase):
    """Secret-looking values are redacted before storage or prompting."""

    def test_redaction(self) -> None:
        """Redact keys, tokens, assignments, URLs and private keys."""
        samples = [
            SECRET,
            "AKIA" + "ABCDEFGHIJKLMNOP",
            "ghp_" + "a" * 36,
            'password = "correct horse"',
            '"client_secret": "abcdef123456"',
            "export API_TOKEN=abcdef123456",
            "postgres://user:hunter22@db/app",
            "-----BEGIN RSA PRIVATE KEY-----\nMIIE\n-----END RSA PRIVATE KEY-----",
        ]
        for sample in samples:
            with self.subTest(sample=sample[:12]):
                redacted = redact_secrets(sample)
                self.assertIn("REDACTED", redacted)
        self.assertNotIn("hunter22", redact_secrets(samples[6]))
        self.assertEqual(redact_secrets("password = request.form['password']"),
                         "password = request.form['password']")


class CacheInvalidationTests(ProjectTestCase):
    """Reuse unchanged files and detect additions, changes, deletions and renames."""

    def test_incremental_rescan(self) -> None:
        """Only changed files are re-read."""
        write(self.root, "a.py", "def a():\n    pass\n")
        write(self.root, "b.py", "def b():\n    pass\n")
        write(self.root, "c.py", "def c():\n    pass\n")
        first, changes = self.scan()
        self.assertEqual(sorted(changes.added), ["a.py", "b.py", "c.py"])

        path = self.root / "a.py"
        path.write_text("def a2():\n    pass\n")
        os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 10**9))
        (self.root / "b.py").unlink()
        (self.root / "c.py").rename(self.root / "d.py")
        write(self.root, "e.py", "x = 1\n")
        with mock.patch("coder_ai.context.scanner.describe_file", wraps=describe_file) as described:
            second, changes = self.scan(first)
        self.assertEqual(changes.modified, ["a.py"])
        self.assertEqual(changes.deleted, ["b.py"])
        self.assertEqual(changes.renamed, [("c.py", "d.py")])
        self.assertEqual(changes.added, ["e.py"])
        self.assertEqual(sorted(call.args[1] for call in described.call_args_list), ["a.py", "d.py", "e.py"])
        self.assertEqual(second.entries["a.py"].symbols, ("def a2",))

        third, changes = self.scan(second)
        self.assertFalse(changes.changed)
        self.assertEqual(changes.reused, 3)

    def test_stale_index_is_refreshed_before_use(self) -> None:
        """An old index is rescanned automatically; a fresh one is reused."""
        write(self.root, "a.py", "x = 1\n")
        manager = self.manager()
        manager.refresh()
        self.assertIsNone(manager.ensure_fresh())
        manager.index.scanned_at -= 3600
        self.assertEqual(manager.freshness(), "scanned 60 min ago")
        self.assertIsNotNone(manager.ensure_fresh())
        self.assertEqual(manager.freshness(), "fresh")

    def test_changed_file_is_quoted_fresh_and_marks_index_dirty(self) -> None:
        """Excerpts read current contents and trigger a refresh next time."""
        write(self.root, "calc.py", "def total():\n    return 1\n")
        manager = self.manager()
        manager.refresh()
        path = self.root / "calc.py"
        path.write_text("def total():\n    return 2  # updated\n")
        os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 10**9))
        with mock.patch.object(manager, "ensure_fresh"):
            built = manager.prepare("explain total in calc.py", FakeOllama(), "test-model:1b")
        self.assertIn("return 2  # updated", built.context_text)
        self.assertIn("changed since the last scan", built.context_text)
        self.assertEqual(manager.freshness(), "files changed since the last scan")
        self.assertIsNotNone(manager.ensure_fresh())
        self.assertEqual(manager.last_changes.modified, ["calc.py"])

    def test_deleted_file_is_not_quoted(self) -> None:
        """A file deleted after the scan is skipped, not reported from cache."""
        write(self.root, "gone.py", "def vanish():\n    pass\n")
        manager = self.manager()
        manager.refresh()
        (self.root / "gone.py").unlink()
        with mock.patch.object(manager, "ensure_fresh"):
            built = manager.prepare("what does vanish do in gone.py", FakeOllama(), "m")
        self.assertNotIn("def vanish", built.context_text)
        self.assertEqual(built.files, [])


class StoreTests(ProjectTestCase):
    """Separate, private, atomic storage that survives corruption."""

    def test_projects_and_sessions_are_isolated(self) -> None:
        """Each folder has its own ID, index and sessions."""
        other = self.root.parent / "other"
        other.mkdir()
        write(self.root, "a.py", "x = 1\n")
        write(other, "b.py", "x = 1\n")
        first = self.manager()
        first.refresh()
        first.record_exchange("remember the blue button", "ok")
        second = ContextManager(Workspace(other), ContextStore(self.store_dir), use_git=False)
        second.load()
        second.refresh()
        self.assertNotEqual(first.project_id, second.project_id)
        self.assertEqual(second.session.turns, [])
        self.assertEqual(list(second.index.entries), ["b.py"])
        self.assertEqual(project_id(self.root), first.project_id)

    def test_index_from_another_folder_is_ignored(self) -> None:
        """Never use an index whose recorded root differs."""
        store = ContextStore(self.store_dir)
        write(self.root, "a.py", "x = 1\n")
        index, _ = self.scan()
        index.root = "/somewhere/else"
        store.save_index(project_id(self.root), index)
        self.assertIsNone(store.load_index(project_id(self.root), self.root))
        self.assertIn("another folder", store.problems[0])

    def test_corrupted_files_are_ignored(self) -> None:
        """Corrupt index and session files are reported and replaced, not fatal."""
        manager = self.manager()
        manager.refresh()
        manager.record_exchange("first", "answer")
        session_file = manager.store.session_path(manager.project_id, manager.session.id)
        session_file.write_text("{broken")
        manager.store.index_path(manager.project_id).write_text('{"schema_version": 99}')
        reloaded = self.manager()
        self.assertIsNone(reloaded.index)
        self.assertFalse(reloaded.resumed)
        self.assertEqual(reloaded.session.turns, [])
        self.assertEqual(len(reloaded.store.problems), 2)
        reloaded.refresh()
        self.assertIsNotNone(reloaded.index)

    def test_invalid_session_ids_are_rejected(self) -> None:
        """Session IDs cannot be used for path traversal."""
        store = ContextStore(self.store_dir)
        with self.assertRaises(ValueError):
            store.session_path("abc", "../../etc/passwd")
        self.assertIsNone(store.load_session("abc", "../x"))

    def test_files_are_private_and_not_in_the_project(self) -> None:
        """Context lives in the store folder with owner-only permissions."""
        write(self.root, "a.py", "x = 1\n")
        manager = self.manager()
        manager.refresh()
        manager.record_exchange("hello", "hi")
        self.assertEqual(sorted(path.name for path in self.root.iterdir()), ["a.py"])
        if os.name == "posix":
            project_dir = manager.store.project_dir(manager.project_id)
            self.assertEqual(project_dir.stat().st_mode & 0o777, 0o700)
            session_file = manager.store.session_path(manager.project_id, manager.session.id)
            self.assertEqual(session_file.stat().st_mode & 0o777, 0o600)

    def test_save_failure_is_reported_not_raised(self) -> None:
        """If storage fails, memory still works and the status says it is not saved."""
        manager = self.manager()
        with mock.patch.object(manager.store, "save_session", side_effect=OSError("disk full")):
            manager.record_exchange("hello", "hi")
        self.assertEqual(len(manager.session.turns), 2)
        self.assertFalse(manager.persisted)
        self.assertIn("(not saved)", manager.status_text())

    def test_clearing(self) -> None:
        """Index and sessions can be deleted separately; clear_all removes everything."""
        write(self.root, "a.py", "x = 1\n")
        manager = self.manager()
        manager.refresh()
        manager.record_exchange("a", "b")
        manager.new_session()
        manager.record_exchange("c", "d")
        store = manager.store
        self.assertEqual(len(store.session_ids(manager.project_id)), 2)
        self.assertTrue(store.clear_index(manager.project_id))
        self.assertFalse(store.clear_index(manager.project_id))
        self.assertEqual(store.clear_sessions(manager.project_id), 2)
        self.assertIsNone(store.active_session(manager.project_id))
        self.assertTrue(store.clear_all())
        self.assertFalse((self.store_dir / "projects").exists())
        self.assertTrue((self.root / "a.py").exists())


class SessionTests(ProjectTestCase):
    """Structured conversation memory with persistence and recovery."""

    def test_persistence_and_resume(self) -> None:
        """A new manager for the same project continues the saved session."""
        manager = self.manager()
        manager.record_exchange("Build a CSV export for orders", "Sure.")
        manager.add_note("requirements", "Use UTF-8")
        manager.add_note("decisions", "Use the csv module")
        manager.add_note("open_items", "Which columns?")
        resumed = self.manager()
        self.assertTrue(resumed.resumed)
        self.assertEqual(resumed.session.id, manager.session.id)
        self.assertEqual([turn.role for turn in resumed.session.turns], [USER, ASSISTANT])
        self.assertEqual(resumed.session.task, "Build a CSV export for orders")
        self.assertEqual(resumed.session.task_source, "from your first message")
        self.assertEqual(resumed.session.requirements, ["Use UTF-8"])
        self.assertEqual(resumed.remove_note("open_items", 1), "Which columns?")
        self.assertIsNone(resumed.remove_note("open_items", 1))

    def test_new_and_clear(self) -> None:
        """/new keeps the old session saved; /clear empties the current one."""
        manager = self.manager()
        manager.record_exchange("one", "two")
        old_id = manager.session.id
        manager.new_session()
        self.assertNotEqual(manager.session.id, old_id)
        self.assertIsNotNone(manager.store.load_session(manager.project_id, old_id))
        manager.record_exchange("three", "four")
        manager.set_task("Refactor")
        manager.clear_session()
        self.assertTrue(manager.session.empty)
        self.assertTrue(self.manager().session.empty)

    def test_secrets_are_redacted_before_storage(self) -> None:
        """Secrets typed into the conversation are not written to disk."""
        manager = self.manager()
        manager.record_exchange(f"my key is {SECRET}", "noted")
        text = manager.store.session_path(manager.project_id, manager.session.id).read_text()
        self.assertNotIn(SECRET, text)
        self.assertIn("[REDACTED]", text)

    def test_limits_and_files(self) -> None:
        """Old turns are trimmed and counted; mentioned files are tracked."""
        session = Session.start("p")
        for number in range(205):
            session.add_turn(USER, f"message {number}", ["a.py"] if number == 3 else None)
        self.assertEqual(len(session.turns), 200)
        self.assertEqual(session.trimmed_turns, 5)
        self.assertEqual(session.files, ["a.py"])
        with self.assertRaises(ValueError):
            session.add_turn("system", "no")
        restored = Session.from_dict(json.loads(json.dumps(session.to_dict())))
        self.assertEqual(restored.turns, session.turns)

    def test_projectless_memory_is_not_saved(self) -> None:
        """When the folder is refused, memory works for this run only and says so."""
        manager = ContextManager.for_folder(Path.home(), ContextStore(self.store_dir))
        self.assertFalse(manager.available)
        manager.load()
        manager.record_exchange("hello", "hi")
        self.assertEqual(len(manager.session.turns), 2)
        self.assertFalse(manager.persisted)
        self.assertFalse(self.store_dir.exists())
        self.assertIn("Project: none", manager.status_text())


class RetrievalTests(ProjectTestCase):
    """Deterministic, explainable file ranking."""

    def setUp(self) -> None:
        """Create a small project."""
        super().setUp()
        write(self.root, "src/cart.py", "class Cart:\n    def total(self):\n        return 0\n")
        write(self.root, "src/payment_gateway.py", "def charge_card(amount):\n    pass\n")
        write(self.root, "src/utils.py", "def slugify(text):\n    pass\n")
        write(self.root, "tests/test_cart.py", "def test_total():\n    pass\n")
        write(self.root, "README.md", "# Shop\n\nA shop.\n")
        write(self.root, "pyproject.toml", '[project]\nname = "shop"\ndependencies = ["httpx"]\n')
        self.index, _ = self.scan()

    def rank(self, request: str, **kwargs) -> list[str]:
        """Return ranked paths."""
        return [match.path for match in KeywordRetriever().rank(request, self.index, **kwargs)]

    def test_symbols_and_names(self) -> None:
        """Find files by defined names and file names, preferring code over tests."""
        self.assertEqual(self.rank("how is the cart total computed")[0], "src/cart.py")
        self.assertEqual(self.rank("where do we charge the card?")[0], "src/payment_gateway.py")
        self.assertEqual(self.rank("PaymentGateway errors")[0], "src/payment_gateway.py")

    def test_named_paths_win(self) -> None:
        """Files named in the request rank first."""
        self.assertEqual(self.rank("look at src/utils.py please")[0], "src/utils.py")
        self.assertEqual(named_paths("open utils.py and cart.py", self.index),
                         ["src/utils.py", "src/cart.py"])

    def test_kind_hints(self) -> None:
        """Dependency questions find manifests; test questions prefer tests."""
        self.assertEqual(self.rank("which dependencies are installed")[0], "pyproject.toml")
        self.assertEqual(self.rank("add tests for cart total")[0], "tests/test_cart.py")

    def test_conversation_hints(self) -> None:
        """Follow-ups use the previous message and recently involved files."""
        self.assertEqual(self.rank("make it faster")[:1], [])
        self.assertEqual(self.rank("make it faster", previous_request="the slugify helper")[0],
                         "src/utils.py")
        self.assertEqual(self.rank("make it faster", recent_files=["src/cart.py"])[0], "src/cart.py")

    def test_unreadable_files_are_never_returned(self) -> None:
        """Binary and lock files are not candidates."""
        (self.root / "cart.png").write_bytes(b"\x89PNG")
        index, _ = self.scan()
        self.assertNotIn("cart.png", [m.path for m in KeywordRetriever().rank("cart", index)])

    def test_query_terms(self) -> None:
        """Split identifiers and drop filler words."""
        self.assertEqual(query_terms("Please fix the getUserName bug in user_store"),
                         ["user", "name", "bug", "store", "getusername", "user_store"])


class WindowTests(unittest.TestCase):
    """Honest context window detection and configuration."""

    def test_runtime_window_is_used(self) -> None:
        """Ollama's reported runtime context wins over the model maximum."""
        client = FakeOllama(runtime=8192, model_max=32768)
        resolved = resolve_window(runtime_context(client, client.model),
                                  model_max_context(client, client.model), ContextSettings())
        self.assertEqual((resolved.tokens, resolved.source), (8192, WINDOW_RUNTIME))

    def test_unknown_window_is_assumed_conservatively(self) -> None:
        """With nothing reported, assume 4096 and say so."""
        resolved = resolve_window(None, None, ContextSettings())
        self.assertEqual((resolved.tokens, resolved.source), (ASSUMED_WINDOW_TOKENS, WINDOW_ASSUMED))
        self.assertIn("assumed", resolved.detail)
        self.assertEqual(resolve_window(None, 2048, ContextSettings()).tokens, 2048)

    def test_configured_window(self) -> None:
        """A configured budget lowers the runtime window and is used, flagged, when unknown."""
        settings = ContextSettings(max_tokens=3000)
        self.assertEqual(resolve_window(8192, None, settings).tokens, 3000)
        self.assertEqual(resolve_window(2048, None, settings).tokens, 2048)
        configured = resolve_window(None, None, ContextSettings(max_tokens=16384))
        self.assertEqual((configured.tokens, configured.source), (16384, WINDOW_CONFIGURED))
        self.assertIn("not verified", configured.detail)

    def test_ollama_errors_mean_unknown(self) -> None:
        """Failures and odd data never break a request."""
        broken = mock.Mock()
        broken.ps.side_effect = OSError("down")
        broken.show.side_effect = OSError("down")
        self.assertIsNone(runtime_context(broken, "m"))
        self.assertIsNone(model_max_context(broken, "m"))
        odd = mock.Mock()
        odd.ps.return_value = {"models": [{"name": "m", "context_length": True}]}
        self.assertIsNone(runtime_context(odd, "m"))

    def test_settings_file(self) -> None:
        """Read and validate the optional [context] table."""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.toml"
            self.assertEqual(read_context_settings(path), ContextSettings())
            path.write_text("[context]\nmax_tokens = 8192\nresponse_tokens = 2048\n")
            self.assertEqual(read_context_settings(path), ContextSettings(8192, 2048))
            for bad in ("max_tokens = 10", 'max_tokens = "big"', "max_tokens = true",
                        "max_tokens = 2000\nresponse_tokens = 1500"):
                path.write_text(f"[context]\n{bad}\n")
                with self.subTest(bad=bad), self.assertRaises(ConfigError):
                    read_context_settings(path)


class BuilderTests(unittest.TestCase):
    """Prompt assembly within the budget, in priority order."""

    def turns(self, count: int, size: int = 50) -> list[Turn]:
        """Return alternating turns of a given size."""
        return [Turn(USER if number % 2 == 0 else ASSISTANT, f"turn {number} " + "x" * size, "")
                for number in range(count)]

    def test_message_structure(self) -> None:
        """System context first, earlier turns next, the request last."""
        built = build_context("What next?", window(), memory_text="Active task: export",
                              turns=self.turns(2), overview="Project type: Python")
        roles = [message["role"] for message in built.messages]
        self.assertEqual(roles, ["system", USER, ASSISTANT, USER, USER])
        self.assertEqual(built.messages[-1]["content"], "What next?")
        self.assertEqual(built.messages[-2]["content"], built.context_text)
        self.assertTrue(built.system_text.startswith(CHAT_SYSTEM_PROMPT))
        self.assertIn("## Conversation memory\nActive task: export", built.context_text)
        self.assertIn("## Project overview", built.context_text)
        self.assertNotIn("Active task", built.system_text)  # Data never enters the system (4.2).
        self.assertEqual(built.omitted, [])

    def test_budget_is_enforced_and_lower_priorities_drop_first(self) -> None:
        """Old turns and excerpts give way; the request and newest turn stay."""
        excerpts = [Excerpt(f"f{n}.py", "y" * 3000, 1, 50, 50) for n in range(4)]
        built = build_context("Request stays", window(2048), memory_text="Active task: keep me",
                              turns=self.turns(40, 300), overview="o" * 3000, excerpts=excerpts)
        self.assertLessEqual(built.estimated_tokens, 2048 - 512)
        self.assertEqual(built.messages[-1]["content"], "Request stays")
        self.assertIn("Active task: keep me", built.context_text)
        self.assertIn("turn 39", built.history[-1]["content"])
        self.assertTrue(any("older message" in item for item in built.omitted))
        self.assertTrue(any(item.startswith(("file f", "part of f")) for item in built.omitted))

    def test_request_is_never_dropped(self) -> None:
        """A request too large for the window raises instead of being cut."""
        with self.assertRaises(ContextOverflow) as caught:
            build_context("z" * 20000, window(4096))
        self.assertIn("It was not sent", str(caught.exception))

    def test_reserved_tokens_reduce_the_budget(self) -> None:
        """Room kept for tools is not used by context."""
        overview = "o" * 9000
        free = build_context("hi", window(), overview=overview)
        reserved = build_context("hi", window(), overview=overview, reserved_tokens=1500)
        self.assertLess(len(reserved.context_text), len(free.context_text))
        self.assertLessEqual(reserved.estimated_tokens, 4096 - 1024)

    def test_overview_marks_inferred_facts(self) -> None:
        """The overview distinguishes confirmed and inferred facts."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve() / "p"
            write(root, "main.py", "print(1)\n")
            write(root, "requirements.txt", "flask\n")
            workspace = Workspace(root)
            index, _ = scan_project(workspace)
            index.profile = detect_profile(workspace, index, use_git=False)
        text = format_overview(index.profile, index)
        self.assertIn("Python (found in requirements.txt)", text)
        self.assertIn("main.py (inferred)", text)
        self.assertIn("Index: 2 files, complete", text)

    def test_token_estimate_is_conservative(self) -> None:
        """Estimate at least one token per three characters."""
        self.assertEqual(estimate_tokens(""), 0)
        self.assertEqual(estimate_tokens("abcd"), 2)

    def test_tool_turn_reserve_uses_remaining_window(self) -> None:
        """Tool-result headroom is taken from what is left after defs, not the full window."""
        tiny = estimate_tokens("x" * 300)
        remainder = max(0, 4096 - 1024 - tiny)
        self.assertEqual(
            tool_turn_reserved_tokens(4096, "x" * 300, 1024, 0.25),
            tiny + int(remainder * 0.25))
        with_command = tool_turn_reserved_tokens(4096, "x" * 6000, 1024, 0.25)
        without = tool_turn_reserved_tokens(4096, "x" * 5800, 1024, 0.25)
        self.assertLess(with_command - without, 300)  # ~200 chars is not +25% of 4096


class ManagerPromptTests(ProjectTestCase):
    """End-to-end prompt construction with mocked Ollama."""

    def test_prepare_includes_project_memory_and_files(self) -> None:
        """A request gets the overview, relevant excerpts, memory and history."""
        write(self.root, "pyproject.toml", '[project]\nname = "shop"\ndependencies = ["flask"]\n')
        write(self.root, "shop/orders.py", "def export_orders():\n    return []\n")
        manager = self.manager()
        manager.record_exchange("We are building an order export", "Great.")
        manager.add_note("decisions", "CSV format")
        client = FakeOllama(runtime=8192)
        built = manager.prepare("How does export_orders work?", client, client.model)
        self.assertIn("Flask (found in pyproject.toml)", built.context_text)
        self.assertIn("1| def export_orders():", built.context_text)
        self.assertIn("Active task (from your first message): We are building an order export",
                      built.context_text)
        self.assertIn("- CSV format", built.context_text)
        self.assertEqual(built.history[0]["content"], "We are building an order export")
        self.assertEqual((built.window_tokens, built.window_source), (8192, WINDOW_RUNTIME))
        self.assertEqual(built.files, ["shop/orders.py"])
        manager.record_exchange("How does export_orders work?", "It returns a list.")
        self.assertIn("shop/orders.py", manager.session.files)


class CliTests(ProjectTestCase):
    """The `coder context` commands."""

    def run_cli(self, *args: str) -> tuple[int, str]:
        """Run the CLI in the project folder with a temporary store."""
        output = io.StringIO()
        cwd = os.getcwd()
        os.chdir(self.root)
        try:
            with mock.patch("coder_ai.context.store.context_root", return_value=self.store_dir), \
                    mock.patch("coder_ai.context.limits.config_path",
                               return_value=self.root.parent / "config.toml"), \
                    mock.patch("coder_ai.context.project._Detector.git"), \
                    redirect_stdout(output):
                code = main(list(args))
        finally:
            os.chdir(cwd)
        return code, output.getvalue()

    def test_show_refresh_find_session_and_clear(self) -> None:
        """Every action works and never touches the project files."""
        write(self.root, "pyproject.toml", '[project]\nname = "x"\n')
        write(self.root, "app/views.py", "def render_invoice():\n    pass\n")
        code, text = self.run_cli("context", "show")
        self.assertEqual(code, 0)
        self.assertIn("Type:         Python (found in pyproject.toml)", text)
        code, text = self.run_cli("context", "show", "--json")
        self.assertEqual(json.loads(text)["files_indexed"], 2)
        write(self.root, "app/new.py", "x = 1\n")
        code, text = self.run_cli("context", "refresh")
        self.assertIn("1 added, 2 unchanged", text)
        code, text = self.run_cli("context", "find", "render the invoice", "--json")
        self.assertEqual(json.loads(text)[0]["path"], "app/views.py")
        code, text = self.run_cli("context", "session")
        self.assertIn("nothing yet", text)
        code, text = self.run_cli("context", "clear")
        self.assertIn("Deleted the saved project index.", text)
        self.assertIn("Your project files were not touched.", text)
        self.assertEqual(sorted(path.name for path in self.root.iterdir()), ["app", "pyproject.toml"])

    def test_clearing_sessions_needs_confirmation(self) -> None:
        """Without a terminal, deleting conversations requires --yes."""
        with mock.patch("sys.stdin.isatty", return_value=False):
            code, _ = self.run_cli("context", "clear", "--sessions")
            self.assertEqual(code, 1)
            code, text = self.run_cli("context", "clear", "--sessions", "--yes")
        self.assertEqual(code, 0)
        self.assertIn("Deleted 0 saved conversation(s).", text)

    def test_refused_folder_and_bad_config(self) -> None:
        """Home folders are refused; invalid [context] settings exit 2."""
        with mock.patch("coder_ai.cli.Path.cwd", return_value=Path.home()):
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(main(["context", "show"]), 1)
            self.assertIn("too broad", output.getvalue())
        (self.root.parent / "config.toml").write_text("[context]\nmax_tokens = 1\n")
        code, _ = self.run_cli("context", "show")
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
