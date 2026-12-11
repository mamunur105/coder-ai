"""Provider-neutral access to AI model providers; Ollama is the first and default adapter."""

from coder_ai.providers.base import (
    ChatProvider,
    ChatReply,
    GenerationOptions,
    InvalidResponse,
    MissingCredential,
    ModelEntry,
    ModelNotFound,
    ProviderCapabilities,
    ProviderConfigurationError,
    ProviderError,
    ProviderInfo,
    ProviderTimeout,
    ProviderUnavailable,
    UnsupportedCapability,
)
from coder_ai.providers.registry import (
    DEFAULT_PROVIDER,
    PROVIDER_NAMES,
    ProviderSpec,
    UnknownProviderError,
    as_provider,
    check_provider_name,
    create_provider,
    provider_spec,
    provider_specs,
)

__all__ = [
    "DEFAULT_PROVIDER", "PROVIDER_NAMES", "ChatProvider", "ChatReply", "GenerationOptions",
    "InvalidResponse", "MissingCredential", "ModelEntry", "ModelNotFound", "ProviderCapabilities",
    "ProviderConfigurationError", "ProviderError", "ProviderInfo", "ProviderSpec", "ProviderTimeout",
    "ProviderUnavailable", "UnknownProviderError", "UnsupportedCapability", "as_provider",
    "check_provider_name", "create_provider", "provider_spec", "provider_specs",
]
