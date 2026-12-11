"""Provider-neutral model identity, descriptions and capability profiles (ADR-020).

A model is identified by a ModelRef: the provider id and the provider's own model id, kept as
two fields. Combined strings such as "ollama:llama3:8b" are never parsed, because model ids
may contain ":" and "/". Each adapter normalizes its own ids (ChatProvider.normalize_model_id);
nothing here knows any provider's naming rules.

Capabilities are tri-state (supported, unsupported, unknown) and every value records its
evidence. resolve_profile applies one fixed precedence:
1. the provider's API does not support it: unsupported;
2. native tool calling: only an empirical test of the exact build counts (ADR-004);
3. provider metadata: reported values, shown for information. Metadata never enables
   behaviour: CapabilityStatus.usable is False for anything known only from metadata;
4. otherwise: unknown.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from coder_ai.providers.registry import PROVIDER_ID_PATTERN

if TYPE_CHECKING:
    from coder_ai.providers.base import ProviderCapabilities

# Neutral capability names; adapters map their own metadata onto these.
CHAT = "chat"
STREAMING = "streaming"
STRUCTURED_OUTPUT = "structured_output"
NATIVE_TOOL_CALLING = "native_tool_calling"
VISION = "vision"
THINKING = "thinking"
PROFILE_CAPABILITIES = (CHAT, STREAMING, STRUCTURED_OUTPUT, NATIVE_TOOL_CALLING, VISION, THINKING)


@dataclass(frozen=True)
class ModelRef:
    """A model's identity: the provider and the provider's model id, never one string."""

    provider_id: str
    model_id: str

    def __post_init__(self) -> None:
        """Require a valid provider id and a non-empty model id."""
        if not isinstance(self.provider_id, str) or not PROVIDER_ID_PATTERN.fullmatch(
                self.provider_id):
            raise ValueError(f"Provider id {self.provider_id!r} must be lower-case letters "
                             "and digits.")
        if not isinstance(self.model_id, str) or not self.model_id.strip():
            raise ValueError("A model id must be a non-empty string.")

    def label(self, provider_name: str | None = None) -> str:
        """Return a display form such as 'qwen2.5-coder:7b (Ollama)'."""
        return f"{self.model_id} ({provider_name or self.provider_id})"


class Availability(StrEnum):
    """Whether the provider can serve a model right now."""

    AVAILABLE = "available"
    NOT_INSTALLED = "not_installed"  # The provider answered and does not have the model.
    UNKNOWN = "unknown"  # The provider could not be asked, or cannot list its models.


class Support(StrEnum):
    """Whether a capability is supported; unknown is never treated as supported."""

    SUPPORTED = "supported"
    UNSUPPORTED = "unsupported"
    UNKNOWN = "unknown"


class Evidence(StrEnum):
    """Where a capability value comes from."""

    PROVIDER_API = "provider_api"  # What the provider's API supports at all.
    VERIFIED_TEST = "verified_test"  # An empirical test of the exact model build.
    METADATA = "provider_metadata"  # What the provider reports about the model.
    NONE = "none"  # No evidence.


@dataclass(frozen=True)
class ModelDescriptor:
    """What the provider reports about one model; None means not reported.

    remote is True only when the provider positively reports that the model runs remotely,
    and False when it positively reports a local model; None means it cannot tell.
    reported holds neutral capability names the provider's metadata claims; None means the
    provider reported no capability list.
    """

    ref: ModelRef
    display_name: str
    remote: bool | None = None
    build_id: str | None = None
    context_length: int | None = None
    max_output_tokens: int | None = None
    reported: frozenset[str] | None = None
    availability: Availability = Availability.AVAILABLE
    detail: str = ""

    @property
    def name(self) -> str:
        """Return the model id; the same attribute as ModelEntry.name."""
        return self.ref.model_id

    def with_availability(self, availability: Availability, detail: str = "") -> ModelDescriptor:
        """Return a copy with another availability and explanation."""
        return ModelDescriptor(self.ref, self.display_name, self.remote, self.build_id,
                               self.context_length, self.max_output_tokens, self.reported,
                               availability, detail)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible dictionary."""
        return {"provider": self.ref.provider_id, "model": self.ref.model_id,
                "display_name": self.display_name, "remote": self.remote,
                "build_id": self.build_id, "context_length": self.context_length,
                "max_output_tokens": self.max_output_tokens,
                "reported": None if self.reported is None else sorted(self.reported),
                "availability": self.availability.value, "detail": self.detail}


@dataclass(frozen=True)
class CapabilityStatus:
    """One capability's state, where that comes from, and a short explanation."""

    support: Support
    source: Evidence
    detail: str = ""

    @property
    def usable(self) -> bool:
        """Return True only for support from the provider's API or a verified test."""
        return (self.support is Support.SUPPORTED
                and self.source in (Evidence.PROVIDER_API, Evidence.VERIFIED_TEST))

    def to_dict(self) -> dict[str, str]:
        """Return a JSON-compatible dictionary."""
        return {"support": self.support.value, "source": self.source.value, "detail": self.detail}


UNKNOWN_STATUS = CapabilityStatus(Support.UNKNOWN, Evidence.NONE, "no evidence")


@dataclass(frozen=True)
class CapabilityProfile:
    """The resolved capabilities of one model, each with its evidence."""

    ref: ModelRef
    capabilities: dict[str, CapabilityStatus] = field(default_factory=dict)
    context_length: int | None = None
    context_source: Evidence = Evidence.NONE
    max_output_tokens: int | None = None
    max_output_source: Evidence = Evidence.NONE

    def get(self, name: str) -> CapabilityStatus:
        """Return a capability's status; names outside the profile are unknown."""
        return self.capabilities.get(name, UNKNOWN_STATUS)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible dictionary."""
        return {"provider": self.ref.provider_id, "model": self.ref.model_id,
                "capabilities": {name: status.to_dict()
                                 for name, status in self.capabilities.items()},
                "context_length": self.context_length,
                "context_source": self.context_source.value,
                "max_output_tokens": self.max_output_tokens,
                "max_output_source": self.max_output_source.value}


def _provider_level(name: str, supported: bool, reported: frozenset[str] | None,
                    detail: str = "") -> CapabilityStatus:
    """Resolve a capability the provider's API decides for every model."""
    if not supported:
        return CapabilityStatus(Support.UNSUPPORTED, Evidence.PROVIDER_API,
                                "the provider's API does not support it")
    if name == CHAT and reported is not None and CHAT not in reported:
        return CapabilityStatus(Support.UNSUPPORTED, Evidence.METADATA,
                                "the provider reports that this model does not chat")
    return CapabilityStatus(Support.SUPPORTED, Evidence.PROVIDER_API, detail)


def _tool_calling(supported_by_api: bool, reported: frozenset[str] | None,
                  tool_test: CapabilityStatus | None) -> CapabilityStatus:
    """Resolve native tool calling: the API first, then the exact-build test, then metadata."""
    claimed = reported is not None and NATIVE_TOOL_CALLING in reported
    if not supported_by_api:
        return CapabilityStatus(Support.UNSUPPORTED, Evidence.PROVIDER_API,
                                "the provider's API has no native tool calling"
                                + ("; the model's metadata claims it" if claimed else ""))
    if tool_test is not None:
        if tool_test.source is not Evidence.VERIFIED_TEST:
            raise ValueError("A tool-calling result must come from a verified test.")
        return tool_test
    if reported is None:
        return CapabilityStatus(Support.UNKNOWN, Evidence.NONE,
                                "not tested for this build; tools stay off until it passes")
    if claimed:
        return CapabilityStatus(Support.UNKNOWN, Evidence.METADATA,
                                "reported by the provider but not tested for this build; tools "
                                "stay off until the test passes")
    return CapabilityStatus(Support.UNSUPPORTED, Evidence.METADATA,
                            "the provider does not report tool support for this model")


def _informational(name: str, reported: frozenset[str] | None) -> CapabilityStatus:
    """Resolve a capability known only from metadata; CODER AI does not use it."""
    if reported is None:
        return UNKNOWN_STATUS
    support = Support.SUPPORTED if name in reported else Support.UNSUPPORTED
    return CapabilityStatus(support, Evidence.METADATA, "reported by the provider; information "
                                                        "only, not used by CODER AI")


def resolve_profile(ref: ModelRef, provider_capabilities: ProviderCapabilities,
                    descriptor: ModelDescriptor | None = None,
                    tool_test: CapabilityStatus | None = None) -> CapabilityProfile:
    """Return the model's capability profile from the provider's API, metadata and test result.

    tool_test is the empirical tool-calling result for this exact build, or None if there is
    none; it must have the VERIFIED_TEST source.
    """
    reported = descriptor.reported if descriptor is not None else None
    api = provider_capabilities
    capabilities = {
        CHAT: _provider_level(CHAT, api.chat, reported),
        STREAMING: _provider_level(STREAMING, api.streaming, reported),
        STRUCTURED_OUTPUT: _provider_level(STRUCTURED_OUTPUT, api.structured_output, reported,
                                           "the provider enforces the output schema"),
        NATIVE_TOOL_CALLING: _tool_calling(api.native_tool_calling, reported, tool_test),
        VISION: _informational(VISION, reported),
        THINKING: _informational(THINKING, reported),
    }
    if not api.streaming:
        capabilities[STREAMING] = CapabilityStatus(
            Support.UNSUPPORTED, Evidence.PROVIDER_API,
            "answers arrive in one piece through the provider's normal request (ADR-019)")
    context = descriptor.context_length if descriptor is not None else None
    output = descriptor.max_output_tokens if descriptor is not None else None
    return CapabilityProfile(
        ref, capabilities,
        context, Evidence.METADATA if context is not None else Evidence.NONE,
        output, Evidence.METADATA if output is not None else Evidence.NONE)
