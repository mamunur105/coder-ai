"""Token estimates, the model's context window and the configurable context budget."""

import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from coder_ai.config.settings import ConfigError, config_path, reject_secret_keys
from coder_ai.providers.registry import as_provider

# Ollama has used 2048 and later 4096 as its default runtime context; 4096 is
# assumed only when Ollama does not report the real value.
ASSUMED_WINDOW_TOKENS = 4096
DEFAULT_RESPONSE_TOKENS = 1024
MIN_CONTEXT_TOKENS = 1024
MAX_CONTEXT_TOKENS = 1_048_576
# Code averages fewer characters per token than prose; 3 overestimates on purpose.
CHARS_PER_TOKEN = 3
MESSAGE_OVERHEAD_TOKENS = 4

WINDOW_RUNTIME = "runtime"
WINDOW_CONFIGURED = "configured"
WINDOW_ASSUMED = "assumed"


class ContextOverflow(Exception):
    """Raised when the request itself cannot fit in the model's context window."""

    def __init__(self, request_tokens: int, available_tokens: int) -> None:
        """Record the sizes for the error message."""
        super().__init__(
            f"Your message is about {request_tokens:,} tokens, but only about "
            f"{available_tokens:,} tokens are available for it in this model's context "
            "window. It was not sent; please shorten it or split it up.")
        self.request_tokens = request_tokens
        self.available_tokens = available_tokens


def estimate_tokens(text: str) -> int:
    """Return a deliberately high token estimate for text."""
    return -(-len(text) // CHARS_PER_TOKEN) if text else 0


def message_tokens(messages: list[dict[str, Any]]) -> int:
    """Return the estimated tokens for a list of chat messages."""
    return sum(estimate_tokens(str(message.get("content") or "")) + MESSAGE_OVERHEAD_TOKENS
               for message in messages)


def tool_turn_reserved_tokens(
    window_tokens: int,
    system_and_tool_definitions: str,
    response_tokens: int = DEFAULT_RESPONSE_TOKENS,
    tool_result_fraction: float = 0.25,
) -> int:
    """Return how much of the window to hold back for a tool turn.

    Reserves the tool system prompt and serialized tool definitions, plus a fraction of what
    is still free after the model's reply allowance. The fraction applies to the remainder,
    not the full window, so growing the tool list does not double-count against context.
    """
    response = min(response_tokens, window_tokens // 4)
    fixed = estimate_tokens(system_and_tool_definitions)
    remaining = max(0, window_tokens - response - fixed)
    return fixed + int(remaining * tool_result_fraction)


@dataclass(frozen=True)
class ContextSettings:
    """The optional [context] section of config.toml."""

    max_tokens: int | None = None
    response_tokens: int = DEFAULT_RESPONSE_TOKENS


def read_context_settings(path: Path | None = None) -> ContextSettings:
    """Read the [context] table from config.toml; raise ConfigError if it is invalid."""
    path = config_path() if path is None else path
    if not path.is_file():
        return ContextSettings()
    try:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"Invalid TOML in {path}: {error}") from error
    except OSError as error:
        raise ConfigError(f"Cannot read {path}: {error}") from error
    reject_secret_keys(data, path)
    section = data.get("context", {})
    if not isinstance(section, dict):
        raise ConfigError(f"{path}: [context] must be a table.")
    values: dict[str, int] = {}
    for key, low in (("max_tokens", MIN_CONTEXT_TOKENS), ("response_tokens", 256)):
        if key in section:
            value = section[key]
            if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= MAX_CONTEXT_TOKENS:
                raise ConfigError(f"{path}: context.{key} must be a whole number from {low} "
                                  f"to {MAX_CONTEXT_TOKENS}.")
            values[key] = value
    settings = ContextSettings(**values)
    if settings.max_tokens is not None and settings.response_tokens * 2 > settings.max_tokens:
        raise ConfigError(f"{path}: context.response_tokens must be at most half of context.max_tokens.")
    return settings


@dataclass(frozen=True)
class ContextWindow:
    """How many tokens the model can take, and how that number is known."""

    tokens: int
    source: str
    detail: str
    runtime_tokens: int | None = None
    model_max_tokens: int | None = None

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible dictionary."""
        return {"tokens": self.tokens, "source": self.source, "detail": self.detail,
                "runtime_tokens": self.runtime_tokens, "model_max_tokens": self.model_max_tokens}


def runtime_context(provider: Any, model: str) -> int | None:
    """Return the context length the provider reports for the loaded model, if it does."""
    return as_provider(provider).runtime_context(model)


def model_max_context(provider: Any, model: str) -> int | None:
    """Return the model's maximum context as the provider reports it, if it does."""
    return as_provider(provider).max_context(model)


def resolve_window(runtime: int | None, model_max: int | None,
                   settings: ContextSettings, provider: str = "the provider") -> ContextWindow:
    """Choose the usable window; never larger than what the provider is known to use."""
    configured = settings.max_tokens
    if runtime:
        tokens = min(runtime, configured) if configured else runtime
        detail = f"{provider} reports a runtime context of {runtime:,} tokens for the loaded model"
        if configured and configured < runtime:
            detail += f"; your context.max_tokens limits it to {configured:,}"
        return ContextWindow(tokens, WINDOW_RUNTIME, detail + ".", runtime, model_max)
    if configured:
        tokens = min(configured, model_max) if model_max else configured
        return ContextWindow(tokens, WINDOW_CONFIGURED,
                             f"Using context.max_tokens ({tokens:,}). {provider} has not reported "
                             "the runtime context, so this is not verified; if it is larger than "
                             f"{provider}'s setting, {provider} may cut the start of the prompt.",
                             None, model_max)
    tokens = min(ASSUMED_WINDOW_TOKENS, model_max) if model_max else ASSUMED_WINDOW_TOKENS
    return ContextWindow(tokens, WINDOW_ASSUMED,
                         f"{provider} has not reported the runtime context (the model may not be "
                         f"loaded yet), so a conservative {tokens:,} tokens is assumed.",
                         None, model_max)
