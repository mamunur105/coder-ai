"""Deterministic retrieval: rank indexed files against a request by names, symbols and text."""

import math
import re
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Protocol

from coder_ai.context.index import ProjectIndex
from coder_ai.context.schema import DOC, MANIFEST, TEST, FileEntry, Match

MAX_TERMS = 30
MIN_SCORE = 3.0
STOPWORDS = frozenset("""
a an and are as at be but by can could do does for from had has have how i if in into is it its
me my no not of on or our please show so than that the their them then there these this those to
us was we were what when where which who why will with would you your about all any also just
like make need now only some tell use using want get give let file files code project add fix
change explain see look find work one new
""".split())
DEPENDENCY_WORDS = frozenset({"dependency", "dependencies", "install", "package", "packages",
                              "requirements", "version", "versions", "library", "libraries"})
DOC_WORDS = frozenset({"readme", "docs", "documentation", "document", "guide", "usage"})
TEST_WORDS = frozenset({"test", "tests", "testing", "pytest", "unittest", "spec", "coverage"})
_PATHLIKE = re.compile(r"[\w./-]+\.[A-Za-z0-9]{1,6}\b|[\w-]+/[\w./-]+")


def split_terms(text: str) -> list[str]:
    """Return lowercase words from text, splitting snake_case, camelCase and paths."""
    words = re.findall(r"[A-Za-z][a-z0-9]*|[A-Z]+(?![a-z])|\d+", text.replace("_", " "))
    found: list[str] = []
    for word in words:
        lowered = word.lower()
        if len(lowered) >= 2 and lowered not in STOPWORDS and lowered not in found:
            found.append(lowered)
    return found[:MAX_TERMS]


def query_terms(request: str) -> list[str]:
    """Return search terms for a request, including whole identifiers."""
    terms = split_terms(request)
    for identifier in re.findall(r"\b[A-Za-z_][A-Za-z0-9_]{3,}\b", request):
        lowered = identifier.lower()
        mixed_case = any(char.isupper() for char in identifier[1:])
        if ("_" in identifier or mixed_case) and lowered not in terms and lowered not in STOPWORDS:
            terms.append(lowered)
    # Literal values such as 0.0.0.0, :8080 or v1.2 help find the exact lines.
    for literal in re.findall(r"[\w.:/-]*\d[\w.:/-]*", request):
        literal = literal.strip(".:/-").lower()
        if len(literal) >= 3 and not literal.isdigit() and literal not in terms:
            terms.append(literal)
    return terms[:MAX_TERMS]


def named_paths(text: str, index: ProjectIndex) -> list[str]:
    """Return indexed paths the text names directly, by path or by a file name that is nearly unique."""
    named: list[str] = []
    by_name: dict[str, list[str]] = {}
    for path in index.entries:
        by_name.setdefault(PurePosixPath(path).name.lower(), []).append(path)
    for candidate in _PATHLIKE.findall(text):
        candidate = candidate.strip("./").rstrip(".,:;")
        if candidate in index.entries:
            found = [candidate]
        elif "/" not in candidate and len(by_name.get(candidate.lower(), [])) in (1, 2):
            found = by_name[candidate.lower()]
        else:
            found = []
        named.extend(path for path in found if path not in named)
    return named


class Retriever(Protocol):
    """Ranks project files for a request; semantic retrievers can implement this later."""

    def rank(self, request: str, index: ProjectIndex, recent_files: Sequence[str] = (),
             previous_request: str = "", limit: int = 8) -> list[Match]:
        """Return the most relevant files, best first."""


def stem(word: str) -> str:
    """Return a crude stem so 'normalized', 'normalize' and 'normalizes' compare equal."""
    for suffix in ("ization", "ations", "ation", "ings", "ing", "ied", "ed", "es", "s", "e"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 4:
            return word[:-len(suffix)]
    return word


@dataclass(frozen=True)
class _FileTerms:
    """Stemmed terms from one file's name, folders, symbols and summary."""

    name: frozenset[str]
    folders: frozenset[str]
    symbols: frozenset[str]
    headline: frozenset[str]

    @property
    def all(self) -> frozenset[str]:
        """Return every term."""
        return self.name | self.folders | self.symbols | self.headline


def _file_terms(entry: FileEntry) -> _FileTerms:
    """Return the stemmed terms for one file."""
    path = PurePosixPath(entry.path)
    symbols: set[str] = set()
    for symbol in entry.symbols:
        name = symbol.split(" ", 1)[-1]
        symbols.update(split_terms(name))
        symbols.add(name.lower())
    return _FileTerms(
        name=frozenset(stem(term) for term in split_terms(path.stem) + [path.stem.lower()]),
        folders=frozenset(stem(term) for term in split_terms(" ".join(path.parts[:-1]))),
        symbols=frozenset(stem(term) for term in symbols),
        headline=frozenset(stem(term) for term in split_terms(entry.headline or "")),
    )


class KeywordRetriever:
    """Score files by path, symbol and summary matches, weighting rare words more.

    Words that appear in many files (like the project's own name) count for less
    than words that pick out a few files, as in classic tf-idf search.
    """

    def rank(self, request: str, index: ProjectIndex, recent_files: Sequence[str] = (),
             previous_request: str = "", limit: int = 8) -> list[Match]:
        """Return up to limit relevant, readable files, best first."""
        terms = query_terms(request)
        # Words like "tests" pick a kind of file (see _category_bonus), not a name.
        searchable = [term for term in terms if term not in TEST_WORDS]
        earlier = [term for term in query_terms(previous_request) if term not in terms]
        named = set(named_paths(request, index))
        recent = {path: position for position, path in enumerate(recent_files)}
        files = {path: _file_terms(entry) for path, entry in index.entries.items() if entry.readable}
        frequency: Counter[str] = Counter()
        for item in files.values():
            frequency.update(item.all)

        def weight(term: str) -> float:
            """Return the inverse document frequency weight of a stemmed term."""
            return 1.0 + math.log((len(files) + 1) / (frequency[term] + 1))

        matches = []
        for path, item in files.items():
            entry = index.entries[path]
            score, reasons = self._score(item, searchable, 1.0, weight)
            if earlier:
                extra, _ = self._score(item, earlier, 0.5, weight)
                if extra:
                    score += extra
                    reasons.append("matches the previous message")
            if path in named:
                score += 30
                reasons.insert(0, "named in the request")
            if path in recent:
                score += max(1.0, 4.0 - recent[path] * 0.5)
                reasons.append("used earlier in this conversation")
            if entry.category == TEST:
                # Tests repeat the names they test: prefer the code itself unless
                # the request is about tests.
                score *= 1.5 if set(terms) & TEST_WORDS else 0.5
            bonus = self._category_bonus(entry, terms)
            if bonus:
                score += bonus
                reasons.append(f"a {entry.category} file, which the request asks about")
            if score >= MIN_SCORE:
                matches.append(Match(path, round(score, 2), tuple(dict.fromkeys(reasons))))
        matches.sort(key=lambda match: (-match.score, match.path))
        return matches[:limit]

    @staticmethod
    def _score(item: _FileTerms, terms: Iterable[str], factor: float,
               weight: Callable[[str], float]) -> tuple[float, list[str]]:
        """Return the score and reasons for one file against a set of terms."""
        score = 0.0
        reasons: list[str] = []
        for term in terms:
            key = stem(term)
            importance = weight(key) * factor
            if key in item.name:
                score += 4 * importance
                reasons.append(f"file name matches '{term}'")
            elif key in item.folders:
                score += 1.5 * importance
                reasons.append(f"folder matches '{term}'")
            if key in item.symbols:
                score += 3 * importance
                reasons.append(f"defines '{term}'")
            elif key in item.headline:
                score += 1 * importance
                reasons.append(f"summary mentions '{term}'")
        return score, reasons

    @staticmethod
    def _category_bonus(entry: FileEntry, terms: list[str]) -> float:
        """Adjust for requests about dependencies, docs or tests."""
        wanted = set(terms)
        if entry.category == MANIFEST and wanted & DEPENDENCY_WORDS:
            return 5.0
        if entry.category == DOC and wanted & DOC_WORDS:
            return 4.0 if entry.path.lower().startswith("readme") else 2.0
        if entry.category == TEST and wanted & TEST_WORDS:
            return 2.0
        return 0.0
