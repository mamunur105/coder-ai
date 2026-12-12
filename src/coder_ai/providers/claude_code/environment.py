"""Controlled environment for Claude Code subprocesses (ADR-031, ADR-014)."""

from __future__ import annotations

import os
from collections.abc import Mapping

_ALLOWED_KEYS = frozenset({
    "HOME",
    "USER",
    "LOGNAME",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TMPDIR",
    "TMP",
    "TEMP",
})


def claude_code_environment(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return a minimal environment without API-key billing variables."""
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