"""Redact secret-looking values before text is stored or put into a prompt."""

import re

REDACTED = "[REDACTED]"

_PRIVATE_KEY = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)", re.S)
_TOKENS = re.compile(
    r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"              # AWS access key IDs
    r"|\bgh[pousr]_[A-Za-z0-9]{30,}\b"             # GitHub tokens
    r"|\bgithub_pat_[A-Za-z0-9_]{20,}\b"
    r"|\bsk-[A-Za-z0-9_-]{20,}"                    # common API secret keys
    r"|\bxox[abprs]-[A-Za-z0-9-]{10,}"             # Slack tokens
    r"|\bAIza[0-9A-Za-z_-]{35}\b"                  # Google API keys
    r"|\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")  # JWTs
_SECRET_NAME = r"[A-Za-z0-9_.-]*(?:password|passwd|secret|token|api[_-]?key|apikey|access[_-]?key|private[_-]?key|credential)[A-Za-z0-9_.-]*"
# A secret-named key assigned a quoted literal: password = "hunter22", "token": "abc..."
_QUOTED_ASSIGNMENT = re.compile(
    rf"(?i)(\b{_SECRET_NAME}[\"']?\s*(?::|=>|=)\s*)([\"'])([^\"'\n]{{6,}})\2")
# An env-file style line: API_TOKEN=abc123...
_ENV_ASSIGNMENT = re.compile(rf"(?im)^(\s*(?:export\s+)?{_SECRET_NAME}\s*=\s*)([^\s\"'#]{{6,}})\s*$")
_URL_PASSWORD = re.compile(r"(\b[a-z][a-z0-9+.-]*://[^\s:/@]+:)([^\s@/]+)(@)", re.I)


def redact_secrets(text: str) -> str:
    """Return text with secret-looking values replaced by [REDACTED]."""
    if not text:
        return text
    text = _PRIVATE_KEY.sub("[REDACTED PRIVATE KEY]", text)
    text = _TOKENS.sub(REDACTED, text)
    text = _QUOTED_ASSIGNMENT.sub(lambda match: f"{match[1]}{match[2]}{REDACTED}{match[2]}", text)
    text = _ENV_ASSIGNMENT.sub(lambda match: f"{match[1]}{REDACTED}", text)
    return _URL_PASSWORD.sub(lambda match: f"{match[1]}{REDACTED}{match[3]}", text)
