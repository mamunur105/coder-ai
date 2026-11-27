"""Decide whether a model may use tools, from validation rather than metadata."""

from collections.abc import Callable
from dataclasses import dataclass

from coder_ai.core.ollama_client import OllamaClient
from coder_ai.tools.validation import (
    FAILED,
    NOT_OBSERVED,
    TEXT_ONLY,
    VERIFIED,
    ValidationResult,
    validate_tool_calling,
)
from coder_ai.tools.validation_store import ValidationRecord, ValidationStore

CAP_VERIFIED = VERIFIED
CAP_TEXT_ONLY = TEXT_ONLY
CAP_NOT_OBSERVED = NOT_OBSERVED
CAP_FAILED = FAILED

SOURCE_STORED = "stored"
SOURCE_RUNTIME = "runtime"

Validator = Callable[[OllamaClient, str], ValidationResult]


def model_digest(client: OllamaClient, model: str) -> str | None:
    """Return the installed model's digest from /api/tags, or None if unknown."""
    try:
        entries = client.tags().get("models", [])
    except Exception:  # Any failure means identity cannot be confirmed; tools stay off.
        return None
    wanted = {model} if ":" in model else {model, f"{model}:latest"}
    for entry in entries if isinstance(entries, list) else ():
        if isinstance(entry, dict) and entry.get("name") in wanted:
            digest = entry.get("digest")
            return digest if isinstance(digest, str) and digest else None
    return None


@dataclass(frozen=True)
class Capability:
    """Whether structured tool calling works for one model build, and how we know."""

    model: str
    state: str
    source: str
    detail: str = ""
    validated_at: str | None = None

    @property
    def enabled(self) -> bool:
        """Return True only for a verified structured tool call."""
        return self.state == CAP_VERIFIED

    def notice(self) -> str:
        """Explain the tool status to the user."""
        if self.enabled:
            return f"Project tools enabled: {self.model} passed the structured tool-call test."
        reason = {
            CAP_TEXT_ONLY: "it wrote tool calls as plain text instead of structured calls",
            CAP_FAILED: "the tool-calling test failed",
            CAP_NOT_OBSERVED: "it did not reliably make structured tool calls when tested",
        }[self.state]
        return (f"Project tools are disabled for {self.model} because {reason}. Ordinary chat "
                "still works. Run `coder models recommend --tools` for options.")

    @classmethod
    def from_record(cls, record: ValidationRecord) -> "Capability":
        """Build a capability from a stored validation record."""
        return cls(record.model, record.status, SOURCE_STORED, record.reason, record.validated_at)


class CapabilityGate:
    """Enable tools only for a current, verified result for the exact model build."""

    def __init__(self, store: ValidationStore | None = None,
                 validator: Validator = validate_tool_calling) -> None:
        """Store where results live and how to run a fresh test."""
        self.store = store or ValidationStore()
        self.validator = validator

    def known(self, model: str, digest: str | None) -> Capability | None:
        """Return a stored result for this model build, or None if it must be tested."""
        record = self.store.current(model, digest)
        return Capability.from_record(record) if record else None

    def verify(self, client: OllamaClient, model: str, digest: str | None,
               ollama_version: str | None = None) -> Capability:
        """Run the structured tool-call test and save the result for this build."""
        result = self.validator(client, model)
        if digest:
            try:
                return Capability.from_record(self.store.save(result, digest, ollama_version))
            except OSError as error:
                # A failed save must never break verification; the result is just not kept.
                return Capability(model, result.status, SOURCE_RUNTIME,
                                  f"{result.reason} (not saved: {error})")
        # Without a digest the result cannot be tied to a build, so it is not saved.
        return Capability(model, result.status, SOURCE_RUNTIME, result.reason)
