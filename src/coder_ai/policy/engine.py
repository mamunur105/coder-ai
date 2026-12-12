"""The policy engine for tool calls (ADR-022, Phase 4.1).

Rules are defined here, in code. Nothing a model writes, no tool argument, project file,
environment variable or configuration value is an input: a decision depends only on the
registered tool's permission level and destructive flag, and on whether a person can approve.
Any failure to decide is a denial (fail closed).

An approval authorizes exactly one call. ApprovalGrant ties it to a fingerprint of that call
and can be used once; the fingerprint is kept in memory only and never recorded.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Any

# Recorded with every decision, so rule changes can be told apart in the audit journal.
POLICY_VERSION = 1

# Permission levels, by value (coder_ai.tools.permissions.PermissionLevel). The engine uses
# the values so it does not depend on the tools package.
READ_ONLY = "read_only"
WRITE = "write_requires_approval"
COMMAND = "command_requires_approval"
EXTERNAL = "external_requires_approval"


class Outcome(str, Enum):
    """What happens to a call."""

    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


class Confirmation(str, Enum):
    """How an Ask decision must be confirmed by the person."""

    NONE = "none"
    TYPED = "typed"


class Reason(str, Enum):
    """The closed set of reasons a decision can give (ADR-022, P4)."""

    READ_ONLY = "read_only"
    WRITE_REQUIRES_APPROVAL = "write_requires_approval"
    COMMAND_REQUIRES_APPROVAL = "command_requires_approval"
    DESTRUCTIVE_REQUIRES_CONFIRMATION = "destructive_requires_confirmation"
    NO_APPROVER = "no_approver"
    EGRESS_GATE_UNAVAILABLE = "egress_gate_unavailable"
    EXTERNAL_REQUIRES_APPROVAL = "external_requires_approval"
    UNKNOWN_PERMISSION = "unknown_permission"
    POLICY_ERROR = "policy_error"


# The outcome each reason belongs to; a Decision with any other pairing is invalid.
_REASON_OUTCOME = {
    Reason.READ_ONLY: Outcome.ALLOW,
    Reason.WRITE_REQUIRES_APPROVAL: Outcome.ASK,
    Reason.COMMAND_REQUIRES_APPROVAL: Outcome.ASK,
    Reason.DESTRUCTIVE_REQUIRES_CONFIRMATION: Outcome.ASK,
    Reason.NO_APPROVER: Outcome.DENY,
    Reason.EGRESS_GATE_UNAVAILABLE: Outcome.DENY,
    Reason.EXTERNAL_REQUIRES_APPROVAL: Outcome.ASK,
    Reason.UNKNOWN_PERMISSION: Outcome.DENY,
    Reason.POLICY_ERROR: Outcome.DENY,
}

# What the person (and the model) is told; never includes arguments or internal detail.
_MESSAGES = {
    Reason.READ_ONLY: "Allowed: this tool only reads.",
    Reason.WRITE_REQUIRES_APPROVAL: "This tool changes files and needs your approval.",
    Reason.COMMAND_REQUIRES_APPROVAL: "This tool runs a command and needs your approval.",
    Reason.DESTRUCTIVE_REQUIRES_CONFIRMATION: "This action is destructive. Type 'approve' to "
                                              "confirm.",
    Reason.NO_APPROVER: "Not run: this action needs approval and nobody can approve it here.",
    Reason.EGRESS_GATE_UNAVAILABLE: "Not run: sending data outside this computer is not "
                                    "supported yet.",
    Reason.EXTERNAL_REQUIRES_APPROVAL: "This tool sends data outside this computer and needs "
                                       "your approval.",
    Reason.UNKNOWN_PERMISSION: "Not run: this tool's permission is not recognised.",
    Reason.POLICY_ERROR: "Not run: the permission check failed.",
}


def message(reason: Reason) -> str:
    """Return the plain-language explanation of a reason."""
    return _MESSAGES[reason]


@dataclass(frozen=True)
class PolicyRequest:
    """The trusted facts a decision is based on; none comes from model output."""

    tool: str
    permission: str
    destructive: bool
    approver_available: bool


@dataclass(frozen=True)
class Decision:
    """A policy decision: outcome, reason and, for Ask, the confirmation required."""

    outcome: Outcome
    reason: Reason
    confirmation: Confirmation = Confirmation.NONE

    def __post_init__(self) -> None:
        """Reject combinations the rules never produce, so a bad decision cannot pass."""
        if not isinstance(self.outcome, Outcome) or not isinstance(self.reason, Reason) \
                or not isinstance(self.confirmation, Confirmation):
            raise ValueError("A decision needs an Outcome, a Reason and a Confirmation.")
        if _REASON_OUTCOME[self.reason] is not self.outcome:
            raise ValueError(f"Reason {self.reason.value} does not belong to "
                             f"{self.outcome.value}.")
        if self.confirmation is Confirmation.TYPED and self.outcome is not Outcome.ASK:
            raise ValueError("Only an Ask decision can require typed confirmation.")

    @property
    def message(self) -> str:
        """Return the plain-language explanation of this decision."""
        return message(self.reason)


DENY_ERROR = Decision(Outcome.DENY, Reason.POLICY_ERROR)


def decide(request: PolicyRequest) -> Decision:
    """Apply the code-defined rules (policy version 1) to one tool call.

    Read-only tools are allowed. Tools that would send data off this computer are denied
    until the egress gate exists (Phase 6.0). Write and command tools need a person's
    approval, with typed confirmation when destructive, and are denied when nobody can
    approve. Anything else is denied.
    """
    if request.permission == READ_ONLY and not request.destructive:
        return Decision(Outcome.ALLOW, Reason.READ_ONLY)
    if request.permission == EXTERNAL:
        from coder_ai.providers.egress_gate import gate_operational

        if not gate_operational():
            return Decision(Outcome.DENY, Reason.EGRESS_GATE_UNAVAILABLE)
        if not request.approver_available:
            return Decision(Outcome.DENY, Reason.NO_APPROVER)
        return Decision(Outcome.ASK, Reason.EXTERNAL_REQUIRES_APPROVAL)
    if request.permission not in (WRITE, COMMAND):
        return Decision(Outcome.DENY, Reason.UNKNOWN_PERMISSION)
    if not request.approver_available:
        return Decision(Outcome.DENY, Reason.NO_APPROVER)
    if request.destructive:
        return Decision(Outcome.ASK, Reason.DESTRUCTIVE_REQUIRES_CONFIRMATION,
                        Confirmation.TYPED)
    reason = (Reason.WRITE_REQUIRES_APPROVAL if request.permission == WRITE
              else Reason.COMMAND_REQUIRES_APPROVAL)
    return Decision(Outcome.ASK, reason)


Rules = Callable[[PolicyRequest], Decision]


def evaluate(request: PolicyRequest, rules: Rules = decide) -> Decision:
    """Return the rules' decision, or a policy_error denial if deciding fails in any way."""
    try:
        if not isinstance(request, PolicyRequest) or not isinstance(request.tool, str) \
                or not isinstance(request.permission, str) \
                or not isinstance(request.destructive, bool) \
                or not isinstance(request.approver_available, bool):
            return DENY_ERROR
        decision = rules(request)
    except Exception:  # Fail closed: a bug in the rules must never allow anything.
        return DENY_ERROR
    return decision if isinstance(decision, Decision) else DENY_ERROR


def action_fingerprint(tool: str, permission: str, destructive: bool,
                       arguments: Mapping[str, Any]) -> str:
    """Return a SHA-256 fingerprint of one exact call (never stored or recorded).

    Raises TypeError or ValueError if the arguments cannot be represented exactly.
    """
    canonical = json.dumps({"policy_version": POLICY_VERSION, "tool": tool,
                            "permission": permission, "destructive": destructive,
                            "arguments": dict(arguments)},
                           sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                           allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class GrantError(Exception):
    """Raised when an approval is used twice or for a different call."""


class ApprovalGrant:
    """One person's approval of one exact call; it can be used once (ADR-022, P9/P10)."""

    __slots__ = ("_fingerprint", "_used")

    def __init__(self, fingerprint: str) -> None:
        """Bind the approval to the fingerprint of the approved call."""
        self._fingerprint = fingerprint
        self._used = False

    def __repr__(self) -> str:
        """Describe the grant without revealing its fingerprint."""
        return f"ApprovalGrant(used={self._used})"

    @property
    def used(self) -> bool:
        """Return True once the grant has been consumed."""
        return self._used

    def consume(self, fingerprint: str) -> None:
        """Use the grant for the call with this fingerprint, or raise GrantError."""
        if self._used:
            raise GrantError("This approval was already used.")
        self._used = True
        if not hmac.compare_digest(self._fingerprint, fingerprint):
            raise GrantError("This approval was given for a different action.")
