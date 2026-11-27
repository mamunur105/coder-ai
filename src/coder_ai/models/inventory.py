"""Build a model inventory from the user's settings, read-only."""

from collections.abc import Collection

from coder_ai.config.settings import ConfigError, resolve_settings
from coder_ai.core.ollama_client import OllamaClient
from coder_ai.models.discovery import discover_models
from coder_ai.models.ollama import detect_ollama, misconfigured_status
from coder_ai.models.schema import STATE_READY, ModelInventory

EXIT_OK = 0
EXIT_UNAVAILABLE = 1
EXIT_CONFIG_ERROR = 2


def collect_inventory(inspect: bool | Collection[str] = True) -> tuple[ModelInventory, int]:
    """Detect Ollama with the configured host and list its models.

    Returns the inventory and an exit code: 0 when Ollama answered and the
    model list was read, 1 when Ollama is unavailable, 2 for invalid config.
    """
    try:
        settings, sources = resolve_settings()
    except ConfigError as error:
        status = misconfigured_status(error)
        return ModelInventory(status, (), complete=False, errors=(str(error),)), EXIT_CONFIG_ERROR

    client = OllamaClient(model=settings.model, base_url=settings.ollama_host)
    status = detect_ollama(settings, sources["ollama_host"], client)
    inventory = discover_models(client, status, inspect)
    ok = status.state == STATE_READY and inventory.complete
    return inventory, EXIT_OK if ok else EXIT_UNAVAILABLE
