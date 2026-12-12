"""Provider conformance helpers (Phase 6.0)."""

from __future__ import annotations

from coder_ai.providers.base import ChatProvider
from coder_ai.providers.egress_gate import EgressGatedProvider, gate_operational, unwrap_egress


class ConformanceError(Exception):
    """A provider adapter failed the conformance suite."""


def assert_egress_protected(provider: ChatProvider) -> None:
    """Require non-local providers to be wrapped in EgressGatedProvider."""
    if provider.info.local:
        return
    if not gate_operational():
        raise ConformanceError("The egress gate is not operational.")
    if not isinstance(provider, EgressGatedProvider):
        raise ConformanceError(
            f"Non-local provider {provider.info.id!r} must be wrapped with egress_wrap().")