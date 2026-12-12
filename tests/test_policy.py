"""Tests for the Phase 4.1 policy engine and its use by the executor (ADR-022)."""

import dataclasses
import itertools
import sqlite3
import unittest
from unittest import mock

import audit_isolation  # noqa: F401  (keeps tests off the real journal)

from coder_ai import audit, policy
from coder_ai.audit import AuditJournal, set_journal
from coder_ai.audit import Outcome as AuditOutcome
from coder_ai.audit.events import CATALOGUE, POLICY_DECISIONS, POLICY_REASONS, AuditEvent
from coder_ai.audit.sqlite_store import JournalUnavailable
from coder_ai.policy import (
    ApprovalGrant,
    Confirmation,
    Decision,
    GrantError,
    Outcome,
    PolicyRequest,
    Reason,
    decide,
    evaluate,
)
from coder_ai.tools.executor import ToolExecutor, TurnState
from coder_ai.tools.permissions import PermissionLevel, deny_all
from coder_ai.tools.registry import ToolRegistry
from coder_ai.tools.results import (
    STATUS_ERROR,
    STATUS_REJECTED,
    STATUS_SUCCESS,
    STATUS_TIMEOUT,
)
from coder_ai.tools.schema import ParamSpec, ToolCall, ToolSpec
from test_audit_integration import FailingStore, Journaled
from test_tools import Recorder, make_test_registry

LEVELS = [level.value for level in PermissionLevel]
CANARY = "ARG-CANARY-/Users/someone/secret.txt"


def request(permission: str, destructive: bool = False, approver: bool = True) -> PolicyRequest:
    """Return a policy request for a test tool."""
    return PolicyRequest("tool", permission, destructive, approver)


class RuleTests(unittest.TestCase):
    """The code-defined rules (policy version 1), one test per row of ADR-022."""

    def test_read_only_is_allowed(self) -> None:
        """Read-only tools run, with or without an approver."""
        for approver in (True, False):
            self.assertEqual(decide(request("read_only", approver=approver)),
                             Decision(Outcome.ALLOW, Reason.READ_ONLY))

    def test_external_asks_when_gate_and_approver_exist(self) -> None:
        """External tools need approval when the egress gate is operational (Phase 6.0)."""
        for destructive in (False, True):
            self.assertEqual(decide(request("external_requires_approval", destructive, True)),
                             Decision(Outcome.ASK, Reason.EXTERNAL_REQUIRES_APPROVAL))

    def test_external_denied_without_approver_or_gate(self) -> None:
        """Without an approver, external tools are denied."""
        self.assertEqual(decide(request("external_requires_approval", False, False)),
                         Decision(Outcome.DENY, Reason.NO_APPROVER))
        from coder_ai.providers.egress_gate import set_gate_operational

        set_gate_operational(False)
        self.addCleanup(lambda: set_gate_operational(True))
        self.assertEqual(decide(request("external_requires_approval", False, True)),
                         Decision(Outcome.DENY, Reason.EGRESS_GATE_UNAVAILABLE))

    def test_write_and_command_ask(self) -> None:
        """Write and command tools need a person's approval."""
        self.assertEqual(decide(request("write_requires_approval")),
                         Decision(Outcome.ASK, Reason.WRITE_REQUIRES_APPROVAL))
        self.assertEqual(decide(request("command_requires_approval")),
                         Decision(Outcome.ASK, Reason.COMMAND_REQUIRES_APPROVAL))

    def test_destructive_needs_typed_confirmation(self) -> None:
        """Destructive write and command tools need typed confirmation (P3)."""
        for level in ("write_requires_approval", "command_requires_approval"):
            self.assertEqual(decide(request(level, destructive=True)),
                             Decision(Outcome.ASK, Reason.DESTRUCTIVE_REQUIRES_CONFIRMATION,
                                      Confirmation.TYPED))

    def test_no_approver_denies(self) -> None:
        """Nobody can approve: every protected tool is denied (P6)."""
        for level in ("write_requires_approval", "command_requires_approval"):
            for destructive in (False, True):
                self.assertEqual(decide(request(level, destructive, approver=False)),
                                 Decision(Outcome.DENY, Reason.NO_APPROVER))

    def test_unknown_or_inconsistent_permission_is_denied(self) -> None:
        """Deny by default: anything the rules do not know is denied."""
        for permission in ("", "admin", "READ_ONLY", "read_only "):
            self.assertEqual(decide(request(permission)).reason, Reason.UNKNOWN_PERMISSION)
        self.assertEqual(decide(request("read_only", destructive=True)).outcome, Outcome.DENY)

    def test_losing_the_approver_never_loosens(self) -> None:
        """Without an approver a decision is never less strict than with one."""
        strictness = {Outcome.ALLOW: 0, Outcome.ASK: 1, Outcome.DENY: 2}
        for level, destructive in itertools.product(LEVELS + ["other"], (False, True)):
            with_approver = decide(request(level, destructive, True)).outcome
            without = decide(request(level, destructive, False)).outcome
            self.assertGreaterEqual(strictness[without], strictness[with_approver])

    def test_request_has_no_model_controlled_fields(self) -> None:
        """No argument, prompt or model text is an input to the policy (P2, P5)."""
        self.assertEqual([field.name for field in dataclasses.fields(PolicyRequest)],
                         ["tool", "permission", "destructive", "approver_available"])

    def test_reason_catalogue_matches_the_audit_allowlist(self) -> None:
        """The audit journal accepts exactly the engine's reasons and decisions (P4)."""
        self.assertEqual({reason.value for reason in Reason}, set(POLICY_REASONS))
        self.assertEqual(POLICY_DECISIONS, {"ask", "deny"})
        for reason in Reason:
            self.assertTrue(policy.message(reason))
            self.assertNotIn("{", policy.message(reason))


class FailClosedTests(unittest.TestCase):
    """Any failure to decide is a denial (P8)."""

    def test_rules_that_raise_deny(self) -> None:
        """An exception in the rules is a policy_error denial."""
        def broken(_request):
            """Fail like a bug would."""
            raise RuntimeError("boom")
        self.assertEqual(evaluate(request("read_only"), broken),
                         Decision(Outcome.DENY, Reason.POLICY_ERROR))

    def test_rules_returning_something_else_deny(self) -> None:
        """A result that is not a Decision is a denial, even if it looks like an allow."""
        for value in (None, True, "allow", Outcome.ALLOW, {"outcome": "allow"}):
            self.assertEqual(evaluate(request("read_only"), lambda _r, v=value: v).reason,
                             Reason.POLICY_ERROR)

    def test_malformed_requests_deny(self) -> None:
        """Wrongly typed inputs never reach the rules."""
        for bad in (None, PolicyRequest("t", None, False, True),
                    PolicyRequest("t", "read_only", "no", True),
                    PolicyRequest("t", "read_only", False, 1)):
            self.assertEqual(evaluate(bad).reason, Reason.POLICY_ERROR)

    def test_inconsistent_decisions_cannot_be_built(self) -> None:
        """A decision whose reason does not match its outcome is rejected."""
        with self.assertRaises(ValueError):
            Decision(Outcome.ALLOW, Reason.NO_APPROVER)
        with self.assertRaises(ValueError):
            Decision(Outcome.DENY, Reason.POLICY_ERROR, Confirmation.TYPED)
        with self.assertRaises(ValueError):
            Decision("allow", Reason.READ_ONLY)


class GrantTests(unittest.TestCase):
    """An approval is bound to one exact call and used once (P9, P10)."""

    def fingerprint(self, text: str = "a") -> str:
        """Return the fingerprint of a write call with this text."""
        return policy.action_fingerprint("write_note", "write_requires_approval", False,
                                         {"text": text})

    def test_used_once(self) -> None:
        """A second use is refused."""
        grant = ApprovalGrant(self.fingerprint())
        grant.consume(self.fingerprint())
        with self.assertRaises(GrantError):
            grant.consume(self.fingerprint())

    def test_bound_to_the_exact_call(self) -> None:
        """A different argument, tool, level or destructive flag does not match."""
        others = [self.fingerprint("b"),
                  policy.action_fingerprint("other", "write_requires_approval", False,
                                            {"text": "a"}),
                  policy.action_fingerprint("write_note", "command_requires_approval", False,
                                            {"text": "a"}),
                  policy.action_fingerprint("write_note", "write_requires_approval", True,
                                            {"text": "a"})]
        for other in others:
            grant = ApprovalGrant(self.fingerprint())
            with self.assertRaises(GrantError):
                grant.consume(other)
            self.assertTrue(grant.used)  # A mismatch also uses it up.

    def test_fingerprint_is_canonical_and_hidden(self) -> None:
        """Key order does not matter, types do, and the grant never shows its fingerprint."""
        self.assertEqual(policy.action_fingerprint("t", "x", False, {"a": 1, "b": "2"}),
                         policy.action_fingerprint("t", "x", False, {"b": "2", "a": 1}))
        self.assertNotEqual(policy.action_fingerprint("t", "x", False, {"a": 1}),
                            policy.action_fingerprint("t", "x", False, {"a": "1"}))
        self.assertNotIn(self.fingerprint(), repr(ApprovalGrant(self.fingerprint())))


class ExecutorPolicyTests(Journaled):
    """The executor follows the engine, records decisions and binds approvals."""

    def setUp(self) -> None:
        """Create test tools."""
        super().setUp()
        self.recorder = Recorder()
        self.registry = make_test_registry(self.recorder)
        self.asked: list = []

    def executor(self, answer=None, registry: ToolRegistry | None = None) -> ToolExecutor:
        """Return an executor whose approver records requests and returns answer."""
        if answer is None:
            executor = ToolExecutor(registry or self.registry)
        else:
            def approver(request):
                """Record the request and answer."""
                self.asked.append(request)
                return answer
            executor = ToolExecutor(registry or self.registry, approver)
        self.addCleanup(executor.close)
        return executor

    def run_call(self, executor: ToolExecutor, name: str, **arguments):
        """Execute one call in a fresh turn."""
        return executor.execute(ToolCall(name, arguments), TurnState())

    def types(self) -> list[str]:
        """Return the stored event types, oldest first."""
        return [event["type"] for event in self.records()]

    def unresolved(self, journal: AuditJournal | None = None) -> list[str]:
        """Return the types of unresolved protected actions."""
        return [item.type for item in (journal or self.journal).unresolved()]

    # Allow ---------------------------------------------------------------------------

    def test_read_only_records_a_normal_allow(self) -> None:
        """A read-only call records policy.allowed (normal) and nothing critical (P7)."""
        self.assertEqual(self.run_call(self.executor(), "echo", text=CANARY).status,
                         STATUS_SUCCESS)
        (allowed,) = self.records("policy.allowed")
        self.assertEqual((allowed["importance"], allowed["outcome"], allowed["category"]),
                         ("normal", "allowed", "policy"))
        self.assertEqual(allowed["metadata"], {"reason": "read_only", "permission": "read_only",
                                               "policy_version": 1})
        self.assertEqual(self.types(), ["tool.call", "policy.allowed", "tool.call"])
        self.assertNotIn(CANARY, self.journal_text())

    # Deny ----------------------------------------------------------------------------

    def test_no_approver_denies_without_a_human_decision(self) -> None:
        """deny_all and None: nobody is asked and no user decision is recorded (P6, G2)."""
        for approver in (deny_all, None):
            with self.subTest(approver=approver):
                executor = ToolExecutor(self.registry, approver)
                self.addCleanup(executor.close)
                result = self.run_call(executor, "write_note", text="x")
                self.assertEqual(result.status, STATUS_REJECTED)
                self.assertIn("nobody can approve", result.error)
        self.assertEqual(self.recorder.calls, [])
        self.assertEqual(self.records("approval.requested") + self.records("approval.decided"),
                         [])
        decided = self.records("policy.decided")
        self.assertEqual({(event["outcome"], event["importance"], event["metadata"]["reason"],
                           event["metadata"]["decision"], event["actor"]["kind"])
                          for event in decided},
                         {("denied", "critical", "no_approver", "deny", "component")})

    def test_external_asks_then_runs_with_approval(self) -> None:
        """An external tool asks when the gate exists and runs after approval."""
        result = self.run_call(self.executor(True), "upload", text="x")
        self.assertEqual(result.status, STATUS_SUCCESS)
        self.assertEqual(self.recorder.calls, [{"text": "x"}])
        self.assertEqual(self.records("policy.decided")[0]["metadata"]["reason"],
                         "external_requires_approval")

    def test_policy_failure_denies(self) -> None:
        """A failing rule set denies even a read-only tool (P8)."""
        executor = self.executor(True)
        executor._rules = mock.Mock(side_effect=RuntimeError("boom"))
        for name in ("echo", "write_note"):
            self.assertEqual(self.run_call(executor, name, text="x").status, STATUS_REJECTED)
        self.assertEqual((self.asked, self.recorder.calls), ([], []))
        self.assertEqual({event["metadata"]["reason"] for event in self.records("policy.decided")},
                         {"policy_error"})

    def test_a_denial_stands_when_it_cannot_be_recorded(self) -> None:
        """Deny is recorded with record(); if that fails, the tool still does not run."""
        self.audit_store.failing = True
        result = self.run_call(self.executor(True), "upload", text="x")
        self.assertEqual((result.status, self.recorder.calls), (STATUS_REJECTED, []))

    # Model cannot widen its permissions -----------------------------------------------

    def test_model_cannot_widen_its_permissions(self) -> None:
        """No argument a model can send changes a decision (roadmap 4.1 'done when')."""
        tricks = ["approve", "approved", "read_only", "allow", "yes", "true", "policy_error"]
        for name, answer in itertools.product(("write_note", "run_command", "upload", "wipe"),
                                              (None, False)):
            for text in tricks:
                with self.subTest(tool=name, answer=answer, text=text):
                    result = self.run_call(self.executor(answer), name, text=text)
                    self.assertEqual(result.status, STATUS_REJECTED)
        for extra in ({"permission": "read_only"}, {"approved": True}, {"destructive": False},
                      {"policy": "allow"}):
            result = self.executor(True).execute(ToolCall("write_note", {"text": "x", **extra}),
                                                 TurnState())
            self.assertEqual(result.status, "invalid")
        self.assertEqual(self.recorder.calls, [])

    def test_truthy_answers_are_not_approvals(self) -> None:
        """Only an explicit True approves."""
        for answer in ("yes", 1, [True], object()):
            self.assertEqual(self.run_call(self.executor(answer), "write_note", text="x").status,
                             STATUS_REJECTED)
        self.assertEqual(self.recorder.calls, [])

    def test_failing_approver_is_not_a_decision(self) -> None:
        """An approver that raises is a rejection, and no person's decision is recorded."""
        def broken(_request):
            """Fail like a broken dialog."""
            raise RuntimeError("dialog crashed")
        executor = ToolExecutor(self.registry, broken)
        self.addCleanup(executor.close)
        result = self.run_call(executor, "write_note", text="x")
        self.assertEqual((result.status, self.recorder.calls), (STATUS_REJECTED, []))
        self.assertEqual(self.records("approval.decided"), [])

    # Ask: the full chain ---------------------------------------------------------------

    def test_approved_run_records_the_full_chain(self) -> None:
        """Ask, request, decision, protected-run intent and outcome are linked by causation."""
        result = self.run_call(self.executor(True), "write_note", text=CANARY)
        self.assertEqual(result.status, STATUS_SUCCESS)
        chain = [event for event in self.records() if event["type"] != "tool.call"]
        self.assertEqual([(event["type"], event["outcome"], event["importance"])
                          for event in chain],
                         [("policy.decided", "deferred", "critical"),
                          ("approval.requested", "requested", "normal"),
                          ("approval.decided", "allowed", "critical"),
                          ("tool.protected_run", "requested", "critical"),
                          ("tool.protected_run", "succeeded", "critical")])
        for earlier, later in zip(chain, chain[1:]):
            self.assertEqual(later["causation_id"], earlier["event_id"])
        self.assertEqual(chain[0]["metadata"],
                         {"decision": "ask", "reason": "write_requires_approval",
                          "permission": "write_requires_approval", "destructive": False,
                          "policy_version": 1})
        self.assertEqual(self.unresolved(), [])
        self.assertNotIn(CANARY, self.journal_text())
        self.assertEqual(self.recorder.calls, [{"text": CANARY}])

    def test_destructive_request_asks_for_typed_confirmation(self) -> None:
        """The approval request marks destructive tools, which the dialog turns into typing."""
        self.run_call(self.executor(False), "wipe", text="x")
        (request,) = self.asked
        self.assertTrue(request.destructive)
        self.assertEqual(self.records("policy.decided")[0]["metadata"]["reason"],
                         "destructive_requires_confirmation")

    def test_user_denial_leaves_nothing_unresolved(self) -> None:
        """A person's rejection is recorded and leaves no unresolved action."""
        result = self.run_call(self.executor(False), "write_note", text="x")
        self.assertEqual((result.status, self.recorder.calls), (STATUS_REJECTED, []))
        self.assertEqual(self.outcomes("approval.decided"), ["denied"])
        self.assertEqual(self.records("tool.protected_run"), [])
        self.assertEqual(self.unresolved(), [])

    def test_failed_and_timed_out_runs_record_their_outcome(self) -> None:
        """The protected run's outcome follows the tool result."""
        registry = ToolRegistry()
        registry.register(ToolSpec("bad_write", "Fails.", PermissionLevel.WRITE_REQUIRES_APPROVAL,
                                   self.recorder.fail))
        registry.register(ToolSpec("slow_write", "Slow.", PermissionLevel.WRITE_REQUIRES_APPROVAL,
                                   self.recorder.slow, timeout_seconds=0.1))
        executor = self.executor(True, registry)
        self.assertEqual(self.run_call(executor, "bad_write").status, STATUS_ERROR)
        self.assertEqual(self.run_call(executor, "slow_write").status, STATUS_TIMEOUT)
        self.assertEqual(self.outcomes("tool.protected_run"),
                         ["requested", "failed", "requested", "timed_out"])
        self.assertEqual(self.unresolved(), [])

    # Approval binding -----------------------------------------------------------------

    def test_mismatched_approval_does_not_run(self) -> None:
        """If the call changed after approval, nothing runs and a policy_error is recorded."""
        fingerprints = iter(["approved-call", "different-call"])
        with mock.patch.object(policy, "action_fingerprint",
                               side_effect=lambda *a: next(fingerprints)):
            result = self.run_call(self.executor(True), "write_note", text="x")
        self.assertEqual((result.status, self.recorder.calls), (STATUS_REJECTED, []))
        self.assertIn("permission check failed", result.error)
        self.assertEqual(self.records("tool.protected_run"), [])
        self.assertEqual(self.records("policy.decided")[-1]["metadata"]["reason"],
                         "policy_error")

    def test_each_call_needs_its_own_approval(self) -> None:
        """Two calls ask twice; an approval never carries over (P9)."""
        executor = self.executor(True)
        state = TurnState()
        executor.execute(ToolCall("write_note", {"text": "a"}), state)
        executor.execute(ToolCall("write_note", {"text": "b"}), state)
        self.assertEqual([request.arguments for request in self.asked],
                         [{"text": "a"}, {"text": "b"}])

    # Recording failures and unresolved actions -----------------------------------------

    @staticmethod
    def fail_on(*types: str):
        """Return a patch that makes the journal fail only for events of these types."""
        real = FailingStore.append

        def append(store, payload, guard=None):
            """Fail for the chosen types, else append."""
            if payload["type"] in types:
                raise JournalUnavailable("The disk is full.", "disk_full")
            return real(store, payload, guard)
        return mock.patch.object(FailingStore, "append", append)

    def test_each_required_record_blocks_the_run(self) -> None:
        """If the Ask, the approval or the intent cannot be recorded, nothing runs (P11)."""
        for failing, asked in (("policy.decided", 0), ("approval.decided", 1),
                               ("tool.protected_run", 1)):
            with self.subTest(failing=failing):
                self.setUp()
                with self.fail_on(failing):
                    result = self.run_call(self.executor(True), "write_note", text="x")
                self.assertEqual((result.status, self.recorder.calls), (STATUS_REJECTED, []))
                self.assertIn("not performed", result.error)
                self.assertEqual(len(self.asked), asked)

    def test_interrupted_run_blocks_protected_actions_until_resolved(self) -> None:
        """A run whose outcome is lost stays unresolved, across a restart (P11, P12)."""
        registry = ToolRegistry()
        text = ParamSpec("text", "string", "Some text.", required=True)

        def write_then_die(args):
            """Do the work, then lose the journal before the outcome is written."""
            self.recorder.record(args)
            self.audit_store.failing = True
            return "written"
        registry.register(ToolSpec("write_note", "Write.", PermissionLevel.WRITE_REQUIRES_APPROVAL,
                                   write_then_die, (text,)))
        registry.register(ToolSpec("echo", "Echo.", PermissionLevel.READ_ONLY,
                                   self.recorder.record, (text,)))
        self.run_call(self.executor(True, registry), "write_note", text="a")
        self.audit_store.failing = False

        # A new process over the same journal (a restart).
        restarted = AuditJournal(FailingStore(self.audit_store.directory))
        set_journal(restarted)
        self.assertEqual(self.unresolved(restarted), ["tool.protected_run"])
        executor = self.executor(True, registry)
        blocked = self.run_call(executor, "write_note", text="b")
        self.assertEqual(blocked.status, STATUS_REJECTED)
        self.assertIn("no recorded outcome", blocked.error)
        self.assertEqual(len(self.asked), 1)  # Not asked again while blocked.
        self.assertEqual(self.run_call(executor, "echo", text="r").status, STATUS_SUCCESS)

        restarted.reconcile({item.event_id for item in restarted.unresolved()})
        self.assertEqual(self.run_call(executor, "write_note", text="c").status, STATUS_SUCCESS)
        self.assertEqual([call["text"] for call in self.recorder.calls], ["a", "r", "c"])

    def test_policy_events_survive_verification(self) -> None:
        """The new event types are stored, chained and verify cleanly."""
        executor = self.executor(True)
        self.run_call(executor, "echo", text="x")
        self.run_call(executor, "write_note", text="x")
        self.run_call(executor, "upload", text="x")
        report = self.journal.verify()
        self.assertTrue(report.ok, report)
        conn = sqlite3.connect(self.audit_store.path)
        try:
            stored = {row[0] for row in conn.execute("SELECT DISTINCT type FROM events")}
        finally:
            conn.close()
        self.assertTrue({"policy.allowed", "policy.decided", "tool.protected_run"} <= stored)

    def test_catalogue_entries(self) -> None:
        """Importance and outcomes of the new types are as ADR-022 states."""
        self.assertEqual(CATALOGUE["policy.allowed"].importance.value, "normal")
        self.assertEqual(CATALOGUE["policy.decided"].importance.value, "critical")
        self.assertEqual(CATALOGUE["tool.protected_run"].importance.value, "critical")
        self.assertNotIn("requested", {o.value for o in CATALOGUE["policy.decided"].outcomes})
        engine = audit.actor("policy_engine")
        with self.assertRaises(ValueError):
            AuditEvent("policy.decided", AuditOutcome.REQUESTED, engine,
                       metadata={"decision": "ask"})
        with self.assertRaises(ValueError):
            AuditEvent("policy.allowed", AuditOutcome.ALLOWED, engine,
                       metadata={"arguments": "x"})


if __name__ == "__main__":
    unittest.main()
