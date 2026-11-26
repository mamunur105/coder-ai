"""Provide communication with the local Ollama API."""

import httpx

DEFAULT_MODEL = "qwen2.5-coder:7b"
DEFAULT_BASE_URL = "http://localhost:11434"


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
        return str(response.json()["version"])

    def list_models(self, timeout: float = 5.0) -> list[str]:
        """Return the names of models installed on the Ollama server."""
        response = httpx.get(f"{self.base_url}/api/tags", timeout=timeout)
        response.raise_for_status()
        return [model["name"] for model in response.json().get("models", [])]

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
