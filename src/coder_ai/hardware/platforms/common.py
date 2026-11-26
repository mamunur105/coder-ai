"""Parsing helpers shared by the platform detectors."""

import re

_ARCH_ALIASES = {
    "amd64": "x86_64",
    "x64": "x86_64",
    "x86_64": "x86_64",
    "aarch64": "arm64",
    "arm64": "arm64",
    "i386": "x86",
    "i686": "x86",
    "x86": "x86",
}

_SIZE_UNITS = {"B": 1, "KB": 1024, "MB": 1024**2, "GB": 1024**3, "TB": 1024**4}

_VENDOR_NAMES = {
    "apple": "Apple",
    "intel": "Intel",
    "genuineintel": "Intel",
    "amd": "AMD",
    "ati": "AMD",
    "authenticamd": "AMD",
    "advanced micro devices": "AMD",
    "nvidia": "NVIDIA",
    "qualcomm": "Qualcomm",
}


def normalize_architecture(value: str | None) -> str | None:
    """Map platform-specific architecture names to arm64, x86_64 or x86."""
    if not value:
        return None
    return _ARCH_ALIASES.get(value.strip().lower(), value.strip().lower())


def parse_int(value: object) -> int | None:
    """Return value as a non-negative int, or None if it is not one."""
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def parse_size(text: str | None) -> int | None:
    """Convert sizes such as '1536 MB' or '8 GB' to bytes."""
    if not text:
        return None
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([KMGT]?B)\s*", text, re.IGNORECASE)
    if not match:
        return None
    return int(float(match.group(1)) * _SIZE_UNITS[match.group(2).upper()])


def known_vendor(text: str | None) -> str | None:
    """Return a canonical vendor name if text starts with a known vendor."""
    lowered = (text or "").strip().lower()
    for key, name in _VENDOR_NAMES.items():
        if lowered.startswith(key):
            return name
    return None


def normalize_vendor(text: str | None) -> str | None:
    """Return a canonical vendor name, the stripped text, or None if empty."""
    return known_vendor(text) or (text or "").strip() or None
