"""Parse Gemini CLI `--output-format json` stdout."""

from __future__ import annotations

import json

from coder_ai.review.findings import ReviewFindings, ReviewParseError, parse_findings_payload


def parse_gemini_json(stdout: str) -> ReviewFindings:
    """Parse findings from Gemini headless JSON output."""
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError as error:
        raise ReviewParseError(f"Gemini output is not JSON: {error}") from error
    if not isinstance(data, dict):
        raise ReviewParseError("Gemini JSON output must be an object.")
    error = data.get("error")
    if isinstance(error, dict):
        message = error.get("message", "Gemini CLI reported an error.")
        error_type = str(error.get("type", ""))
        raise ReviewParseError(f"{error_type}: {message}".strip(": "))
    warnings = data.get("warnings")
    if isinstance(warnings, list) and warnings:
        raise ReviewParseError(
            "Gemini CLI reported blocked tool execution; review output is not trusted.",
        )
    stats = data.get("stats")
    if isinstance(stats, dict):
        files = stats.get("files")
        if isinstance(files, dict):
            added = files.get("totalLinesAdded", 0)
            removed = files.get("totalLinesRemoved", 0)
            if (isinstance(added, int) and added > 0) or (isinstance(removed, int) and removed > 0):
                raise ReviewParseError("Gemini CLI reported file modifications during review.")
    response = data.get("response")
    if not isinstance(response, str) or not response.strip():
        raise ReviewParseError("Gemini JSON output has no response text.")
    return parse_findings_payload(response.strip())