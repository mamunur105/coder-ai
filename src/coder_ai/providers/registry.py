"""Select and create the configured provider. Creating a provider never contacts it."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from coder_ai.providers.base import ChatProvider, MissingCredential

if TYPE_CHECKING:
    from coder_ai.providers.credentials import CredentialStore, Secret

DEFAULT_PROVIDER = "ollama"
# Providers that are implemented. Cloud providers are planned (roadmap phase 6) and are not here.
PROVIDER_NAMES = ("ollama",)


class UnknownProviderError(ValueError):
    """The configured provider name is not one CODER AI implements."""


@dataclass(frozen=True)
class ProviderSpec:
    """What CODER AI knows about a provider before creating it. Holds no credentials."""

    id: str
    name: str
    local: bool
    requires_api_key: bool
    description: str
    factory: Callable[[Any, Secret | None], ChatProvider]


def _create_ollama(settings: Any, api_key: Secret | None) -> ChatProvider:
    """Return the Ollama adapter for the settings; Ollama uses no API key."""
    # Looked up at call time so the client class can be replaced in tests.
    from coder_ai.core import ollama_client
    from coder_ai.providers.ollama import OllamaProvider

    return OllamaProvider(ollama_client.OllamaClient(model=settings.model,
                                                     base_url=settings.ollama_host))


_PROVIDERS: dict[str, ProviderSpec] = {
    "ollama": ProviderSpec("ollama", "Ollama", local=True, requires_api_key=False,
                           description="local models through Ollama (default)",
                           factory=_create_ollama),
}


def provider_specs() -> list[ProviderSpec]:
    """Return every available provider, the default first."""
    return list(_PROVIDERS.values())


def check_provider_name(name: str) -> str:
    """Return the normalized provider name, or raise UnknownProviderError."""
    normalized = name.strip().lower()
    if normalized not in _PROVIDERS:
        raise UnknownProviderError(f"Unknown provider {name.strip()!r}. Available providers: "
                                   f"{', '.join(_PROVIDERS)}.")
    return normalized


def provider_spec(name: str) -> ProviderSpec:
    """Return the provider's description, or raise UnknownProviderError."""
    return _PROVIDERS[check_provider_name(name)]


def create_provider(settings: Any, credentials: CredentialStore | None = None) -> ChatProvider:
    """Return the provider named in the settings (Ollama by default), without network access.

    A provider that needs an API key gets it from the system credential store; if none is
    stored, MissingCredential is raised. Providers without keys never touch the store, and
    no other provider is ever chosen instead.
    """
    spec = provider_spec(getattr(settings, "provider", DEFAULT_PROVIDER))
    api_key = None
    if spec.requires_api_key:
        if credentials is None:
            from coder_ai.providers.credentials import CredentialStore

            credentials = CredentialStore()
        api_key = credentials.get(spec.id)
        if api_key is None:
            raise MissingCredential(f"{spec.name} needs an API key and none is stored. Save one "
                                    f"with `coder provider key set {spec.id}`.")
    return spec.factory(settings, api_key)


def as_provider(client: Any) -> ChatProvider:
    """Return client as a ChatProvider.

    A ChatProvider is returned unchanged. An object with Ollama's client interface
    (chat_once), such as OllamaClient, is wrapped in the Ollama adapter. Anything else is a
    programming error.
    """
    if isinstance(client, ChatProvider):
        return client
    if hasattr(client, "chat_once"):
        from coder_ai.providers.ollama import OllamaProvider

        return OllamaProvider(client)
    raise TypeError(f"Expected a ChatProvider, got {type(client).__name__}.")
