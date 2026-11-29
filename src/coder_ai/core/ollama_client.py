"""Provide communication with the local Ollama API."""

import json
from collections.abc import Iterator
from typing import Any

import httpx

DEFAULT_MODEL = "qwen2.5-coder:7b"
DEFAULT_BASE_URL = "http://localhost:11434"


def _json_object(response: httpx.Response, endpoint: str) -> dict[str, Any]:
    """Return the response body as a JSON object, raising ValueError otherwise."""
    data = response.json()
    if not isinstance(data, dict):
        raise ValueError(f"Malformed {endpoint} response: expected a JSON object")
    return data


class OllamaClient:
    """Communicate with locally hosted Ollama models."""

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        base_url: str = DEFAULT_BASE_URL,
    ) -> None:
        """Initialize the Ollama client configuration."""
        self.model = model
        self.base_url = base_url.rstrip("/")

    def version(self, timeout: float = 3.0) -> str:
        """Return the Ollama server version, raising if it is unreachable."""
        response = httpx.get(f"{self.base_url}/api/version", timeout=timeout)
        response.raise_for_status()
        version = _json_object(response, "/api/version").get("version")
        if not isinstance(version, str) or not version.strip():
            raise ValueError("Malformed /api/version response: no version string")
        return version.strip()

    def tags(self, timeout: float = 5.0) -> dict[str, Any]:
        """Return the raw /api/tags response listing installed models."""
        response = httpx.get(f"{self.base_url}/api/tags", timeout=timeout)
        response.raise_for_status()
        return _json_object(response, "/api/tags")

    def ps(self, timeout: float = 2.0) -> dict[str, Any]:
        """Return the raw /api/ps response listing loaded models; read-only."""
        response = httpx.get(f"{self.base_url}/api/ps", timeout=timeout)
        response.raise_for_status()
        return _json_object(response, "/api/ps")

    def list_models(self, timeout: float = 5.0) -> list[str]:
        """Return the names of models installed on the Ollama server."""
        return [model["name"] for model in self.tags(timeout).get("models", [])]

    def chat_once(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        options: dict[str, Any] | None = None,
        timeout: float = 180.0,
        model: str | None = None,
        keep_alive: str | int | None = None,
        format: str | dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Send one non-streaming chat request and return the reply message.

        format asks Ollama for JSON output matching a schema; the reply must still be validated.
        """
        payload: dict[str, Any] = {"model": model or self.model, "messages": messages,
                                   "stream": False}
        if format is not None:
            payload["format"] = format
        if keep_alive is not None:
            payload["keep_alive"] = keep_alive
        if tools:
            payload["tools"] = tools
        if options:
            payload["options"] = options
        response = httpx.post(f"{self.base_url}/api/chat", json=payload, timeout=timeout)
        response.raise_for_status()
        message = _json_object(response, "/api/chat").get("message")
        if not isinstance(message, dict):
            raise ValueError("Malformed /api/chat response: no message")
        return message

    def pull(self, name: str, stall_timeout: float = 300.0) -> Iterator[dict[str, Any]]:
        """Download one model through the local Ollama API, yielding progress events.

        Only call this after the user has explicitly agreed to the download.
        """
        timeout = httpx.Timeout(10.0, read=stall_timeout)
        with httpx.stream("POST", f"{self.base_url}/api/pull",
                          json={"model": name, "stream": True}, timeout=timeout) as response:
            if response.status_code >= 400:
                response.read()
            response.raise_for_status()
            for line in response.iter_lines():
                if line.strip():
                    event = json.loads(line)
                    if not isinstance(event, dict):
                        raise ValueError("Malformed /api/pull progress event")
                    yield event

    def show(self, name: str, timeout: float = 10.0) -> dict[str, Any]:
        """Return the raw /api/show metadata for one model; read-only."""
        response = httpx.post(
            f"{self.base_url}/api/show",
            json={"model": name},
            timeout=timeout,
        )
        response.raise_for_status()
        return _json_object(response, "/api/show")

    def chat(self, prompt: str) -> str:
        """Send a prompt to Ollama and return the model response."""
        payload = {
            "model": self.model,
            "messages": [
                {
                    "role": "user",
                    "content": prompt,
                }
            ],
            "stream": False,
        }

        response = httpx.post(
            f"{self.base_url}/api/chat",
            json=payload,
            timeout=180.0,
        )

        response.raise_for_status()

        result = response.json()
        return result["message"]["content"]
