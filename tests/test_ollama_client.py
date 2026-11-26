"""Safety-net tests for the Ollama client."""

import unittest
from unittest import mock

import httpx

from core.ollama_client import OllamaClient


class OllamaClientTests(unittest.TestCase):
    """Verify request construction and response parsing."""

    def test_chat_sends_expected_payload_and_returns_content(self) -> None:
        """Post a non-streaming chat request and return the message content."""
        response = mock.Mock()
        response.json.return_value = {"message": {"content": "answer"}}

        with mock.patch("core.ollama_client.httpx.post", return_value=response) as post:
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

        with mock.patch("core.ollama_client.httpx.post", return_value=response):
            with self.assertRaises(httpx.HTTPStatusError):
                OllamaClient().chat("hello")


if __name__ == "__main__":
    unittest.main()
