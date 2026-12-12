"""Phase 6.0: provider egress conformance."""

import unittest

from coder_ai.providers.base import ChatProvider, ProviderCapabilities, ProviderInfo
from coder_ai.providers.conformance import ConformanceError, assert_egress_protected
from coder_ai.providers.egress_gate import EgressGate, EgressGatedProvider, egress_wrap


class _Remote(ChatProvider):
    @property
    def info(self) -> ProviderInfo:
        return ProviderInfo("r", "R", "https://x.example", local=False)

    @property
    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(False, False, True)

    @property
    def model(self) -> str:
        return "m"

    def _chat(self, *args, **kwargs):
        raise NotImplementedError

    def ask(self, prompt: str) -> str:
        return prompt


class ConformanceTests(unittest.TestCase):
    def test_unwrapped_remote_fails(self) -> None:
        with self.assertRaises(ConformanceError):
            assert_egress_protected(_Remote())

    def test_wrapped_remote_passes(self) -> None:
        wrapped = egress_wrap(_Remote(), lambda _v: True)
        assert_egress_protected(wrapped)
        self.assertIsInstance(wrapped, EgressGatedProvider)

    def test_local_skips_wrap(self) -> None:
        class Local(_Remote):
            @property
            def info(self):
                return ProviderInfo("l", "L", "http://127.0.0.1:1", local=True)

        bare = Local()
        self.assertIs(bare, egress_wrap(bare, None))


if __name__ == "__main__":
    unittest.main()