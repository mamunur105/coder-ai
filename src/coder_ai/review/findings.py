"""Parsed reviewer output (proposals only, never auto-applied)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any


class ReviewParseError(ValueError):
    """The reviewer returned data that does not match the findings schema."""


SEVERITIES = frozenset({"info", "warn", "error", "critical"})


@dataclass(frozen=True)
class ReviewFinding:
    """One structured finding from an external reviewer."""

    severity: str
    claim: str
    file: str | None = None
    line: int | None = None
    evidence: str | None = None


@dataclass(frozen=True)
class ReviewFindings:
    """Validated findings from one review."""

    findings: tuple[ReviewFinding, ...]
    raw_valid: bool


def _finding(data: Any) -> ReviewFinding:
    if not isinstance(data, dict):
        raise ReviewParseError("Each finding must be an object.")
    severity = data.get("severity", "info")
    if severity not in SEVERITIES:
        raise ReviewParseError(f"Invalid severity {severity!r}.")
    claim = data.get("claim")
    if not isinstance(claim, str) or not claim.strip():
        raise ReviewParseError("Each finding needs a non-empty claim.")
    file_name = data.get("file")
    if file_name is not None and (not isinstance(file_name, str) or not file_name.strip()):
        raise ReviewParseError("Finding file must be a non-empty string or omitted.")
    line = data.get("line")
    if line is not None and (not isinstance(line, int) or line < 0):
        raise ReviewParseError("Finding line must be a non-negative integer or omitted.")
    evidence = data.get("evidence")
    if evidence is not None and not isinstance(evidence, str):
        raise ReviewParseError("Finding evidence must be a string or omitted.")
    return ReviewFinding(severity, claim.strip(), file_name.strip() if file_name else None,
                         line, evidence.strip() if evidence else None)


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
    parsed = tuple(_finding(item) for item in items)
    return ReviewFindings(parsed, raw_valid=True)