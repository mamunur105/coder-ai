"""Select and create the configured provider. Creating a provider never contacts it."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from coder_ai.providers.base import ChatProvider, MissingCredential

if TYPE_CHECKING:
    from coder_ai.providers.credentials import CredentialStore, Secret

DEFAULT_PROVIDER = "ollama"
# Provider ids are lower-case letters and digits, so each maps to one distinct key variable.
PROVIDER_ID_PATTERN = re.compile(r"[a-z][a-z0-9]*")
# Providers that are implemented.
PROVIDER_NAMES = ("ollama", "openai")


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

    def __post_init__(self) -> None:
        """Require an id of lower-case letters and digits, so names and variables never clash."""
        if not PROVIDER_ID_PATTERN.fullmatch(self.id):
            raise ValueError(f"Provider id {self.id!r} must be lower-case letters and digits.")


def _create_openai(settings: Any, api_key: Secret | None) -> ChatProvider:
    """Return the OpenAI adapter; an API key is required (D-002)."""
    from coder_ai.providers.openai import DEFAULT_MODEL, OpenAIProvider

    if api_key is None:
        raise MissingCredential("OpenAI needs an API key and none is stored.")
    model = getattr(settings, "model", "") or DEFAULT_MODEL
    return OpenAIProvider(api_key, model=model)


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
    "openai": ProviderSpec("openai", "OpenAI", local=False, requires_api_key=True,
                           description="OpenAI API (cloud; egress consent required)",
                           factory=_create_openai),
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


def create_provider(settings: Any, credentials: CredentialStore | None = None,
                    environ: Mapping[str, str] | None = None) -> ChatProvider:
    """Return the provider named in the settings (Ollama by default), without network access.

    A provider that needs an API key gets it from the OS credential store or, only if the
    store has none, from its CODER_AI_<PROVIDER>_API_KEY variable (D-002); if neither has
    one, MissingCredential is raised. Store failures propagate. Providers without keys never
    touch either source, and no other provider is ever chosen instead. The provider is
    wrapped in an AuditedProvider, so its model requests are recorded in the audit journal.
    """
    spec = provider_spec(getattr(settings, "provider", DEFAULT_PROVIDER))
    api_key = None
    if spec.requires_api_key:
        if credentials is None:
            from coder_ai.providers.credentials import CredentialStore

            credentials = CredentialStore()
        from coder_ai.providers.credentials import env_var_name

        resolved = credentials.resolve(spec.id, environ)
        if resolved is None:
            raise MissingCredential(f"{spec.name} needs an API key and none is stored. Save one "
                                    f"with `coder provider key set {spec.id}`, or set "
                                    f"{env_var_name(spec.id)}.")
        api_key = resolved.secret
    from coder_ai.providers.audited import audited
    from coder_ai.providers import egress_gate

    provider = egress_gate.egress_wrap(spec.factory(settings, api_key),
                                       egress_gate.egress_approver())
    return audited(provider)


def as_provider(client: Any) -> ChatProvider:
    """Return client as a ChatProvider.

    A ChatProvider is returned unchanged. An object with Ollama's client interface
    (chat_once), such as OllamaClient, is wrapped in the Ollama adapter and, like every
    provider CODER AI creates, in an AuditedProvider. Anything else is a programming error.
    """
    if isinstance(client, ChatProvider):
        return client
    if hasattr(client, "chat_once"):
        from coder_ai.providers.audited import audited
        from coder_ai.providers.ollama import OllamaProvider

        return audited(OllamaProvider(client))
    raise TypeError(f"Expected a ChatProvider, got {type(client).__name__}.")
