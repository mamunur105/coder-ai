"""Tests for audit recording at CODER AI's existing choke points (Phase 3.5, batch 3)."""

import contextlib
import io
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import audit_isolation

from coder_ai import cli
from coder_ai.agent import PlanError
from coder_ai.audit import AuditJournal, AuditUnavailable, SQLiteJournalStore, set_journal
from coder_ai.audit.sqlite_store import JournalUnavailable
from coder_ai.config.editor import set_configured_model, set_configured_provider
from coder_ai.context.store import ContextStore
from coder_ai.model_registry import ModelRefused, ModelRegistry
from coder_ai.providers.base import ProviderUnavailable
from coder_ai.providers.credentials import CredentialStore, CredentialStoreError, Secret
from coder_ai.providers.ollama import OllamaProvider
from coder_ai.providers.registry import _PROVIDERS
from coder_ai.setup.download import download_model
from coder_ai.tools.executor import ToolExecutor, TurnState
from coder_ai.tools.results import STATUS_REJECTED, STATUS_SUCCESS
from coder_ai.tools.safe_git import GitSafetyError, SafeGit
from coder_ai.tools.schema import ToolCall
from coder_ai.tools.session import ToolSession
from test_agent import AgentTestCase, PlanningOllama, two_tasks
from test_context_ui import ContextUITestCase
from test_credentials import FakeBackend, key_provider
from test_model_registry import CLOUD_TAG, LOCAL_TAG, TagsClient
from test_tools import Recorder, ScriptedClient, make_test_registry, reply, tool_call

SECRET = "sk-audit-0123456789abcdefSECRET"


class FailingStore(SQLiteJournalStore):
    """A journal store whose writes fail (like a full disk) while failing is True."""

    failing = False

    def append(self, payload, guard=None):
        """Fail, or append normally."""
        if self.failing:
            raise JournalUnavailable("The disk is full.", "disk_full")
        return super().append(payload, guard)


class Journaled(unittest.TestCase):
    """Give each test its own process journal, which can be made to fail."""

    def setUp(self) -> None:
        """Install a fresh journal and restore the previous one afterwards."""
        super().setUp()
        folder = tempfile.TemporaryDirectory(dir=audit_isolation.FOLDER)
        self.addCleanup(folder.cleanup)
        self.audit_store = FailingStore(Path(folder.name) / "audit")
        self.journal = AuditJournal(self.audit_store)
        previous = set_journal(self.journal)
        self.addCleanup(set_journal, previous)

    def records(self, type_: str | None = None) -> list[dict]:
        """Return stored events (optionally of one type), oldest first."""
        if not self.audit_store.path.exists():
            return []
        return [item.record for item in reversed(self.audit_store.events(limit=1000,
                                                                         type_=type_))]

    def outcomes(self, type_: str) -> list[str]:
        """Return the outcomes of the stored events of one type, oldest first."""
        return [record["outcome"] for record in self.records(type_)]

    def journal_text(self) -> str:
        """Return every stored event body as one text."""
        if not self.audit_store.path.exists():
            return ""
        conn = sqlite3.connect(self.audit_store.path)
        try:
            return "\n".join(row[0] for row in conn.execute("SELECT body FROM events"))
        finally:
            conn.close()


class ToolAuditTests(Journaled):
    """Tool requests, approvals and results are recorded without arguments or output."""

    def setUp(self) -> None:
        """Create test tools."""
        super().setUp()
        self.recorder = Recorder()
        self.registry = make_test_registry(self.recorder)

    def executor(self, approve: bool | None = None) -> ToolExecutor:
        """Return an executor answering approvals with approve (None: deny all)."""
        executor = (ToolExecutor(self.registry) if approve is None else
                    ToolExecutor(self.registry, lambda request: approve))
        self.addCleanup(executor.close)
        return executor

    def test_read_only_call_is_recorded_without_arguments_or_output(self) -> None:
        """A tool call is recorded as requested and its result's status."""
        result = self.executor().execute(ToolCall("echo", {"text": "ARG-CANARY"}), TurnState())
        self.assertEqual(result.status, STATUS_SUCCESS)
        events = self.records("tool.call")
        self.assertEqual([event["outcome"] for event in events], ["requested", "succeeded"])
        self.assertEqual(events[0]["actor"], {"kind": "model", "id": "model"})
        self.assertEqual(events[1]["resource"], {"kind": "tool", "ref": "echo"})
        self.assertEqual(events[1]["metadata"], {"permission": "read_only", "status": "success",
                                                 "truncated": False})
        self.assertEqual(events[1]["causation_id"], events[0]["event_id"])
        self.assertNotIn("ARG-CANARY", self.journal_text())

    def test_failures_and_unknown_tools_are_recorded(self) -> None:
        """Failed, timed-out and invalid calls get matching outcomes."""
        executor = self.executor()
        executor.execute(ToolCall("fail", {}), TurnState())
        executor.execute(ToolCall("slow", {}), TurnState())
        executor.execute(ToolCall("/etc/passwd", {}), TurnState())
        self.assertEqual(self.outcomes("tool.call")[1::2], ["failed", "timed_out", "refused"])
        self.assertEqual(self.records("tool.call")[-1]["resource"]["ref"], "invalid-identifier")

    def test_approval_is_recorded_before_the_tool_runs(self) -> None:
        """An approved protected tool records the request and the decision, then runs."""
        result = self.executor(True).execute(ToolCall("write_note", {"text": "x"}), TurnState())
        self.assertEqual(result.status, STATUS_SUCCESS)
        self.assertEqual(self.outcomes("approval.requested"), ["requested"])
        decided = self.records("approval.decided")
        self.assertEqual([(event["outcome"], event["importance"], event["approval"]["decision"])
                          for event in decided], [("allowed", "critical", "approved")])
        types = [event["type"] for event in self.records()]
        self.assertLess(types.index("approval.decided"), len(types) - 1)
        self.assertEqual(types[-1], "tool.call")

    def test_denial_is_recorded_and_the_tool_does_not_run(self) -> None:
        """A denied approval is recorded; nothing runs."""
        result = self.executor(False).execute(ToolCall("wipe", {"text": "x"}), TurnState())
        self.assertEqual(result.status, STATUS_REJECTED)
        self.assertEqual(self.outcomes("approval.decided"), ["denied"])
        self.assertEqual(self.outcomes("tool.call"), ["requested", "denied"])
        self.assertEqual(self.recorder.calls, [])

    def test_approval_that_cannot_be_recorded_does_not_run(self) -> None:
        """If the approval cannot be stored, the approved tool is not run."""
        notices = []
        self.journal.add_listener(notices.append)
        self.audit_store.failing = True
        result = self.executor(True).execute(ToolCall("write_note", {"text": "x"}), TurnState())
        self.assertEqual(result.status, STATUS_REJECTED)
        self.assertEqual(self.recorder.calls, [])
        self.assertTrue(notices)
        self.assertIn("not performed", result.error)
        self.assertNotIn("did not approve", result.error)

    def test_approval_while_blocked_says_why_it_did_not_run(self) -> None:
        """With an unresolved protected action, an approved tool is refused, and says why."""
        from coder_ai.config import editor

        real = editor.atomic_write_text

        def write(path, text):
            """Write, then make the journal fail before the outcome is recorded."""
            real(path, text)
            self.audit_store.failing = True

        with mock.patch.object(editor, "atomic_write_text", write):
            set_configured_model(Path(tempfile.mkdtemp(dir=audit_isolation.FOLDER)) / "c.toml",
                                 "m:1")
        self.audit_store.failing = False
        result = self.executor(True).execute(ToolCall("write_note", {"text": "x"}), TurnState())
        self.assertEqual((result.status, self.recorder.calls), (STATUS_REJECTED, []))
        self.assertIn("no recorded outcome", result.error)
        self.assertNotIn("did not approve", result.error)

    def test_turn_events_share_a_correlation_id(self) -> None:
        """A tool turn's model requests and tool calls carry one correlation ID."""
        client = ScriptedClient([reply(calls=[tool_call("echo", text="hi")]), reply("done")])
        executor = self.executor()
        session = ToolSession(OllamaProvider(client), "m:1", self.registry, executor)
        from coder_ai.providers.audited import audited

        session.provider = audited(session.provider)
        session.run_turn("PROMPT-CANARY", lambda event: None)
        correlated = {event.get("correlation_id") for event in self.records()
                      if event["type"] in ("tool.call", "model.invocation")}
        self.assertEqual(len(correlated), 1)
        self.assertIsNotNone(correlated.pop())
        self.assertNotIn("PROMPT-CANARY", self.journal_text())

    def test_cancelled_turn_is_recorded(self) -> None:
        """A turn stopped by the user is recorded as cancelled."""
        session = ToolSession(OllamaProvider(ScriptedClient([])), "m:1", self.registry,
                              self.executor())
        state = TurnState()
        state.cancel.set()
        session.run_turn("x", lambda event: None, state)
        self.assertEqual([(event["outcome"], event["metadata"]["reason"])
                          for event in self.records("tool.turn_stopped")],
                         [("cancelled", "cancelled")])


class ConfigAuditTests(Journaled):
    """Configuration writes are critical: recorded first, refused without a record."""

    def setUp(self) -> None:
        """Use a temporary config file."""
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.config = Path(folder.name) / "config.toml"

    def test_model_and_provider_changes_are_recorded(self) -> None:
        """The key and a safe value are recorded before and after the write."""
        set_configured_model(self.config, "qwen2.5-coder:7b")
        set_configured_provider(self.config, "ollama")
        events = self.records("config.changed")
        self.assertEqual([(event["outcome"], event["metadata"]["key"], event["metadata"]["value"])
                          for event in events],
                         [("requested", "ollama.model", "qwen2.5-coder:7b"),
                          ("succeeded", "ollama.model", "qwen2.5-coder:7b"),
                          ("requested", "provider", "ollama"),
                          ("succeeded", "provider", "ollama")])
        self.assertNotIn(str(self.config.parent), self.journal_text())

    def test_change_is_not_written_without_a_record(self) -> None:
        """If the change cannot be recorded, the file is not touched."""
        self.config.write_text("[ollama]\nmodel = \"old:1\"\n", encoding="utf-8")
        self.audit_store.failing = True
        with self.assertRaises(AuditUnavailable):
            set_configured_model(self.config, "new:1")
        self.assertEqual(self.config.read_text(encoding="utf-8"), "[ollama]\nmodel = \"old:1\"\n")

    def test_failed_write_is_recorded_as_failed(self) -> None:
        """A write that fails after the record is recorded with its outcome."""
        with mock.patch("coder_ai.config.editor.atomic_write_text", side_effect=OSError(28, "full")):
            with self.assertRaises(OSError):
                set_configured_model(self.config, "m:1")
        self.assertEqual(self.outcomes("config.changed"), ["requested", "failed"])


class CredentialAuditTests(Journaled):
    """Credential changes are recorded without values or lengths."""

    def setUp(self) -> None:
        """Add a provider that uses a key and a fake credential store."""
        super().setUp()
        patcher = mock.patch.dict(_PROVIDERS, {"example": key_provider("example")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.backend = FakeBackend()
        self.store = CredentialStore(self.backend, "Fake Keychain")

    def test_environment_values_never_reach_the_journal(self) -> None:
        """A key from the environment (D-002) and other variables are never recorded."""
        from coder_ai.providers.audited import audited

        environ = {"CODER_AI_EXAMPLE_API_KEY": "sk-env-ENVKEY-CANARY-0123456789",
                   "OTHER_SETTING": "ENV-VALUE-CANARY"}
        with mock.patch.dict(os.environ, environ):
            resolved = self.store.resolve("example")
            self.assertEqual(resolved.secret, Secret(environ["CODER_AI_EXAMPLE_API_KEY"]))
            provider = audited(_PROVIDERS["example"].factory(None, resolved.secret))
            provider.chat([{"role": "user", "content": "hi"}])
            self.store.save("example", Secret(SECRET))
            self.store.delete("example")
        text = self.journal_text()
        self.assertTrue(text)
        for canary in ("ENVKEY-CANARY", "ENV-VALUE-CANARY", "CODER_AI_EXAMPLE_API_KEY", SECRET):
            self.assertNotIn(canary, text)

    def test_save_replace_and_remove_are_recorded(self) -> None:
        """Each change is recorded with its action and outcome; no key is stored."""
        self.store.save("example", Secret(SECRET))
        self.store.save("example", Secret(SECRET + "2"))
        self.store.delete("example")
        events = self.records("credential.changed")
        self.assertEqual([(event["action"], event["outcome"]) for event in events],
                         [("save", "requested"), ("save", "succeeded"),
                          ("replace", "requested"), ("replace", "succeeded"),
                          ("remove", "requested"), ("remove", "succeeded")])
        self.assertEqual(events[0]["metadata"], {"backend": "Fake Keychain"})
        self.assertEqual(events[0]["resource"], {"kind": "credential", "ref": "example"})
        text = self.journal_text()
        for unsafe in (SECRET, "sk-audit", "length"):
            self.assertNotIn(unsafe, text)

    def test_store_failure_is_recorded_as_failed(self) -> None:
        """A failing store is recorded as a failed change with a safe error kind."""
        self.backend.fail = RuntimeError(f"backend said {SECRET}")
        self.backend.fail_on = ("set",)
        with self.assertRaises(CredentialStoreError):
            self.store.save("example", Secret(SECRET))
        failed = self.records("credential.changed")[-1]
        self.assertEqual((failed["outcome"], failed["error"]["kind"]),
                         ("failed", "credential_store_failed"))
        self.assertNotIn(SECRET, self.journal_text())

    def test_no_change_without_a_record(self) -> None:
        """If the change cannot be recorded, the store is not written or deleted."""
        self.store.save("example", Secret(SECRET))
        self.audit_store.failing = True
        calls = len(self.backend.calls)
        with self.assertRaises(AuditUnavailable):
            self.store.save("example", Secret(SECRET + "2"))
        with self.assertRaises(AuditUnavailable):
            self.store.delete("example")
        self.assertNotIn("set", [call[0] for call in self.backend.calls[calls:]])
        self.assertNotIn("delete", [call[0] for call in self.backend.calls[calls:]])
        self.assertEqual(self.store.get("example"), Secret(SECRET))


class RefusalAuditTests(Journaled):
    """Security refusals are recorded; the refusal stands even if recording fails."""

    def registry(self, entries) -> ModelRegistry:
        """Return a registry over recorded Ollama tags."""
        return ModelRegistry(OllamaProvider(TagsClient(entries)))

    def test_remote_model_refusals_are_recorded(self) -> None:
        """check_local() and eligible() refusals of a remote model are recorded."""
        registry = self.registry((LOCAL_TAG, CLOUD_TAG))
        with self.assertRaises(ModelRefused):
            registry.check_local("gpt-oss:120b-cloud")
        with self.assertRaises(ModelRefused):
            registry.eligible("gpt-oss:120b-cloud")
        refused = self.records("security.refused")
        self.assertEqual([(event["metadata"]["reason"], event["importance"]) for event in refused],
                         [("remote_model", "critical")] * 2)
        self.assertEqual(refused[0]["provider"], {"id": "ollama", "model": "gpt-oss:120b-cloud"})

    def test_unconfirmed_locality_is_recorded(self) -> None:
        """A model whose locality cannot be confirmed is refused and recorded."""
        registry = ModelRegistry(OllamaProvider(TagsClient(fail=OSError("down"))))
        with self.assertRaises(ProviderUnavailable):
            registry.check_local("qwen2.5-coder:7b")
        self.assertEqual(self.records("security.refused")[0]["metadata"]["reason"],
                         "unconfirmed_locality")

    def test_refusal_stands_when_it_cannot_be_recorded(self) -> None:
        """A recording failure never turns a refusal into permission."""
        self.audit_store.failing = True
        with self.assertRaises(ModelRefused):
            self.registry((CLOUD_TAG,)).check_local("gpt-oss:120b-cloud")
        self.assertTrue(self.journal.status().blocked)


@unittest.skipUnless(shutil.which("git"), "git is not installed")
class GitAuditTests(Journaled):
    """Git inspections and safety refusals are recorded without paths or output."""

    def setUp(self) -> None:
        """Create a temporary folder."""
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()

    def test_inspection_is_recorded(self) -> None:
        """A status read (here: not a repository) is a diagnostic event."""
        self.assertIsNone(SafeGit(self.root, shutil.which("git")).status())
        event = self.records("git.inspected")[0]
        self.assertEqual((event["outcome"], event["importance"], event["metadata"]["repository"]),
                         ("succeeded", "diagnostic", False))

    @unittest.skipUnless(os.name == "posix", "symbolic links")
    def test_safety_refusal_is_recorded(self) -> None:
        """A refused repository is a critical security event without its path."""
        os.symlink(self.root / "elsewhere", self.root / ".git")
        with self.assertRaises(GitSafetyError):
            SafeGit(self.root, shutil.which("git")).status()
        event = self.records("security.refused")[0]
        self.assertEqual(event["metadata"]["reason"], "git_safety")
        self.assertNotIn(str(self.root), self.journal_text())


class DeletionAuditTests(Journaled):
    """Context deletions are critical: recorded first, not done without a record."""

    def setUp(self) -> None:
        """Create a context store with one project's index and sessions."""
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = ContextStore(Path(folder.name) / "store")
        self.pid = "0123456789abcdef"
        self.store.index_path(self.pid).parent.mkdir(parents=True)
        self.store.index_path(self.pid).write_text("{}", encoding="utf-8")

    def test_deletions_are_recorded_with_counts(self) -> None:
        """Index and all-project deletions are recorded with scope, project and count."""
        self.assertTrue(self.store.clear_index(self.pid))
        self.assertFalse(self.store.clear_index(self.pid))
        self.assertTrue(self.store.clear_all())
        events = self.records("context.deleted")
        self.assertEqual([(event["outcome"], event["metadata"]["scope"],
                           event["metadata"].get("count")) for event in events],
                         [("requested", "index", None), ("succeeded", "index", 1),
                          ("requested", "index", None), ("succeeded", "index", 0),
                          ("requested", "all_projects", None),
                          ("succeeded", "all_projects", None)])
        self.assertEqual(events[0]["project_id"], self.pid)

    def test_nothing_is_deleted_without_a_record(self) -> None:
        """If the deletion cannot be recorded, the files stay."""
        self.audit_store.failing = True
        with self.assertRaises(AuditUnavailable):
            self.store.clear_index(self.pid)
        with self.assertRaises(AuditUnavailable):
            self.store.clear_all()
        self.assertTrue(self.store.index_path(self.pid).exists())


class PlanAuditTests(AgentTestCase, Journaled):
    """Plan creation, decisions and deletion are recorded."""

    def setUp(self) -> None:
        """Set up the project and the journal (AgentTestCase does not chain setUp)."""
        AgentTestCase.setUp(self)
        Journaled.setUp(self)

    def planned(self):
        """Return an orchestrator with a valid draft."""
        plans = self.orchestrator()
        plans.create("Add CSV export REQUEST-CANARY", OllamaProvider(PlanningOllama([two_tasks()])),
                     "m:1")
        return plans

    def test_creation_and_approval_are_recorded(self) -> None:
        """Creating records the result; approving records the decision first."""
        plans = self.planned()
        plans.approve()
        created = self.records("plan.created")[0]
        self.assertEqual((created["outcome"], created["metadata"]["tasks"]), ("succeeded", 2))
        decided = self.records("plan.decided")[0]
        self.assertEqual((decided["action"], decided["outcome"], decided["approval"]["decision"]),
                         ("approve", "allowed", "approved"))
        self.assertNotIn("REQUEST-CANARY", self.journal_text())

    def test_rejection_is_recorded(self) -> None:
        """Rejecting a draft is recorded as a denied decision."""
        self.planned().reject("not now SECRET-REASON")
        decided = self.records("plan.decided")[0]
        self.assertEqual((decided["action"], decided["outcome"]), ("reject", "denied"))
        self.assertNotIn("SECRET-REASON", self.journal_text())

    def test_approval_without_a_record_is_not_saved(self) -> None:
        """If the decision cannot be recorded, the plan stays a draft."""
        plans = self.planned()
        self.audit_store.failing = True
        with self.assertRaises(AuditUnavailable):
            plans.approve()
        self.assertEqual(self.orchestrator().plan.status, "draft")

    def test_plan_deletion_is_recorded(self) -> None:
        """Deleting plans is a critical event with a count."""
        plans = self.planned()
        self.assertEqual(plans.store.clear(plans.project_id), 1)
        self.assertEqual([(event["outcome"], event.get("metadata", {}).get("count"))
                          for event in self.records("plan.deleted")],
                         [("requested", None), ("succeeded", 1)])


class DownloadAuditTests(Journaled):
    """A consented download is recorded before anything is pulled."""

    class Client:
        """A fake Ollama client whose pull reports the scripted events."""

        def __init__(self, events) -> None:
            """Store the events."""
            self.events = events
            self.pulled = []

        def pull(self, name):
            """Yield the scripted events."""
            self.pulled.append(name)
            yield from self.events

    def test_download_is_recorded_with_consent_and_outcome(self) -> None:
        """Consent and success are recorded."""
        client = self.Client([{"status": "pulling"}, {"status": "success"}])
        self.assertTrue(download_model(client, "m:1", lambda event: None).ok)
        events = self.records("model.download")
        self.assertEqual([event["outcome"] for event in events], ["requested", "succeeded"])
        self.assertEqual(events[0]["approval"], {"approver": "user", "channel": "cli",
                                                 "decision": "approved"})

    def test_failed_download_is_recorded(self) -> None:
        """A failed pull is recorded as failed."""
        client = self.Client([{"error": "no space left on device"}])
        self.assertFalse(download_model(client, "m:1", lambda event: None).ok)
        self.assertEqual(self.records("model.download")[-1]["error"]["kind"], "download_failed")

    def test_nothing_is_pulled_without_a_record(self) -> None:
        """If the download cannot be recorded, nothing is pulled."""
        self.audit_store.failing = True
        client = self.Client([{"status": "success"}])
        with self.assertRaises(AuditUnavailable):
            download_model(client, "m:1", lambda event: None)
        self.assertEqual(client.pulled, [])


class CliAuditTests(Journaled):
    """CLI commands are recorded by name and exit code; audit problems are printed."""

    def run_cli(self, *argv: str) -> tuple[int, str, str]:
        """Run the CLI and return the exit code, stdout and stderr."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_commands_are_recorded_without_arguments(self) -> None:
        """Only the command, action and exit code are recorded."""
        with mock.patch.object(cli, "_run", return_value=3):
            self.run_cli("models", "show", "SECRET-MODEL-ARG")
        event = self.records("cli.command")[0]
        self.assertEqual((event["outcome"], event["metadata"]),
                         ("failed", {"command": "models", "subcommand": "show", "exit_code": 3}))
        self.assertNotIn("SECRET-MODEL-ARG", self.journal_text())

    def test_blocked_action_exits_with_a_clear_message(self) -> None:
        """A protected action that cannot be recorded is not done (exit 1)."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        config = Path(folder.name) / "config.toml"
        self.audit_store.failing = True
        with mock.patch("coder_ai.config.settings.config_path", return_value=config):
            code, out, err = self.run_cli("provider", "use", "ollama")
        self.assertEqual(code, 1)
        self.assertIn("Not done: The audit journal could not record this action", err)
        self.assertFalse(config.exists())

    def test_recording_problems_are_printed(self) -> None:
        """A command that cannot be recorded says so on stderr."""
        self.audit_store.failing = True
        with mock.patch.object(cli, "_run", return_value=0):
            code, _, err = self.run_cli("hardware")
        self.assertEqual(code, 0)
        self.assertIn("Audit warning: The audit journal is unavailable: The disk is full.", err)


class TuiAuditTests(ContextUITestCase):
    """The TUI records its lifecycle, shows audit problems and blocks protected actions."""

    def setUp(self) -> None:
        """Use a fresh journal that can be made to fail."""
        super().setUp()
        folder = tempfile.TemporaryDirectory(dir=audit_isolation.FOLDER)
        self.addCleanup(folder.cleanup)
        self.audit_store = FailingStore(Path(folder.name) / "audit")
        self.journal = AuditJournal(self.audit_store)
        previous = set_journal(self.journal)
        self.addCleanup(set_journal, previous)

    def types(self) -> list[str]:
        """Return the stored event types, oldest first."""
        return [item.record["type"] for item in reversed(self.audit_store.events(limit=500))]

    async def test_lifecycle_and_project_are_recorded(self) -> None:
        """Starting and stopping are recorded with the project."""
        app = self.app()
        async with app.run_test() as pilot:
            await self.ready(pilot)
        types = self.types()
        self.assertEqual(types[0], "app.started")
        self.assertEqual(types[-1], "app.stopped")
        started = self.audit_store.events(type_="app.started")[0].record
        self.assertEqual(started["project_id"], self.context().project_id)

    async def test_audit_failure_is_visible_and_blocks_clear(self) -> None:
        """A failing journal shows a warning, marks the status and blocks /clear."""
        from coder_ai.providers.audited import audited

        app = self.app()
        app.provider = audited(app.provider)
        async with app.run_test() as pilot:
            await self.ready(pilot)
            self.audit_store.failing = True
            await self.send(pilot, "first question")
            await self.wait_for(pilot, lambda: "Audit:" in self.log_text(app))
            self.assertIn("Audit: unavailable", app.status_line())
            await self.send(pilot, "/clear")
            await self.wait_for(pilot, lambda: "Not done:" in self.log_text(app))
            self.assertIn("first question", json.dumps(app.conversation_history))


class TaskStateAuditTests(AgentTestCase, Journaled):
    """Task status changes you make are recorded; reading the plan records nothing (Fix 2)."""

    setUp = PlanAuditTests.setUp
    planned = PlanAuditTests.planned

    def approved_plans(self):
        """Return an orchestrator with an approved two-task plan."""
        plans = self.planned()
        plans.approve()
        return plans

    def task_events(self) -> list[dict]:
        """Return the stored task.state_changed events, oldest first."""
        return self.records("task.state_changed")

    def test_each_change_is_recorded_once_with_both_states(self) -> None:
        """start then done: one event each, with identifiers and states only."""
        plans = self.approved_plans()
        plans.task_action("start", "T1", "STARTED-CANARY")
        plans.task_action("done", "T1", "NOTE-CANARY /Users/someone/private.py",
                           override_verification=True)
        events = self.task_events()
        self.assertEqual([(event["outcome"], event["metadata"]) for event in events], [
            ("succeeded", {"task": "T1", "action": "start", "from_status": "ready",
                           "to_status": "in_progress", "plan_status": "approved",
                           "saved": True}),
            ("succeeded", {"task": "T1", "action": "done", "from_status": "in_progress",
                           "to_status": "completed", "plan_status": "approved",
                           "saved": True})])
        self.assertEqual(events[0]["resource"]["kind"], "plan")
        self.assertEqual(events[0]["project_id"], plans.project_id)
        text = self.journal_text()
        for canary in ("STARTED-CANARY", "NOTE-CANARY", "/Users/someone", "REQUEST-CANARY",
                       "invoice", *(task.title for task in plans.plan.tasks)):
            self.assertNotIn(canary, text)

    def test_plan_completion_is_shown_in_the_last_change(self) -> None:
        """Finishing the last task records the plan's new status with it."""
        plans = self.approved_plans()
        for task in ("T1", "T2"):
            plans.task_action("start", task)
            plans.task_action("done", task, override_verification=True)
        self.assertEqual(self.task_events()[-1]["metadata"]["plan_status"],
                         plans.plan.status)

    def test_removing_a_draft_task_is_recorded(self) -> None:
        """Removing a task from a draft is one event, to the 'removed' state."""
        plans = self.planned()
        plans.remove_task("T2")
        events = self.task_events()
        self.assertEqual(len(events), 1)
        self.assertEqual((events[0]["metadata"]["action"], events[0]["metadata"]["to_status"],
                          events[0]["metadata"]["plan_status"]), ("remove", "removed", "draft"))

    def test_reading_and_refused_changes_record_nothing(self) -> None:
        """Status, progress, validation, listing and refused transitions are not changes."""
        plans = self.approved_plans()
        before = len(self.records())
        plans.progress()
        plans.next_task()
        plans.validation()
        plans.plans()
        self.orchestrator()
        with self.assertRaises(PlanError):
            plans.task_action("pause", "T1")  # T1 is not in progress: refused.
        with self.assertRaises(PlanError):
            plans.task_action("start", "T2")  # T2 waits for T1: refused.
        self.assertEqual(self.task_events(), [])
        self.assertEqual(len(self.records()), before)

    def test_failed_save_is_recorded_as_failed(self) -> None:
        """If the plan cannot be saved, the change is recorded as failed, without a path."""
        plans = self.approved_plans()
        with mock.patch.object(plans.store, "save",
                               side_effect=OSError("disk full at /Users/someone/plans")):
            plans.task_action("start", "T1")
        event = self.task_events()[0]
        self.assertEqual((event["outcome"], event["error"]["kind"], event["metadata"]["saved"]),
                         ("failed", "save_failed", False))
        self.assertNotIn("/Users/someone", self.journal_text())

    def test_unavailable_journal_warns_and_the_change_still_happens(self) -> None:
        """Task changes are normal events: a journal failure is reported, not fatal."""
        plans = self.approved_plans()
        notices = []
        self.journal.add_listener(notices.append)
        self.audit_store.failing = True
        self.assertEqual(plans.task_action("start", "T1").status, "in_progress")
        self.assertEqual(self.journal.status().failures, 1)
        self.assertEqual([notice.level for notice in notices], ["warning"])


class DefaultConfigAuditTests(Journaled):
    """Creating the default config file is a critical event (Fix 2)."""

    def setUp(self) -> None:
        """Use a config path in a temporary folder."""
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.config = self.folder / "nested" / "config.toml"

    def created(self) -> list[tuple]:
        """Return (outcome, created) for each stored config.created event."""
        return [(event["outcome"], event.get("metadata", {}).get("created"))
                for event in self.records("config.created")]

    def test_intent_and_outcome_are_recorded(self) -> None:
        """The intent comes first; the outcome says the file was created."""
        from coder_ai.config.settings import DEFAULT_CONFIG_TEMPLATE, write_default_config

        self.assertTrue(write_default_config(self.config))
        self.assertEqual(self.created(), [("requested", None), ("succeeded", True)])
        text = self.journal_text()
        self.assertNotIn(str(self.folder), text)
        self.assertNotIn("config.toml", text)
        for line in DEFAULT_CONFIG_TEMPLATE.splitlines():
            if len(line.strip()) > 12:
                self.assertNotIn(line.strip(), text)
        self.assertEqual(self.records("config.changed"), [])

    def test_existing_file_is_kept_and_nothing_is_recorded(self) -> None:
        """An existing file is not overwritten and is not a configuration write."""
        from coder_ai.config.settings import write_default_config

        self.config.parent.mkdir(parents=True)
        self.config.write_text("# mine\n", encoding="utf-8")
        self.assertFalse(write_default_config(self.config))
        self.assertEqual(self.config.read_text(encoding="utf-8"), "# mine\n")
        self.assertEqual(self.created(), [])

    def test_file_created_meanwhile_is_not_overwritten(self) -> None:
        """If another process creates the file between the check and the write, it is kept."""
        from coder_ai.config import settings

        self.config.parent.mkdir(parents=True)

        def appear(path):
            """Pretend the file is missing, then let someone else create it."""
            self.config.write_text("# theirs\n", encoding="utf-8")
            return False

        with mock.patch.object(Path, "exists", appear):
            self.assertFalse(settings.write_default_config(self.config))
        self.assertEqual(self.config.read_text(encoding="utf-8"), "# theirs\n")
        self.assertEqual(self.created(), [("requested", None), ("succeeded", False)])

    def test_not_written_without_a_record(self) -> None:
        """If the intent cannot be recorded, no file (or folder) is created."""
        from coder_ai.config.settings import write_default_config

        self.audit_store.failing = True
        with self.assertRaises(AuditUnavailable):
            write_default_config(self.config)
        self.assertFalse(self.config.parent.exists())

    def test_failed_write_is_recorded_as_failed(self) -> None:
        """A write error is recorded as failed (without the path) and re-raised."""
        from coder_ai.config.settings import write_default_config

        (self.folder / "nested").write_text("a file, not a folder", encoding="utf-8")
        with self.assertRaises(OSError):
            write_default_config(self.config)
        self.assertEqual(self.created(), [("requested", None), ("failed", None)])
        self.assertNotIn(str(self.folder), self.journal_text())

    def test_lost_outcome_blocks_later_protected_actions(self) -> None:
        """If the outcome cannot be recorded, later protected actions are refused."""
        from coder_ai.config import settings

        real_open = Path.open

        def fail_journal_then_open(path, *args, **kwargs):
            """Make the journal fail just as the file is written."""
            self.audit_store.failing = True
            return real_open(path, *args, **kwargs)

        with mock.patch.object(Path, "open", fail_journal_then_open):
            self.assertTrue(settings.write_default_config(self.config))
        self.audit_store.failing = False
        with self.assertRaises(AuditUnavailable):
            set_configured_model(self.folder / "other.toml", "m:1")
        self.assertEqual([item.type for item in self.journal.unresolved()], ["config.created"])

    def test_setup_records_one_creation(self) -> None:
        """`coder setup` creates the file through write_default_config: one intent, one outcome."""
        from coder_ai.setup.initial import run_setup
        from coder_ai.setup.wizard import SetupIO

        with mock.patch("coder_ai.setup.initial.run_wizard", return_value=0), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(run_setup(self.config, self.folder / "logs",
                                       io=SetupIO(interactive=False)), 0)
        self.assertEqual(self.created(), [("requested", None), ("succeeded", True)])
        self.assertEqual(self.records("config.changed"), [])


class AuditCommandTests(Journaled):
    """`coder audit status|verify|list|export|archive`."""

    def setUp(self) -> None:
        """Record a few events and provide a folder for exports."""
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def run_cli(self, *argv: str, stdin: str | None = None) -> tuple[int, str, str]:
        """Run the CLI and return the exit code, stdout and stderr."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_status_before_and_after_the_first_event(self) -> None:
        """Status explains a missing journal, then shows identity, head and health."""
        code, out, _ = self.run_cli("audit", "status")
        self.assertEqual(code, 0)
        self.assertIn("No events recorded yet", out)
        code, out, _ = self.run_cli("audit")
        info = self.audit_store.info()
        self.assertEqual(code, 0)
        for text in (info.journal_id, "Writable:      yes", "Last verified: never",
                     "tamper-evident, not tamper-proof"):
            self.assertIn(text, out)

    def test_status_reports_missed_events_and_this_runs_failures(self) -> None:
        """Events missed earlier are counted from the journal itself."""
        from coder_ai.audit import AuditEvent, Outcome, actor

        self.audit_store.failing = True
        self.journal.record(AuditEvent("cli.command", Outcome.SUCCEEDED, actor("cli")))
        self.audit_store.failing = False
        self.journal.record(AuditEvent("cli.command", Outcome.SUCCEEDED, actor("cli")))
        code, out, _ = self.run_cli("audit", "status")
        self.assertIn("Missed events: 1 recorded as missed", out)

    def test_verify_exit_codes(self) -> None:
        """0 when intact, 1 when a problem is found, 2 when unreadable."""
        code, _, err = self.run_cli("audit", "verify")
        self.assertEqual(code, 2)
        self.assertIn("could not be read", err)
        self.run_cli("audit", "status")
        code, out, _ = self.run_cli("audit", "verify")
        self.assertEqual(code, 0)
        self.assertIn("verified", out)
        self.assertIn("cannot find the removal of the newest events", out)
        conn = sqlite3.connect(self.audit_store.path, isolation_level=None)
        conn.execute("DROP TRIGGER events_no_update")
        conn.execute("UPDATE events SET body = body || ' ' WHERE seq = 1")
        conn.close()
        code, out, err = self.run_cli("audit", "verify")
        self.assertEqual(code, 1)
        self.assertIn("FAILED verification", err)
        self.assertIn("hash_mismatch", out)

    def test_list_filters_and_sanitizes(self) -> None:
        """list shows recent events, filters them and never prints control characters."""
        from coder_ai.audit import AuditEvent, ErrorSummary, Outcome, actor

        self.journal.record(AuditEvent("cli.command", Outcome.FAILED, actor("cli"),
                                       error=ErrorSummary("x", "bad \x1b[31mred\x07")))
        code, out, _ = self.run_cli("audit", "list", "--outcome", "failed")
        self.assertEqual(code, 0)
        self.assertIn("cli.command  failed", out)
        self.assertNotIn("\x1b", out)
        self.assertNotIn("\x07", out)
        code, out, _ = self.run_cli("audit", "list", "--json", "--limit", "1")
        self.assertEqual(len(json.loads(out)), 1)
        for argv in (("--type", "x.y"), ("--category", "nope"), ("--outcome", "maybe"),
                     ("--project", "/Users/x")):
            with self.subTest(argv=argv):
                self.assertEqual(self.run_cli("audit", "list", *argv)[0], 2)

    def test_export_and_verify_the_export(self) -> None:
        """export writes a verifiable file and refuses to overwrite it."""
        self.run_cli("audit", "status")
        target = self.folder / "audit.jsonl"
        code, out, _ = self.run_cli("audit", "export", str(target))
        self.assertEqual(code, 0)
        self.assertIn("Exported", out)
        code, _, err = self.run_cli("audit", "export", str(target))
        self.assertEqual(code, 1)
        self.assertIn("already exists", err)
        code, out, _ = self.run_cli("audit", "verify", "--export", str(target))
        self.assertEqual(code, 0)
        self.assertIn("Export verified", out)
        self.assertIn("journal.exported", [record["type"] for record in self.records()])

    def test_archive_needs_confirmation_and_links_journals(self) -> None:
        """Archive refuses without confirmation, then keeps the old journal and links it."""
        self.run_cli("audit", "status")
        old = self.audit_store.info()
        with mock.patch("sys.stdin.isatty", return_value=False):
            code, _, err = self.run_cli("audit", "archive")
        self.assertEqual(code, 1)
        self.assertEqual(self.audit_store.info().journal_id, old.journal_id)
        code, out, _ = self.run_cli("audit", "archive", "--yes")
        self.assertEqual(code, 0)
        self.assertIn("Archived journal", out)
        new = self.audit_store.info()
        self.assertNotEqual(new.journal_id, old.journal_id)
        self.assertEqual(new.previous["journal_id"], old.journal_id)
        archives = sorted(self.audit_store.archive_directory.glob("*.sqlite3"))
        self.assertEqual(len(archives), 1)

    def test_archive_of_a_damaged_journal_is_marked_failed(self) -> None:
        """A damaged journal is archived as failed, never as verified."""
        self.audit_store.directory.mkdir()
        self.audit_store.path.write_bytes(b"garbage")
        code, out, _ = self.run_cli("audit", "archive", "--yes")
        self.assertEqual(code, 0)
        self.assertIn("does NOT verify", out)
        self.assertIn("failed", out)
        self.assertEqual(self.audit_store.info().previous["verified"], "failed")

    def test_there_is_no_audit_bypass(self) -> None:
        """No command or option switches auditing off."""
        help_text = cli.build_parser().format_help()
        self.assertNotIn("no-audit", help_text)
        for action in ("status", "verify", "list", "export", "archive"):
            with self.subTest(action=action):
                with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                    cli.build_parser().parse_args(["--no-audit", "audit", action])


class AuditResolveCommandTests(Journaled):
    """`coder audit status` shows the cross-process block; `coder audit resolve` lifts it."""

    run_cli = AuditCommandTests.run_cli

    def lose_outcome(self) -> None:
        """Change a setting whose outcome cannot be recorded."""
        from coder_ai.config import editor

        config = Path(tempfile.mkdtemp(dir=audit_isolation.FOLDER)) / "config.toml"
        editor_write = editor.atomic_write_text

        def write(path, text):
            """Write, then make the journal fail before the outcome is recorded."""
            editor_write(path, text)
            self.audit_store.failing = True

        with mock.patch.object(editor, "atomic_write_text", write):
            set_configured_model(config, "m:1")
        self.audit_store.failing = False

    def test_status_shows_allowed_then_blocked(self) -> None:
        """Status says whether protected actions are allowed, and lists unresolved ones."""
        self.run_cli("audit", "status")
        code, out, _ = self.run_cli("audit", "status")
        self.assertEqual(code, 0)
        self.assertIn("Protected:     allowed", out)
        self.lose_outcome()
        code, out, _ = self.run_cli("audit", "status")
        self.assertEqual(code, 0)
        self.assertIn("Protected:     BLOCKED in every CODER AI process: 1 action(s)", out)
        self.assertIn("config.changed requested at", out)
        self.assertNotIn(str(audit_isolation.FOLDER), out.replace(
            str(self.audit_store.path), ""))

    def test_blocked_action_says_not_done(self) -> None:
        """A protected CLI action while blocked exits 1 with 'Not done' and changes nothing."""
        self.lose_outcome()
        config = Path(tempfile.mkdtemp(dir=audit_isolation.FOLDER)) / "config.toml"
        with mock.patch("coder_ai.setup.initial.config_path", return_value=config), \
                mock.patch("coder_ai.setup.initial.log_dir", return_value=config.parent / "logs"), \
                mock.patch("coder_ai.setup.initial.run_wizard", return_value=0):
            code, _, err = self.run_cli("setup")
        self.assertEqual(code, 1)
        self.assertIn("Not done", err)
        self.assertIn("coder audit resolve", err)
        self.assertFalse(config.exists())

    def test_resolve_needs_confirmation_and_then_lifts_the_block(self) -> None:
        """Without a terminal or --yes it refuses; with --yes it records and unblocks."""
        code, out, _ = self.run_cli("audit", "resolve")
        self.assertEqual((code, "nothing to resolve" in out), (0, True))
        self.lose_outcome()
        with mock.patch("sys.stdin.isatty", return_value=False):
            code, out, err = self.run_cli("audit", "resolve")
        self.assertEqual(code, 1)
        self.assertIn("stay blocked", out)
        self.assertEqual(len(self.journal.unresolved()), 1)
        code, out, _ = self.run_cli("audit", "resolve", "--yes")
        self.assertEqual(code, 0)
        self.assertIn("Recorded 1 unknown outcome(s)", out)
        self.assertEqual(self.journal.unresolved(), ())
        self.assertEqual(self.outcomes("journal.reconciled"), ["succeeded"])
        set_configured_model(Path(tempfile.mkdtemp(dir=audit_isolation.FOLDER)) / "c.toml",
                             "m:2")
        self.assertTrue(self.audit_store.verify().ok)

    def test_resolve_with_an_unavailable_journal_is_not_done(self) -> None:
        """If the resolution cannot be recorded, nothing is resolved."""
        self.lose_outcome()
        with mock.patch.object(SQLiteJournalStore, "append",
                               side_effect=JournalUnavailable("The disk is full.", "disk_full")):
            code, _, err = self.run_cli("audit", "resolve", "--yes")
        self.assertEqual(code, 1)
        self.assertIn("Not done", err)
        self.assertEqual(len(self.journal.unresolved()), 1)

    def test_archive_is_refused_while_blocked(self) -> None:
        """Archiving would hide unresolved actions, so it is refused (exit 1)."""
        self.lose_outcome()
        code, _, err = self.run_cli("audit", "archive", "--yes")
        self.assertEqual(code, 1)
        self.assertIn("coder audit resolve", err)
        self.assertFalse(self.audit_store.archive_directory.exists()
                         and any(self.audit_store.archive_directory.iterdir()))


if __name__ == "__main__":
    unittest.main()
