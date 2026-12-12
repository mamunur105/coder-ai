"""Review packets: the only project data sent to an external reviewer (ADR-031)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ReviewPacket:
    """One review request body shown to the user before egress consent."""

    title: str
    body: str
    task_id: str | None = None

    def text(self) -> str:
        """Return the full packet text transferred after redaction."""
        header = f"# Review: {self.title}\n\n"
        return header + self.body.strip() + "\n"