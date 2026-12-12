"""Controlled environment for Gemini CLI subprocesses (ADR-034, ADR-013)."""

from __future__ import annotations

import os
from collections.abc import Mapping

from coder_ai.providers.claude_code.environment import _ALLOWED_KEYS

_BLOCKED_EXACT = frozenset({
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "GOOGLE_GENAI_USE_VERTEXAI",
    "GOOGLE_APPLICATION_CREDENTIALS",
    "GOOGLE_CLOUD_PROJECT",
    "GOOGLE_CLOUD_LOCATION",
})


def gemini_cli_environment(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return a minimal environment without Gemini/Google API billing variables."""
    source = os.environ if environ is None else environ
    result: dict[str, str] = {}
    for key in _ALLOWED_KEYS:
        value = source.get(key)
        if value is not None and value != "":
            result[key] = value
    if "HOME" not in result:
        home = source.get("HOME")
        if home:
            result["HOME"] = home
    return result