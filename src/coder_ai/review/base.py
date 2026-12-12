"""ReviewProvider contract (separate from ChatProvider, ADR-031 A2)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from coder_ai.review.findings import ReviewFindings
from coder_ai.review.packet import ReviewPacket


@dataclass(frozen=True)
class ReviewAvailability:
    """Whether an external reviewer can run."""

    available: bool
    reason: str = ""
    cli_version: str | None = None


@dataclass(frozen=True)
class ReviewResult:
    """Outcome of one external review invocation."""

    findings: ReviewFindings
    duration_seconds: float
    cli_version: str | None = None


class ReviewerError(Exception):
    """The reviewer could not complete."""


class ReviewProvider(ABC):
    """External read-only reviewer; never mutates the project."""

    @property
    @abstractmethod
    def provider_id(self) -> str:
        """Stable provider id for audit and egress."""

    @abstractmethod
    def availability(self) -> ReviewAvailability:
        """Return whether this reviewer is enabled on this machine."""

    @abstractmethod
    def review(self, packet: ReviewPacket) -> ReviewResult:
        """Run one review after egress consent (caller or adapter enforces gate)."""