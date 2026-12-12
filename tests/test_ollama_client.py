"""Safety-net tests for the Ollama client."""

import unittest
from unittest import mock

import httpx

import audit_isolation  # noqa: F401  Keeps tests off the real audit journal.

from coder_ai.core.ollama_client import OllamaClient


class OllamaClientTests(unittest.TestCase):
    """Verify request construction and response parsing."""

    def test_chat_sends_expected_payload_and_returns_content(self) -> None:
        """Post a non-streaming chat request and return the message content."""
        response = mock.Mock()
        response.json.return_value = {"message": {"content": "answer"}}

        with mock.patch("coder_ai.core.ollama_client.httpx.post", return_value=response) as post:
            result = OllamaClient(base_url="http://localhost:11434/").chat("hello")

        self.assertEqual(result, "answer")
        post.assert_called_once_with(
            "http://localhost:11434/api/chat",
            json={
                "model": "qwen2.5-coder:7b",
                "messages": [{"role": "user", "content": "hello"}],
                "stream": False,
            },
            timeout=180.0,
        )

    def test_chat_propagates_http_errors(self) -> None:
        """Raise HTTP errors instead of returning a bogus answer."""
        response = mock.Mock()
        response.raise_for_status.side_effect = httpx.HTTPStatusError(
            "404", request=mock.Mock(), response=mock.Mock()
        )

        with mock.patch("coder_ai.core.ollama_client.httpx.post", return_value=response):
            with self.assertRaises(httpx.HTTPStatusError):
                OllamaClient().chat("hello")

    def test_version_queries_version_endpoint(self) -> None:
        """Return the server version from /api/version."""
        response = mock.Mock()
        response.json.return_value = {"version": "0.40.18"}

        with mock.patch("coder_ai.core.ollama_client.httpx.get", return_value=response) as get:
            version = OllamaClient(base_url="http://example:1234").version()

        self.assertEqual(version, "0.40.18")
        get.assert_called_once_with("http://example:1234/api/version", timeout=3.0)

    def test_list_models_returns_model_names(self) -> None:
        """Return the installed model names from /api/tags."""
        response = mock.Mock()
        response.json.return_value = {
            "models": [{"name": "qwen2.5-coder:7b"}, {"name": "llama3:8b"}]
        }

        with mock.patch("coder_ai.core.ollama_client.httpx.get", return_value=response):
            models = OllamaClient().list_models()

        self.assertEqual(models, ["qwen2.5-coder:7b", "llama3:8b"])

    def test_custom_model_and_host_are_used_for_chat(self) -> None:
        """Send chat requests to the configured host with the configured model."""
        response = mock.Mock()
        response.json.return_value = {"message": {"content": "ok"}}

        with mock.patch("coder_ai.core.ollama_client.httpx.post", return_value=response) as post:
            OllamaClient(model="llama3:8b", base_url="http://gpu-box:11434").chat("hi")

        self.assertEqual(post.call_args.args[0], "http://gpu-box:11434/api/chat")
        self.assertEqual(post.call_args.kwargs["json"]["model"], "llama3:8b")


if __name__ == "__main__":
    unittest.main()
