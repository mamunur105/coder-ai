"""Provide communication with the local Ollama API."""

import httpx


class OllamaClient:
    """Communicate with locally hosted Ollama models."""

    def __init__(
        self,
        model: str = "qwen2.5-coder:7b",
        base_url: str = "http://localhost:11434",
    ) -> None:
        """Initialize the Ollama client configuration."""
        self.model = model
        self.base_url = base_url.rstrip("/")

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
