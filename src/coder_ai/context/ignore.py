"""A safe subset of .gitignore matching, used while scanning a project."""

import re
from pathlib import Path

MAX_IGNORE_FILE_BYTES = 64 * 1024
MAX_RULES = 2000


def _translate(pattern: str) -> str:
    """Translate one gitignore glob into a regular expression body."""
    out = []
    i = 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("/**", i) and i + 3 == len(pattern):
            out.append("/.*")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        elif pattern[i] == "[":
            start = i + 2 if pattern[i + 1:i + 2] in ("!", "^") else i + 1
            end = pattern.find("]", start + 1 if pattern[start:start + 1] == "]" else start)
            if end == -1:
                out.append(re.escape("["))
                i += 1
                continue
            body = pattern[i + 1:end]
            if body[:1] == "!":
                body = "^" + body[1:]
            out.append("[" + body.replace("\\", "\\\\") + "]")
            i = end + 1
        elif pattern[i] == "\\" and i + 1 < len(pattern):
            out.append(re.escape(pattern[i + 1]))
            i += 2
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return "".join(out)


def compile_rule(line: str) -> tuple[re.Pattern[str], bool, bool] | None:
    """Return (regex, negated, directory_only) for one .gitignore line, or None."""
    line = line.rstrip("\n\r")
    if not line.strip() or line.startswith("#"):
        return None
    if not line.endswith("\\ "):
        line = line.rstrip()
    negated = line.startswith("!")
    if negated:
        line = line[1:]
    elif line.startswith("\\"):
        line = line[1:]
    directory_only = line.endswith("/")
    line = line.rstrip("/")
    if not line:
        return None
    anchored = "/" in line
    line = line.lstrip("/")
    body = _translate(line)
    if not anchored:
        body = "(?:.*/)?" + body
    try:
        return re.compile(body), negated, directory_only
    except re.error:
        return None


class IgnoreRules:
    """Gitignore rules collected from the project's .gitignore files."""

    def __init__(self) -> None:
        """Start without rules."""
        self._rules: list[tuple[str, re.Pattern[str], bool, bool]] = []

    def add_file(self, path: Path, base: str) -> None:
        """Add rules from one .gitignore; base is its folder relative to the root."""
        try:
            if path.is_symlink() or path.stat().st_size > MAX_IGNORE_FILE_BYTES:
                return
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return
        for line in text.splitlines():
            if len(self._rules) >= MAX_RULES:
                return
            rule = compile_rule(line)
            if rule is not None:
                self._rules.append((base, *rule))

    def ignored(self, relative: str, is_directory: bool) -> bool:
        """Return True if the last matching rule ignores this path."""
        result = False
        for base, regex, negated, directory_only in self._rules:
            if base:
                if not relative.startswith(base + "/"):
                    continue
                subject = relative[len(base) + 1:]
            else:
                subject = relative
            if directory_only and not is_directory:
                continue
            if regex.fullmatch(subject):
                result = not negated
        return result
