"""Detect a project's type, languages, frameworks and layout from its index and manifests."""

import json
import re
import tomllib
from collections import Counter
from pathlib import PurePosixPath

from coder_ai.context.files import CODE_LANGUAGES, read_text
from coder_ai.context.index import ProjectIndex
from coder_ai.context.privacy import redact_secrets
from coder_ai.context.schema import (
    CONFIG,
    CONFIRMED,
    DOC,
    INFERRED,
    MANIFEST,
    SOURCE,
    TEST,
    Fact,
    ProjectProfile,
)
from coder_ai.tools.builtin.project import ProjectTools
from coder_ai.tools.schema import ToolError
from coder_ai.tools.workspace import Workspace

MAX_MANIFEST_BYTES = 256 * 1024
MAX_DEPENDENCIES = 40
MAX_LISTED = 12
MAX_DESCRIPTION_CHARS = 300

# Dependency name -> framework label. Matching is on exact package names.
FRAMEWORKS = {
    "django": "Django", "flask": "Flask", "fastapi": "FastAPI", "textual": "Textual",
    "streamlit": "Streamlit", "pytest": "pytest", "sqlalchemy": "SQLAlchemy", "pydantic": "Pydantic",
    "httpx": "httpx", "requests": "requests", "celery": "Celery", "numpy": "NumPy",
    "pandas": "pandas", "torch": "PyTorch",
    "react": "React", "next": "Next.js", "vue": "Vue", "nuxt": "Nuxt", "svelte": "Svelte",
    "@sveltejs/kit": "SvelteKit", "@angular/core": "Angular", "express": "Express",
    "@nestjs/core": "NestJS", "vite": "Vite", "typescript": "TypeScript", "jest": "Jest",
    "vitest": "Vitest", "electron": "Electron", "tailwindcss": "Tailwind CSS",
    "react-native": "React Native", "@remix-run/react": "Remix", "astro": "Astro",
    "laravel/framework": "Laravel", "symfony/framework-bundle": "Symfony",
    "phpunit/phpunit": "PHPUnit", "slim/slim": "Slim", "livewire/livewire": "Livewire",
    "rails": "Rails", "sinatra": "Sinatra", "rspec": "RSpec",
}
SIMPLE_MARKERS = {
    "cargo.toml": "Rust", "go.mod": "Go", "pom.xml": "Java (Maven)", "build.gradle": "Java/Kotlin (Gradle)",
    "build.gradle.kts": "Kotlin (Gradle)", "gemfile": "Ruby", "cmakelists.txt": "C/C++ (CMake)",
}
ENTRY_NAMES = ("main.py", "app.py", "manage.py", "__main__.py", "wsgi.py", "asgi.py", "index.js",
               "index.ts", "server.js", "server.ts", "main.js", "main.ts", "app.js", "app.ts",
               "index.php", "artisan", "main.go", "main.rs", "src/main.rs", "src/lib.rs")
ROUTE_FILES = ("routes/web.php", "routes/api.php", "urls.py", "routes.py")


def _requirement_name(spec: str) -> str | None:
    """Return the package name from a requirement like 'httpx>=0.27; python_version>"3"'."""
    match = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", spec)
    return match[1].lower() if match else None


class _Detector:
    """Collect facts for one profile."""

    def __init__(self, workspace: Workspace, index: ProjectIndex) -> None:
        """Start an empty profile for the indexed project."""
        self.workspace = workspace
        self.index = index
        self.lower = {path.lower(): path for path in index.entries}
        self.profile = ProjectProfile(name=workspace.root.name)
        self._dependency_names: set[str] = set()

    def has(self, relative: str) -> str | None:
        """Return the indexed path matching a name case-insensitively, if any."""
        return self.lower.get(relative.lower())

    def read(self, relative: str) -> str | None:
        """Read a small manifest, or None if unavailable."""
        return read_text(self.workspace, relative, MAX_MANIFEST_BYTES)

    def type_fact(self, value: str, source: str | None, basis: str = CONFIRMED) -> None:
        """Add a project type once."""
        if all(fact.value != value for fact in self.profile.types):
            self.profile.types.append(Fact("type", value, basis, source))

    def dependency(self, name: str, source: str) -> None:
        """Record one declared dependency and any framework it implies."""
        name = name.strip().lower()
        if not name or name in self._dependency_names or name in ("python", "php"):
            return
        self._dependency_names.add(name)
        if len(self.profile.dependencies) < MAX_DEPENDENCIES:
            self.profile.dependencies.append(Fact("dependency", name, CONFIRMED, source))
        framework = FRAMEWORKS.get(name)
        if framework and all(fact.value != framework for fact in self.profile.frameworks):
            self.profile.frameworks.append(Fact("framework", framework, CONFIRMED, source))

    def describe(self, text: str | None, source: str) -> None:
        """Use the first declared description found."""
        if text and self.profile.description is None:
            cleaned = " ".join(redact_secrets(str(text)).split())[:MAX_DESCRIPTION_CHARS]
            if cleaned:
                self.profile.description = Fact("description", cleaned, CONFIRMED, source)

    # Ecosystems --------------------------------------------------------------------

    def python(self) -> None:
        """Read pyproject.toml, setup.py and requirements files."""
        pyproject = self.has("pyproject.toml")
        if pyproject:
            self.type_fact("Python", pyproject)
            text = self.read(pyproject)
            try:
                data = tomllib.loads(text or "")
            except tomllib.TOMLDecodeError:
                self.profile.unknown.append(f"{pyproject} could not be parsed")
                data = {}
            project = data.get("project", {}) if isinstance(data.get("project"), dict) else {}
            self.describe(project.get("description"), pyproject)
            for spec in project.get("dependencies", []) or []:
                if isinstance(spec, str) and (name := _requirement_name(spec)):
                    self.dependency(name, pyproject)
            for group in (project.get("optional-dependencies") or {}).values():
                for spec in group if isinstance(group, list) else []:
                    if isinstance(spec, str) and (name := _requirement_name(spec)):
                        self.dependency(name, pyproject)
            poetry = data.get("tool", {}).get("poetry", {}) if isinstance(data.get("tool"), dict) else {}
            for name in (poetry.get("dependencies") or {}) if isinstance(poetry, dict) else {}:
                self.dependency(name, pyproject)
            for command, target in (project.get("scripts") or {}).items():
                self.profile.entry_points.append(
                    Fact("entry point", f"command `{command}` -> {target}", CONFIRMED, pyproject))
        for name in ("setup.py", "setup.cfg", "Pipfile"):
            if found := self.has(name):
                self.type_fact("Python", found)
        for path in sorted(self.index.entries):
            if PurePosixPath(path).name.lower().startswith("requirements") and path.endswith(".txt") \
                    and "/" not in path:
                self.type_fact("Python", path)
                for line in (self.read(path) or "").splitlines():
                    if line.strip() and not line.lstrip().startswith(("#", "-")):
                        if name := _requirement_name(line):
                            self.dependency(name, path)

    def javascript(self) -> None:
        """Read package.json and recognise Node.js, React and Next.js projects."""
        package = self.has("package.json")
        if not package:
            return
        try:
            data = json.loads(self.read(package) or "")
        except ValueError:
            self.profile.unknown.append(f"{package} could not be parsed")
            return
        if not isinstance(data, dict):
            return
        self.describe(data.get("description"), package)
        for key in ("dependencies", "devDependencies", "peerDependencies"):
            for name in data.get(key) or {}:
                self.dependency(name, package)
        names = self._dependency_names
        if "next" in names or any(self.has(f"next.config.{ext}") for ext in ("js", "mjs", "ts")):
            self.type_fact("Next.js", package)
        if "react" in names:
            self.type_fact("React", package)
        typescript = "typescript" in names or self.has("tsconfig.json")
        self.type_fact("TypeScript" if typescript else "JavaScript", package)
        browser_only = {"react", "vue", "svelte", "@angular/core"} & names and not (
            {"next", "express", "@nestjs/core", "nuxt"} & names)
        if not browser_only:
            self.type_fact("Node.js", package)
        for script in ("dev", "start", "build", "test"):
            command = (data.get("scripts") or {}).get(script)
            if isinstance(command, str):
                self.profile.entry_points.append(
                    Fact("script", f"npm run {script}: {command[:100]}", CONFIRMED, package))
        for key in ("main", "module"):
            if isinstance(data.get(key), str):
                self.profile.entry_points.append(Fact("entry point", data[key], CONFIRMED, package))

    def php(self) -> None:
        """Read composer.json and recognise Laravel and WordPress."""
        composer = self.has("composer.json")
        if composer:
            self.type_fact("PHP", composer)
            try:
                data = json.loads(self.read(composer) or "")
            except ValueError:
                self.profile.unknown.append(f"{composer} could not be parsed")
                data = {}
            if isinstance(data, dict):
                self.describe(data.get("description"), composer)
                for key in ("require", "require-dev"):
                    for name in data.get(key) or {}:
                        self.dependency(name, composer)
        if "laravel/framework" in self._dependency_names:
            self.type_fact("Laravel", composer)
        elif self.has("artisan") and self.has("routes/web.php"):
            self.type_fact("Laravel", "artisan", INFERRED)
        for route in ("routes/web.php", "routes/api.php"):
            if found := self.has(route):
                self.profile.entry_points.append(Fact("routes", found, CONFIRMED, found))
        self.wordpress()

    def wordpress(self) -> None:
        """Recognise WordPress sites, plugins and themes from their markers."""
        if self.has("wp-config-sample.php") or self.has("wp-load.php") or any(
                path.startswith("wp-content/") for path in self.index.entries):
            self.type_fact("WordPress site", "wp-content" if not self.has("wp-load.php") else "wp-load.php",
                           INFERRED)
        for path, entry in self.index.entries.items():
            if "/" in path or not entry.headline:
                continue
            if path.endswith(".php") and entry.headline.startswith("Plugin Name:"):
                self.type_fact("WordPress plugin", path)
                self.describe(entry.headline, path)
                self.profile.entry_points.append(Fact("plugin file", path, CONFIRMED, path))
            elif path == "style.css" and entry.headline.startswith("Theme Name:"):
                self.type_fact("WordPress theme", path)

    def other_ecosystems(self) -> None:
        """Recognise other common manifests by name."""
        for name, label in SIMPLE_MARKERS.items():
            if found := self.has(name):
                self.type_fact(label, found)
        if self.has("gemfile") and self.has("config/application.rb"):
            self.type_fact("Rails", "config/application.rb", INFERRED)
        if found := self.has("Dockerfile"):
            self.type_fact("Docker", found)

    # Layout ----------------------------------------------------------------------

    def layout(self) -> None:
        """Count languages and find source, test, docs and config locations."""
        languages: Counter[str] = Counter()
        source_dirs: Counter[str] = Counter()
        test_dirs: Counter[str] = Counter()
        for path, entry in self.index.entries.items():
            if entry.language in CODE_LANGUAGES:
                languages[entry.language] += 1
            top = path.split("/", 1)[0] if "/" in path else "."
            if entry.category == SOURCE:
                source_dirs[top] += 1
            elif entry.category == TEST:
                test_dirs[top] += 1
            if entry.category == DOC and len(self.profile.docs) < MAX_LISTED \
                    and (path.count("/") == 0 or path.startswith("docs/")):
                self.profile.docs.append(path)
            if entry.category == CONFIG and "/" not in path and len(self.profile.config_files) < MAX_LISTED:
                self.profile.config_files.append(path)
            if entry.category == MANIFEST:
                self.profile.manifests.append(path)
        self.profile.languages = languages.most_common(8)
        self.profile.source_dirs = [name for name, _ in source_dirs.most_common(6)]
        self.profile.test_dirs = [name for name, _ in test_dirs.most_common(4)]
        self.profile.manifests.sort()
        self.profile.docs.sort(key=lambda path: (not path.lower().startswith("readme"), path))
        known = {fact.value for fact in self.profile.entry_points}
        for name in ENTRY_NAMES + ROUTE_FILES:
            matches = [path for path in self.index.entries
                       if path.lower() == name or path.lower().endswith("/" + name)]
            for path in sorted(matches, key=lambda item: item.count("/"))[:2]:
                if path not in known and len(self.profile.entry_points) < MAX_LISTED:
                    self.profile.entry_points.append(Fact("likely entry point", path, INFERRED, None))
                    known.add(path)
        if not self.profile.types:
            if self.profile.languages:
                language = self.profile.languages[0][0]
                self.type_fact(f"Generic project, mostly {language} files", None, INFERRED)
            else:
                self.type_fact("Generic project", None, INFERRED)
                self.profile.unknown.append("No recognised manifest or source files were found.")

    def readme(self) -> None:
        """Use the README's first prose paragraph as the description if none was declared."""
        readme = next((path for path in self.profile.docs if path.lower().startswith("readme")), None)
        if readme is None:
            self.profile.unknown.append("No README was found.")
            return
        if self.profile.description is not None:
            return
        paragraph: list[str] = []
        for line in (self.read(readme) or "").splitlines()[:200]:
            stripped = line.strip()
            if not stripped:
                if paragraph:
                    break
                continue
            if stripped.startswith(("#", "!", "[!", "<", "|", "```", "---", "===")) or \
                    stripped.startswith("[") and "](" in stripped:
                if paragraph:
                    break
                continue
            paragraph.append(stripped)
        if paragraph:
            self.describe(" ".join(paragraph), readme)

    def git(self) -> None:
        """Record branch and change count with read-only git, when this is a repository."""
        try:
            status = ProjectTools(self.workspace).get_git_status({})
        except ToolError as error:
            self.profile.unknown.append(f"Git status unavailable: {error}")
            return
        if not status.get("git_repository"):
            self.profile.git = {"repository": False}
            return
        branch = status.get("branch") or ""
        self.profile.git = {
            "repository": True,
            "branch": branch.split("...", 1)[0] or None,
            "changed_files": len(status.get("changes", [])),
            "changed_truncated": bool(status.get("truncated")),
        }


def detect_profile(workspace: Workspace, index: ProjectIndex, use_git: bool = True) -> ProjectProfile:
    """Return the project profile; every confirmed fact names the file it came from."""
    detector = _Detector(workspace, index)
    detector.python()
    detector.javascript()
    detector.php()
    detector.other_ecosystems()
    detector.layout()
    detector.readme()
    if use_git:
        detector.git()
    if not index.complete:
        detector.profile.unknown.append("The scan stopped at a limit (" + ", ".join(index.limits_hit)
                                        + "), so some files are not indexed.")
    return detector.profile
