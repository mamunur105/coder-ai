"""Parsed reviewer output (proposals only, never auto-applied)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any


class ReviewParseError(ValueError):
    """The reviewer returned data that does not match the findings schema."""


SEVERITIES = frozenset({"info", "warn", "error", "critical"})
CONFIDENCE_LEVELS = frozenset({"low", "medium", "high", "unknown"})
_CATEGORY = re.compile(r"^[a-z][a-z0-9_]{0,31}$")


@dataclass(frozen=True)
class ReviewFinding:
    """One structured finding from an external reviewer (Phase 8.1 schema)."""

    finding_id: str
    severity: str
    category: str
    title: str
    explanation: str
    file: str | None = None
    line: int | None = None
    evidence: str | None = None
    remediation: str | None = None
    confidence: str | None = None

    @property
    def claim(self) -> str:
        """Backward-compatible alias for the finding title."""
        return self.title


@dataclass(frozen=True)
class ReviewFindings:
    """Validated findings from one review."""

    findings: tuple[ReviewFinding, ...]
    raw_valid: bool


def _text_field(data: dict[str, Any], key: str, *, required: bool = False) -> str | None:
    """Return a stripped string field when present."""
    value = data.get(key)
    if value is None:
        return None if not required else ""
    if not isinstance(value, str) or not value.strip():
        raise ReviewParseError(f"Finding {key} must be a non-empty string.")
    return value.strip()


def _finding(data: Any, *, index: int) -> ReviewFinding:
    if not isinstance(data, dict):
        raise ReviewParseError("Each finding must be an object.")
    severity = data.get("severity", "info")
    if severity not in SEVERITIES:
        raise ReviewParseError(f"Invalid severity {severity!r}.")
    title = _text_field(data, "title") or _text_field(data, "claim", required=True)
    if not title:
        raise ReviewParseError("Each finding needs a title or claim.")
    explanation = _text_field(data, "explanation") or title
    finding_id = _text_field(data, "id") or _text_field(data, "finding_id") or f"F{index}"
    category = _text_field(data, "category") or "general"
    if not _CATEGORY.fullmatch(category):
        raise ReviewParseError(f"Invalid finding category {category!r}.")
    file_name = data.get("file")
    if file_name is not None and (not isinstance(file_name, str) or not file_name.strip()):
        raise ReviewParseError("Finding file must be a non-empty string or omitted.")
    line = data.get("line")
    if line is not None and (not isinstance(line, int) or line < 0):
        raise ReviewParseError("Finding line must be a non-negative integer or omitted.")
    evidence = data.get("evidence")
    if evidence is not None and not isinstance(evidence, str):
        raise ReviewParseError("Finding evidence must be a string or omitted.")
    remediation = data.get("remediation")
    if remediation is not None and not isinstance(remediation, str):
        raise ReviewParseError("Finding remediation must be a string or omitted.")
    confidence = data.get("confidence")
    if confidence is not None:
        if not isinstance(confidence, str) or confidence not in CONFIDENCE_LEVELS:
            raise ReviewParseError("Finding confidence must be low, medium, high, or unknown.")
    return ReviewFinding(
        finding_id,
        severity,
        category,
        title,
        explanation,
        file_name.strip() if isinstance(file_name, str) else None,
        line,
        evidence.strip() if isinstance(evidence, str) else None,
        remediation.strip() if isinstance(remediation, str) else None,
        confidence,
    )


def parse_findings_payload(text: str) -> ReviewFindings:
    """Parse JSON findings from reviewer output; raise ReviewParseError when invalid."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as error:
        raise ReviewParseError(f"Reviewer output is not JSON: {error}") from error
    if isinstance(data, dict) and "findings" in data:
        items = data["findings"]
    elif isinstance(data, dict) and "result" in data and isinstance(data["result"], str):
        try:
            inner = json.loads(data["result"])
        except json.JSONDecodeError:
            raise ReviewParseError("Reviewer JSON wrapper has no findings object.")
        items = inner.get("findings") if isinstance(inner, dict) else None
    else:
        items = None
    if not isinstance(items, list):
        raise ReviewParseError("Reviewer JSON must contain a findings array.")
    parsed = tuple(_finding(item, index=position) for position, item in enumerate(items, start=1))
    return ReviewFindings(parsed, raw_valid=True)