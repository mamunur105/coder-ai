"""Parse Codex `exec --json` JSONL stdout."""

from __future__ import annotations

import json

from coder_ai.review.findings import ReviewFindings, ReviewParseError, parse_findings_payload


def extract_agent_text(stdout: str) -> str:
    """Return the last agent_message text from Codex JSONL output, or the whole stdout."""
    last_text: str | None = None
    for line in stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(data, dict):
            continue
        item = data.get("item")
        if data.get("type") == "item.completed" and isinstance(item, dict):
            if item.get("type") == "agent_message":
                text = item.get("text")
                if isinstance(text, str) and text.strip():
                    last_text = text
    if last_text is not None:
        return last_text
    stripped = stdout.strip()
    if stripped.startswith("{"):
        return stripped
    raise ReviewParseError("Codex output contained no agent_message JSONL events.")


def parse_codex_findings(stdout: str) -> ReviewFindings:
    """Parse findings JSON from Codex exec JSONL output."""
    return parse_findings_payload(extract_agent_text(stdout))