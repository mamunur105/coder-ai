"""CODER AI interactive terminal application."""

import asyncio
import dataclasses
import functools
import json
import shutil
import subprocess
import sys
import threading
import time

from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.worker import Worker
from textual.containers import Container, Horizontal
from textual.widgets import Button, Footer, Header, Input, RichLog, Static

from coder_ai.agent import PlanError, PlanOrchestrator
from coder_ai.agent.report import (
    format_list,
    format_next,
    format_plan,
    format_plan_changes,
    format_status,
    format_task,
    status_line as plan_status_line,
)
from coder_ai.agent.validator import validate_plan
from coder_ai.config.settings import Settings
from coder_ai.context.limits import ContextOverflow, estimate_tokens, tool_turn_reserved_tokens
from coder_ai.context.manager import ContextManager
from coder_ai.context.report import format_changes, format_project, format_session
from coder_ai import audit
from coder_ai.model_registry import ModelRefused, ModelRegistry
from coder_ai.providers import ChatProvider, create_provider
from coder_ai.providers.base import ProviderError, StreamEnd, StreamInterrupted, TextDelta
from coder_ai.providers.models import ModelDescriptor
from coder_ai.models.report import clean_lines
from coder_ai.tools.capability import (
    CAP_FAILED,
    CAP_UNSUPPORTED,
    SOURCE_RUNTIME,
    Capability,
    model_digest,
)
from coder_ai.tools.executor import TurnState
from coder_ai.tools.permissions import ApprovalRequest
from coder_ai.tools.results import STATUS_REJECTED, STATUS_SUCCESS
from coder_ai.tools.runtime import ToolRuntime
from coder_ai.tools.session import (
    EVENT_ERROR,
    EVENT_REQUESTED,
    EVENT_RESULT,
    EVENT_RUNNING,
    EVENT_STOPPED,
    EVENT_TEXT,
    SYSTEM_PROMPT as TOOL_SYSTEM_PROMPT,
    ToolEvent,
    TurnOutcome,
)
from coder_ai.ui.approval import ApprovalScreen, ConfirmScreen

RESULT_PREVIEW_CHARS = 300
# Share of the context window kept free for tool results during a tool turn.
TOOL_RESULT_RESERVE = 0.25
COMMAND_HELP = (
    ("/project", "show what CODER AI knows about this project"),
    ("/refresh", "rescan the project now (only changed files are re-read)"),
    ("/session", "show this conversation's task, notes and storage"),
    ("/context", "show what the last request included and what did not fit"),
    ("/new", "start a new conversation (the current one stays saved)"),
    ("/clear", "erase the current conversation's messages and notes"),
    ("/task TEXT", "set the active task"),
    ("/require TEXT", "record a requirement you approved"),
    ("/decide TEXT", "record a decision"),
    ("/todo TEXT", "record an open item; /done N removes item N"),
    ("/plan ...", "plan a request as tasks and track them (/plan help)"),
    ("/provider", "show the active AI provider (change it with `coder provider`)"),
    ("/model [NAME]", "list models, or switch this session to NAME (asks first)"),
    ("/reviewers", "show whether external CLI reviewers are available"),
)
PLAN_HELP = (
    ("/plan create TEXT", "ask the local model for a draft plan (Esc cancels)"),
    ("/plan [status]", "progress, dependencies and the next task"),
    ("/plan show | list | next", "the full plan, saved plans, or the next task"),
    ("/plan validate", "check the plan for errors"),
    ("/plan approve", "approve the draft (only you can)"),
    ("/plan reject [REASON]", "reject the draft, or cancel an approved plan"),
    ("/plan answer N TEXT", "answer question N; plans again after the last blocking one"),
    ("/plan replan TEXT", "revise the plan; finished work is kept"),
    ("/plan retry", "plan the draft's request again"),
    ("/plan require TEXT", "add a requirement (then replan)"),
    ("/plan ACTION ID [NOTE]", "change a task: start, done, fail, block, unblock, pause, "
                                "reopen or cancel"),
    ("/plan priority ID LEVEL", "set a task's priority: high, medium or low"),
    ("/plan remove ID", "remove a task from a draft"),
    ("/plan use PLAN_ID", "switch to a saved plan"),
    ("/plan run TASK [--recover]", "run one approved task with tools (per-call approvals)"),
    ("/plan verify TASK", "re-run deterministic verification for a task"),
    ("/plan coordinate [--recover]", "run ready tasks in order (sequential)"),
    ("/plan report [TASK]", "execution report for one task or the whole plan"),
)
PLAN_TASK_ACTIONS = frozenset({"start", "done", "fail", "block", "unblock", "pause", "reopen", "cancel"})
PLAN_EXEC_ACTIONS = frozenset({"run", "verify", "coordinate", "report"})
NOTE_COMMANDS = {"/require": "requirements", "/decide": "decisions", "/todo": "open_items"}
COMMANDS = frozenset({"/help", "/done", *(item[0].split()[0] for item in COMMAND_HELP)})
PLAN_MODEL_ACTIONS = frozenset({"create", "replan", "answer", "retry"})
PLAN_ACTIONS = frozenset({"help", "list", "use", "status", "show", "next", "validate", "approve",
                          "reject", "require", "priority", "remove", *PLAN_EXEC_ACTIONS,
                          *PLAN_MODEL_ACTIONS, *PLAN_TASK_ACTIONS})


def clipboard_command(
    platform: str = sys.platform,
) -> tuple[list[str], str] | None:
    """Return the native clipboard command and its input encoding, if any."""
    if platform == "darwin":
        candidates = [(["pbcopy"], "utf-8")]
    elif platform == "win32":
        candidates = [(["clip"], "utf-16")]
    else:
        candidates = [
            (["wl-copy"], "utf-8"),
            (["xclip", "-selection", "clipboard"], "utf-8"),
            (["xsel", "--clipboard", "--input"], "utf-8"),
        ]

    for command, encoding in candidates:
        if shutil.which(command[0]):
            return command, encoding

    return None


class SafeRichLog(RichLog):
    """A RichLog that removes terminal control characters from everything written to it.

    Project content, notes, model replies and tool output are untrusted; Rich and Textual pass ESC
    and C1 characters through to the terminal, so they are removed here at the output boundary.
    """

    def write(self, content, *args, **kwargs):
        """Write text or Rich Text without control characters, keeping newlines and tabs."""
        if isinstance(content, Text):
            cleaned = clean_lines(content.plain)
            if cleaned != content.plain:
                # Only plain single-style Text is written here; spans would no longer line up.
                content = content.blank_copy(cleaned)
        elif isinstance(content, str):
            content = clean_lines(content)
        return super().write(content, *args, **kwargs)


class _StreamView:
    """Show a streaming answer: finished lines go to the log, the unfinished one to a live line.

    The conversation log only appends, so the line still being written is shown in a separate
    widget and moved into the log once it ends. All text passes clean_lines; it removes control
    characters one by one, so an escape sequence split across chunks is removed too.
    """

    def __init__(self, conversation: RichLog, live: Static, refresh: float) -> None:
        """Start with no text; the live line is redrawn at most every refresh seconds."""
        self.conversation = conversation
        self.live = live
        self.refresh = refresh
        self.tail = ""
        self.started = False
        self._shown_at = 0.0
        self._timer = None

    def add(self, text: str) -> None:
        """Add the next piece of the answer."""
        self.started = True
        lines, newline, self.tail = (self.tail + text).rpartition("\n")
        if newline:
            self.conversation.write(Text(clean_lines(lines)))
        self._show_live()

    def _show_live(self) -> None:
        """Redraw the unfinished line now, or schedule one redraw if it was just redrawn."""
        wait = self._shown_at + self.refresh - time.monotonic()
        if wait > 0:
            if self._timer is None:
                self._timer = self.live.set_timer(wait, self._redraw)
            return
        self._redraw()

    def _redraw(self) -> None:
        """Show the current unfinished line, hiding the live widget when it is empty."""
        self._timer = None
        self._shown_at = time.monotonic()
        self.live.update(Text(clean_lines(self.tail)))
        self.live.display = bool(self.tail)

    def finish(self) -> None:
        """Move the unfinished line into the log and hide the live widget."""
        if self._timer is not None:
            self._timer.stop()
            self._timer = None
        if self.tail:
            self.conversation.write(Text(clean_lines(self.tail)))
            self.tail = ""
        self.live.update("")
        self.live.display = False


class _ApprovalWaiter:
    """Carry one approval answer from the UI thread to a tool worker thread."""

    def __init__(self) -> None:
        """Start unanswered; anything but an explicit approval means no."""
        self.answered = threading.Event()
        self.approved = False

    def resolve(self, approved: bool | None) -> None:
        """Record the dialog's answer."""
        self.approved = approved is True
        self.answered.set()


class CoderApp(App):
    """Provide the interactive CODER AI terminal interface."""

    BINDINGS = [
        ("escape", "stop_tools", "Stop"),
        ("up", "history_back", "Previous prompt"),
        ("down", "history_forward", "Next prompt"),
    ]
    # The streaming answer's unfinished line is redrawn at most this often (seconds).
    LIVE_REFRESH = 0.05

    TITLE = "CODER AI"
    SUB_TITLE = "Hybrid AI Development System"

    CSS = """
    Screen {
        background: #10131a;
    }

    #main {
        height: 1fr;
        padding: 1 2;
    }

    #branding {
        height: 5;
        content-align: center middle;
        color: #a3e635;
        text-style: bold;
        border: round #3f6212;
    }

    #status {
        height: auto;
        padding: 1;
        color: #86efac;
    }

    #conversation {
        height: 1fr;
        border: round #374151;
        padding: 1;
        background: #151922;
    }

    #live-answer {
        height: auto;
        max-height: 8;
        padding: 0 2;
        display: none;
    }

    #prompt {
        margin-top: 1;
        border: round #65a30d;
    }

    #actions {
        height: 3;
        margin-top: 1;
        align: right middle;
    }

    #context-status {
        height: auto;
        padding: 0 1;
        color: #9ca3af;
    }

    #plan-status {
        height: auto;
        padding: 0 1;
        color: #c4b5fd;
    }

    #help {
        height: 2;
        color: #9ca3af;
        content-align: center middle;
    }

    Button {
        margin-left: 1;
    }
    """

    def __init__(self, settings: Settings | None = None,
                 tools: ToolRuntime | None = None,
                 context: ContextManager | None = None) -> None:
        """Initialize the local AI client, optional project tools, context and history."""
        super().__init__()
        self.tools = tools
        self.context = context
        self.plans = PlanOrchestrator(context) if context is not None else None
        self._plan_cancel: threading.Event | None = None
        self._plan_run_cancel: threading.Event | None = None
        self._prompt_history: list[str] = []
        self._history_cursor: int = -1
        self._activity_detail: str = ""
        self.capability: Capability | None = None
        self._turn: TurnState | None = None
        self._chat_worker: Worker | None = None
        self._chat_stop_requested = False
        settings = settings or Settings()
        self.settings = settings
        # Creating the provider never contacts it; Ollama is the default.
        self.provider: ChatProvider = create_provider(settings)
        self._model_registry: ModelRegistry | None = None
        self._switching = False
        # No external provider exists yet; integrations must set this only
        # from a real configuration and connection check.
        self.supervisor_status = "Not configured"
        self.last_answer = ""
        self.conversation_history = []

    @property
    def models(self) -> ModelRegistry:
        """Return the model registry for the current provider instance.

        A new instance (after a model switch) gets a registry that keeps the session's
        discovery cache when it is the same provider at the same endpoint.
        """
        registry = self._model_registry
        if registry is None or registry.provider is not self.provider:
            gate = self.tools.gate if self.tools is not None else None
            registry = (registry.for_provider(self.provider) if registry is not None
                        else ModelRegistry(self.provider, gate))
            self._model_registry = registry
        return registry

    def _busy(self) -> str | None:
        """Return what is running (chat, streaming, tools, planning or a switch), or None."""
        if self._chat_worker is not None:
            return "an answer is being streamed"
        if self._turn is not None:
            return "a tool turn is running"
        if self._plan_cancel is not None:
            return "planning is running"
        if self._plan_run_cancel is not None:
            return "a plan task is running"
        if self._switching:
            return "a model switch is waiting for your answer"
        if self.query_one("#prompt", Input).disabled:
            return "a request is running"
        return None

    @property
    def model_label(self) -> str:
        """Return the speaker label for answers from the configured model."""
        return f"AI ({self.provider.model})" if self.provider.model else "AI"

    def status_line(self, state: str = "") -> str:
        """Build the status text from the configured model, supervisor and audit journal."""
        if self.provider.model:
            local = f"Local AI: {self.provider.model}"
            if state:
                local = f"{local} ({state})"
        else:
            local = "Local AI: Not configured"

        from coder_ai.autonomy.config import load_autonomy_settings

        autonomy = load_autonomy_settings().level
        line = (f"● {local}  |  Autonomy: {autonomy}  |  "
                f"External Supervisor: {self.supervisor_status}")
        if self._activity_detail:
            line += f"  |  {self._activity_detail}"
        recording = audit.get_journal().status()
        if recording.blocked:
            line += "  |  Audit: unavailable, protected actions blocked"
        elif recording.available is False:
            line += "  |  Audit: unavailable"
        return clean_lines(line)

    # Audit journal ---------------------------------------------------------------

    def _audit_notice(self, notice: audit.AuditNotice) -> None:
        """Show an audit notice from any thread, without blocking the caller."""
        if threading.get_ident() == getattr(self, "_thread_id", None):
            self._show_audit_notice(notice)
        else:
            try:
                self.call_from_thread(self._show_audit_notice, notice)
            except RuntimeError:
                pass  # The app is not running (or is shutting down); status still shows it.

    def _show_audit_notice(self, notice: audit.AuditNotice) -> None:
        """Write the notice in the conversation and refresh the status line."""
        style = "bold red" if notice.level == "error" else "yellow"
        self._note(f"Audit: {notice.message}", style)
        try:
            self.query_one("#status", Static).update(self.status_line())
        except Exception:  # The status widget may already be gone during shutdown.
            pass

    def _record_lifecycle(self, type_: str) -> None:
        """Record that the terminal UI started or stopped (a diagnostic event)."""
        audit.get_journal().record(audit.AuditEvent(
            type_, audit.Outcome.SUCCEEDED, audit.actor("tui"), metadata={"interface": "tui"}))

    def compose(self) -> ComposeResult:
        """Build the terminal interface widgets."""
        yield Header()

        with Container(id="main"):
            yield Static(
                "CODER AI\nYOUR INTELLIGENT DEVELOPMENT TERMINAL",
                id="branding",
            )

            yield Static(
                self.status_line(),
                id="status",
                markup=False,
            )

            if self.context is not None:
                yield Static(
                    clean_lines(self.context.status_text()),
                    id="context-status",
                    markup=False,
                )
                yield Static(
                    "",
                    id="plan-status",
                    markup=False,
                )

            yield SafeRichLog(
                id="conversation",
                highlight=True,
                markup=True,
                wrap=True,
            )

            yield Static("", id="live-answer", markup=False)

            yield Input(
                placeholder="Describe what you want to build...",
                id="prompt",
            )

            with Horizontal(id="actions"):
                yield Button("Copy Last Answer", id="copy-answer")
                yield Button("Copy Conversation", id="copy-chat")

            yield Static(
                "Enter: Send  |  Esc: Stop  |  Up/Down: History  |  /help  |  Ctrl+Q: Quit"
                if self.context is not None else "Enter: Send  |  Esc: Stop  |  Ctrl+Q: Quit",
                id="help",
            )

        yield Footer()

    def on_mount(self) -> None:
        """Display the initial welcome message and start reporting audit problems."""
        journal = audit.get_journal()
        if self.context is not None:
            journal.project_id = audit.project_ref(self.context.project_id)
        journal.add_listener(self._audit_notice)
        self._record_lifecycle("app.started")
        conversation = self.query_one("#conversation", RichLog)

        conversation.write("[bold green]Welcome to CODER AI![/bold green]")
        if self.provider.model:
            conversation.write(
                Text(f"Local model: {self.provider.model} via {self.provider.info.name} at "
                     f"{self.provider.info.endpoint}")
            )
            conversation.write("Describe a programming task, or type /help for commands.")
            if self.context is not None:
                conversation.write(
                    Text("With an approved plan, use /plan run TASK to execute one step with tools.",
                         style="dim"))
        else:
            conversation.write(
                Text("No local model is configured. Run `coder doctor` for help.")
            )
        conversation.write("")
        if self.context is not None:
            self.load_context()
        if self.tools is not None and self.provider.model:
            self._announce_tools()

        self.query_one("#prompt", Input).focus()

    # Project and conversation context ----------------------------------------

    def _update_plan_status(self) -> None:
        """Show the active plan's status, or nothing when there is no plan."""
        if self.plans is not None:
            widget = self.query_one("#plan-status", Static)
            widget.update(clean_lines(plan_status_line(self.plans.plan)) if self.plans.plan else "")
            widget.display = self.plans.plan is not None

    def _update_context_status(self) -> None:
        """Show the current context state under the main status line."""
        if self.context is not None:
            self.query_one("#context-status", Static).update(clean_lines(self.context.status_text()))

    @work(thread=True, exclusive=True, group="context")
    def load_context(self) -> None:
        """Resume the saved session and bring the project index up to date."""
        context = self.context
        context.load()
        plan = self.plans.load()
        if plan is not None:
            self.call_from_thread(self._note, f"Active plan: {plan.summary} ({plan.status}). "
                                              "/plan shows its status.", "cyan")
        self.call_from_thread(self._update_plan_status)
        if not context.available:
            self.call_from_thread(self._note, f"Project context is off: {context.unavailable_reason} "
                                              "Conversation memory lasts only until you quit.")
        elif context.resumed:
            count = len(context.session.turns)
            self.call_from_thread(self._note, f"Continuing your previous conversation in this project "
                                              f"({count} messages). /new starts a fresh one; /help "
                                              "lists commands.", "cyan")
        changes = context.ensure_fresh()
        if context.available and context.index is not None:
            scope = "complete" if context.index.complete else \
                "partial: " + ", ".join(context.index.limits_hit)
            changed = f" {changes.summary()}." if changes is not None and changes.changed \
                and context.resumed else ""
            self.call_from_thread(self._note, f"Project context: {context.project_label()}, "
                                              f"{len(context.index.entries)} files indexed ({scope})."
                                              f"{changed}", "cyan")
        if context.save_error:
            self.call_from_thread(self._note, f"Context could not be saved ({context.save_error}); "
                                              "it is kept in memory for this run only.")
        self.call_from_thread(self._update_context_status)

    def _show_block(self, text: str, style: str = "cyan") -> None:
        """Write a multi-line command result."""
        conversation = self.query_one("#conversation", RichLog)
        conversation.write("")
        for line in text.splitlines():
            conversation.write(Text(line, style=style))

    def _command_help(self) -> str:
        """Return the list of context commands."""
        width = max(len(name) for name, _ in COMMAND_HELP)
        return "\n".join(["Commands:"] + [f"  {name:<{width}}  {text}" for name, text in COMMAND_HELP])

    def _provider_text(self) -> str:
        """Describe the active provider. Never shows or reads an API key."""
        from coder_ai.providers.credentials import env_var_name
        from coder_ai.providers.registry import provider_spec

        info = self.provider.info
        try:
            key = (f"an API key from the OS credential store, or {env_var_name(info.id)} if none "
                   "is stored" if provider_spec(info.id).requires_api_key else "no API key needed")
        except ValueError:
            key = "API key use unknown"
        return "\n".join([
            f"Provider: {info.name} ({info.id}), {'local' if info.local else 'cloud'}, "
            f"at {info.endpoint}; {key}.",
            f"Model: {self.provider.model}",
            "Change the provider with `coder provider use NAME` and manage API keys with "
            "`coder provider key`, outside this terminal; restart CODER AI afterwards.",
            "Models and their capabilities: /model. Switch this session's model: /model NAME.",
        ])

    # Models -----------------------------------------------------------------------

    def _model_command(self, argument: str) -> None:
        """List the models, or start switching this session to the named model."""
        if not argument:
            self._note("Asking for the models...", "dim")
            self.show_models()
            return
        busy = self._busy()
        if busy:
            self._note(f"The model was not changed: {busy}. Wait for it to finish, or press Esc "
                       "to stop it, then try again.")
            return
        self._switching = True
        self._note(f"Checking {argument}...", "dim")
        self.prepare_switch(argument)

    @work(thread=True, exclusive=True, group="models-list")
    def show_models(self) -> None:
        """List the active provider's models and this session's model's capabilities."""
        registry = self.models
        try:
            listed = registry.models()
        except ProviderError as error:
            self.call_from_thread(self._note, f"Could not list {self.provider.info.name}'s "
                                              f"models: {error}")
            return
        profile = registry.profile(self.provider.model) if self.provider.model else None
        self.call_from_thread(self._show_block, self._models_text(registry, listed, profile))

    def _models_text(self, registry: ModelRegistry, listed: list[ModelDescriptor],
                     profile) -> str:
        """Describe the models, marking this session's model, and its capability profile."""
        from coder_ai.model_registry import location

        info = self.provider.info
        active = registry.ref(self.provider.model) if self.provider.model else None
        rows = [(("*" if item.ref == active else " "), item.display_name,
                 item.availability.value.replace("_", " "), location(item),
                 f"tools: {registry.tool_state(item)}") for item in listed]
        if active is not None and all(item.ref != active for item in listed):
            missing = registry.lookup(self.provider.model)
            rows.append(("*", missing.display_name,
                         missing.availability.value.replace("_", " "), location(missing), ""))
        lines = [f"Models from {info.name} at {info.endpoint} (* this session's model):"]
        if rows:
            widths = [max(len(row[column]) for row in rows) for column in range(4)]
            lines += ["  " + "  ".join(cell.ljust(width) for cell, width in zip(row[:4], widths))
                      + "  " + row[4] for row in rows]
        else:
            lines.append("  No models are installed.")
        if profile is not None:
            lines += ["", f"Capabilities of {profile.ref.model_id} (support, evidence):"]
            for name, status in profile.capabilities.items():
                lines.append(f"  {name}: {status.support.value} ({status.source.value})")
            if self.capability is not None and self.capability.model == self.provider.model:
                lines.append(f"  project tools: {'on' if self.tools_active() else 'off'} "
                             f"({self.capability.state.replace('_', ' ')})")
        lines += ["", "Switch this session's model: /model NAME (asks first; your config file "
                      "is not changed). Remote models are refused."]
        return "\n".join(lines)

    def _switch_refused(self, text: str, style: str = "yellow") -> None:
        """End a switch attempt that did not reach confirmation."""
        self._switching = False
        self._note(text, style)

    @work(thread=True, exclusive=True, group="models-switch")
    def prepare_switch(self, name: str) -> None:
        """Check that the model may be selected, then ask for confirmation."""
        registry = self.models
        try:
            descriptor = registry.eligible(name)
        except ModelRefused as error:
            self.call_from_thread(self._switch_refused, f"The model was not changed: {error}")
            return
        if self.provider.model and registry.ref(self.provider.model) == descriptor.ref:
            self.call_from_thread(self._switch_refused,
                                  f"{descriptor.ref.model_id} is already this session's model.",
                                  "cyan")
            return
        self.call_from_thread(self._confirm_switch, descriptor, registry.tool_state(descriptor))

    def _confirm_switch(self, descriptor: ModelDescriptor, tools: str) -> None:
        """Ask before switching this session to an eligible model."""
        model = descriptor.ref.model_id
        details = "\n".join([
            f"Provider:        {self.provider.info.name}",
            f"Current model:   {self.provider.model or 'none'}",
            f"New model:       {model} (local, {descriptor.availability.value})",
            f"Tool-call test:  {tools} for this build",
            "",
            "Only this session changes; your config file is not changed (use `coder models use "
            "NAME` for that). The conversation is kept. Project tools stay off until the new "
            "model passes its tool-call test.",
        ])
        self.push_screen(ConfirmScreen(f"Switch this session to {model}?", details),
                         functools.partial(self._finish_switch, descriptor))

    def _record_switch(self, descriptor: ModelDescriptor, outcome: audit.Outcome,
                       problem: str | None = None) -> None:
        """Record a session model switch, declined or failed attempt (a normal event)."""
        model = audit.identifier(descriptor.ref.model_id)
        provider_id = descriptor.ref.provider_id
        audit.get_journal().record(audit.AuditEvent(
            "model.session_switched", outcome, audit.USER,
            resource=audit.Resource(audit.ResourceKind.MODEL, model),
            provider=audit.ProviderIdentity(provider_id if audit.is_provider_id(provider_id)
                                            else "unknown", model),
            error=audit.ErrorSummary("switch_failed", problem) if problem else None,
            metadata={"previous_model": audit.identifier(self.provider.model)}))

    def _finish_switch(self, descriptor: ModelDescriptor, confirmed: bool | None) -> None:
        """Switch to a new provider instance for the model, if confirmed and nothing is running."""
        self._switching = False
        model = descriptor.ref.model_id
        if not confirmed:
            self._record_switch(descriptor, audit.Outcome.CANCELLED)
            self._note("The model was not changed.", "cyan")
            return
        busy = self._busy()
        if busy:
            self._record_switch(descriptor, audit.Outcome.FAILED, busy)
            self._note(f"The model was not changed: {busy}.")
            return
        try:
            provider = create_provider(dataclasses.replace(self.settings, model=model))
        except ProviderError as error:
            self._record_switch(descriptor, audit.Outcome.FAILED, str(error))
            self._note(f"The model was not changed: {error}")
            return
        if provider.info.id != descriptor.ref.provider_id or provider.model != model:
            self._record_switch(descriptor, audit.Outcome.FAILED, "provider mismatch")
            self._note("The model was not changed: the new provider does not match.")
            return
        self._record_switch(descriptor, audit.Outcome.SUCCEEDED)
        # A new instance, never a changed live one; tools stay off until the new check passes.
        self.provider = provider
        self.settings = dataclasses.replace(self.settings, model=model)
        self.capability = None
        self._note(f"This session now uses {model} via {provider.info.name}. The conversation "
                   "is kept; your config file is unchanged.", "cyan")
        self.query_one("#status", Static).update(self.status_line("connected"))
        if self.context is not None:
            self.report_window(provider, model)
        if self.tools is not None:
            self._announce_tools()

    @work(thread=True, exclusive=True, group="window")
    def report_window(self, provider: ChatProvider, model: str) -> None:
        """Recompute and show the context window for a newly selected model."""
        window = self.context.window(provider, model)
        if provider is self.provider:
            self.call_from_thread(self._note, f"Context window for {model}: {window.tokens:,} "
                                              f"tokens ({window.source}).", "dim")
            self.call_from_thread(self._update_context_status)

    def handle_command(self, text: str) -> None:
        """Run a context command; one whose audit record cannot be written is not done."""
        try:
            self._handle_command(text)
        except audit.AuditUnavailable as error:
            self._note(f"Not done: {error}", "bold red")
            self.query_one("#status", Static).update(self.status_line())

    def _handle_command(self, text: str) -> None:
        """Run a context command typed into the prompt."""
        command, _, argument = text.partition(" ")
        command = command.lower()
        argument = argument.strip()
        context = self.context
        if command == "/help":
            self._show_block(self._command_help())
        elif command == "/project":
            self._show_block(format_project(context))
        elif command == "/refresh":
            self._note("Refreshing project context...", "dim")
            self.refresh_context()
        elif command == "/session":
            self._show_block(format_session(context))
        elif command == "/provider":
            self._show_block(self._provider_text())
        elif command == "/reviewers":
            from coder_ai.ui.reviewers import format_reviewer_status

            self._show_block(format_reviewer_status())
        elif command == "/model":
            self._model_command(argument)
        elif command == "/context":
            self._show_block(self._last_context_text())
        elif command == "/new":
            context.new_session()
            self._note("Started a new conversation. Earlier messages are no longer sent to the "
                       "model; the previous conversation stays saved.", "cyan")
        elif command == "/clear":
            context.clear_session()
            self.query_one("#conversation", RichLog).clear()
            self.conversation_history.clear()
            self.last_answer = ""
            self._note("Cleared this conversation's messages, task and notes.", "cyan")
        elif command == "/task":
            if argument:
                context.set_task(argument)
                self._note(f"Active task: {context.session.task}", "cyan")
            else:
                task = context.session.task
                self._note(f"Active task: {task} ({context.session.task_source})" if task
                           else "No active task. Use /task TEXT to set one.", "cyan")
        elif command in NOTE_COMMANDS:
            if not argument:
                self._note(f"Usage: {command} TEXT")
            else:
                context.add_note(NOTE_COMMANDS[command], argument)
                self._note(f"Recorded: {argument}", "cyan")
        elif command == "/done":
            removed = context.remove_note("open_items", int(argument)) if argument.isdigit() else None
            self._note(f"Done: {removed}" if removed else "Usage: /done N, where N is an open item "
                       "number from /session.", "cyan" if removed else "yellow")
        elif command == "/plan":
            try:
                self.handle_plan(argument)
            except PlanError as error:
                self._note(str(error))
            self._update_plan_status()
        self._update_context_status()

    # Plans ----------------------------------------------------------------------

    def handle_plan(self, argument: str) -> None:
        """Run a /plan action; only actions that need the model run in the background."""
        action, _, rest = argument.partition(" ")
        action = action.lower() or "status"
        rest = rest.strip()
        plans = self.plans
        if action not in PLAN_ACTIONS:
            raise PlanError(f"Unknown plan action {action!r}. Type /plan help.")
        if action == "help":
            width = max(len(name) for name, _ in PLAN_HELP)
            self._show_block("\n".join(["Plan commands (nothing is executed):"] + [
                f"  {name:<{width}}  {text}" for name, text in PLAN_HELP]))
        elif action in PLAN_MODEL_ACTIONS:
            self._start_planning(action, rest)
        elif action == "list":
            self._show_block(format_list(plans.plans(), plans.plan.id if plans.plan else None))
        elif action == "use":
            self._show_block(format_plan(plans.use(rest)))
        elif plans.plan is None:
            self._note("No active plan. Use /plan create TEXT to plan a request.", "cyan")
        elif action == "status":
            self._show_block(format_status(plans.plan))
        elif action == "show":
            self._show_block(format_plan(plans.plan))
        elif action == "next":
            self._show_block(format_next(plans.plan))
        elif action == "validate":
            report = validate_plan(plans.plan)
            self._show_block("\n".join(["The plan is valid." if report.ok else "The plan is not valid:"]
                                       + [f"Error:   {e}" for e in report.errors]
                                       + [f"Warning: {w}" for w in report.warnings]))
        elif action == "approve":
            plans.approve()
            self._note("Plan approved by you. Nothing has been executed; mark tasks as you work "
                       "(/plan start T1, /plan done T1).", "bold green")
        elif action == "reject":
            plan = plans.reject(rest)
            self._note(f"Plan {plan.status}. Its history is kept.", "cyan")
        elif action == "require":
            plans.add_requirement(rest)
            self._note("Requirement recorded. Use /plan replan TEXT to update the tasks.", "cyan")
        elif action in PLAN_TASK_ACTIONS:
            task_id, _, note = rest.partition(" ")
            if not task_id:
                raise PlanError(f"Usage: /plan {action} TASK_ID [NOTE]")
            self._show_block(format_task(plans.task_action(action, task_id, note.strip()), detail=False))
        elif action == "priority":
            task_id, _, level = rest.partition(" ")
            self._show_block(format_task(plans.set_priority(task_id, level), detail=False))
        elif action == "remove":
            plans.remove_task(rest)
            self._note(f"Removed {rest.upper()} from the draft.", "cyan")
        elif action == "run":
            task_id, recover = self._parse_plan_task_flags(rest)
            self._start_plan_task_run(task_id, recover=recover)
        elif action == "verify":
            task_id, _ = self._parse_plan_task_flags(rest)
            self._start_plan_task_verify(task_id)
        elif action == "coordinate":
            recover = "--recover" in rest.split()
            self._start_plan_coordinate(recover=recover)
        elif action == "report":
            from coder_ai.agent.execution_report import (
                build_plan_report,
                build_task_report,
                format_task_report_text,
            )
            from coder_ai.autonomy.config import load_autonomy_settings

            task_id = rest.split()[0].upper() if rest.strip() else ""
            if task_id:
                task = plans.plan.task(task_id)
                if task is None:
                    raise PlanError(f"No task {task_id} in this plan.")
                payload = build_task_report(plans.plan, task, model=self.provider.model,
                                            provider_id=self.provider.info.id)
                self._show_block(format_task_report_text(payload))
            else:
                report = build_plan_report(plans.plan, model=self.provider.model,
                                           provider_id=self.provider.info.id)
                lines = [format_task_report_text(item) for item in report.tasks]
                self._show_block("\n\n".join(lines))
            self._note(f"Autonomy: {load_autonomy_settings().level}", "dim")
        if plans.save_error:
            self._note(f"The plan could not be saved ({plans.save_error}); it is kept for this run only.")

    @staticmethod
    def _parse_plan_task_flags(rest: str) -> tuple[str, bool]:
        """Return a task id and whether --recover was requested."""
        parts = [part for part in rest.split() if part and not part.startswith("--")]
        recover = "--recover" in rest.split()
        if not parts:
            raise PlanError("Give a task id, for example T1.")
        return parts[0].upper(), recover

    def _require_plan_execution(self) -> None:
        """Refuse task execution when autonomy or tools block it."""
        from coder_ai.autonomy.config import load_autonomy_settings
        from coder_ai.autonomy.levels import allows_task_execution

        if not allows_task_execution(load_autonomy_settings().level):
            raise PlanError(
                "Autonomy is suggest-only: task execution is disabled in the terminal. "
                "Use `coder autonomy set approve_each_action`, or change tasks with /plan task.")
        if not self.tools_active():
            raise PlanError(
                "Project tools are not available for the active model. "
                "Wait for the tool-capable check, use /model to pick a verified model, "
                "or run `coder models test-tools`.")
        if self._plan_run_cancel is not None:
            raise PlanError("A plan task is already running. Press Esc to cancel it first.")

    def _set_activity(self, detail: str, state: str = "") -> None:
        """Update the status line with a short activity description."""
        self._activity_detail = detail
        self.query_one("#status", Static).update(self.status_line(state))

    def _clear_activity(self, state: str = "connected") -> None:
        """Clear the activity suffix on the status line."""
        self._activity_detail = ""
        self.query_one("#status", Static).update(self.status_line(state))

    def _start_plan_task_run(self, task_id: str, *, recover: bool) -> None:
        """Run one plan task in a background worker."""
        self._require_plan_execution()
        from coder_ai.ui.presenter import task_run_intro

        self._plan_run_cancel = threading.Event()
        self._note(task_run_intro(task_id, recover=recover), "cyan")
        self._set_activity(f"task {task_id}: running", "task run")
        self.query_one("#prompt", Input).disabled = True
        self.run_plan_task_worker(task_id, recover, self._plan_run_cancel)

    def _start_plan_task_verify(self, task_id: str) -> None:
        """Verify one task in the background."""
        if self._busy():
            raise PlanError(f"Busy: {self._busy()}.")
        self._note(f"Task {task_id}: running deterministic verification…", "dim")
        self.verify_plan_task_worker(task_id)

    def _start_plan_coordinate(self, *, recover: bool) -> None:
        """Coordinate the plan sequentially."""
        self._require_plan_execution()
        self._plan_run_cancel = threading.Event()
        self._note("Coordinating plan tasks in dependency order (sequential). Press Esc to cancel "
                   "after the current step.", "cyan")
        self._set_activity("plan: coordinating", "coordinate")
        self.query_one("#prompt", Input).disabled = True
        self.coordinate_plan_worker(recover, self._plan_run_cancel)

    @work(thread=True, exclusive=True, group="plan-run")
    def run_plan_task_worker(self, task_id: str, recover: bool, cancel: threading.Event) -> None:
        """Execute one plan task and post stage summaries to the conversation."""
        from coder_ai.ui.presenter import summarize_task_run_result

        plans = self.plans

        def on_progress(text: str) -> None:
            if text.strip():
                self.call_from_thread(self._note, text.strip(), "dim")

        def approver(request: ApprovalRequest) -> bool:
            self.call_from_thread(self._set_activity, f"task {task_id}: awaiting approval")
            approved = self._approve_from_thread(request)
            self.call_from_thread(self._set_activity, f"task {task_id}: running")
            return approved

        try:
            self.models.check_local(self.provider.model)
            result = plans.run_task(
                task_id,
                self.provider,
                self.provider.model,
                self.tools.registry,
                approver,
                self.capability,
                recover=recover,
                cancel=cancel,
                verify=True,
                apply_supervisor=True,
                on_event=on_progress,
            )
            for line in summarize_task_run_result(result):
                self.call_from_thread(self._note, line, "cyan")
        except (PlanError, ProviderError) as error:
            self.call_from_thread(self._note, str(error), "bold red")
        finally:
            self.call_from_thread(self._plan_run_finished)

    @work(thread=True, exclusive=True, group="plan-verify")
    def verify_plan_task_worker(self, task_id: str) -> None:
        """Run verification for one task."""
        try:
            outcome = self.plans.verify_task(task_id)
            from coder_ai.ui.presenter import format_verification

            self.call_from_thread(
                self._note,
                f"Task {task_id}: {format_verification(outcome.verification)}",
                "cyan" if outcome.verification.status == "passed" else "yellow",
            )
        except PlanError as error:
            self.call_from_thread(self._note, str(error), "bold red")
        finally:
            self.call_from_thread(self._update_plan_status)

    @work(thread=True, exclusive=True, group="plan-coordinate")
    def coordinate_plan_worker(self, recover: bool, cancel: threading.Event) -> None:
        """Run sequential coordination and summarize the report."""

        def approver(request: ApprovalRequest) -> bool:
            self.call_from_thread(self._set_activity, "coordinate: awaiting approval")
            approved = self._approve_from_thread(request)
            self.call_from_thread(self._set_activity, "coordinate: running")
            return approved

        from coder_ai.ui.presenter import coordination_summary

        try:
            outcome = self.plans.coordinate_plan(
                self.provider,
                self.provider.model,
                self.tools.registry,
                approver,
                self.capability,
                recover=recover,
                cancel=cancel,
            )
            self.call_from_thread(self._note, coordination_summary(outcome.report), "cyan")
        except (PlanError, ProviderError) as error:
            self.call_from_thread(self._note, str(error), "bold red")
        finally:
            self.call_from_thread(self._plan_run_finished)

    def _plan_run_finished(self) -> None:
        """Re-enable the prompt after a plan task or coordination run."""
        self._plan_run_cancel = None
        self._clear_activity("connected")
        self._update_plan_status()
        self._update_context_status()
        prompt_input = self.query_one("#prompt", Input)
        prompt_input.disabled = False
        prompt_input.focus()

    def _start_planning(self, action: str, text: str) -> None:
        """Check the arguments, then plan with the model in a worker thread."""
        if self._plan_cancel is not None:
            raise PlanError("Planning is already running; press Esc to cancel it.")
        if not self.provider.model:
            raise PlanError("No local model is configured.")
        if action in ("create", "replan") and not text:
            raise PlanError(f"Usage: /plan {action} TEXT")
        number = None
        if action == "answer":
            first, _, text = text.partition(" ")
            if not first.isdigit() or not text.strip():
                raise PlanError("Usage: /plan answer N TEXT")
            number = int(first)
        if action in ("replan", "answer", "retry") and self.plans.plan is None:
            raise PlanError("No active plan. Use /plan create TEXT to plan a request.")
        self._plan_cancel = threading.Event()
        self._note(f"Planning with {self.provider.model}; nothing is executed. Press Esc to cancel.", "dim")
        self.query_one("#status", Static).update(self.status_line("planning..."))
        self.run_planning(action, text.strip(), number, self._plan_cancel)

    @work(thread=True, exclusive=True, group="plan")
    def run_planning(self, action: str, text: str, number: int | None,
                     cancel: threading.Event) -> None:
        """Create, answer, retry or replan in the background and show the result."""
        plans = self.plans
        message = ""
        try:
            self.models.check_local(self.provider.model)
            if action == "create":
                plan = plans.create(text, self.provider, self.provider.model, cancel)
            elif action == "retry":
                plan = plans.retry(self.provider, self.provider.model, cancel)
            elif action == "answer":
                plan, replanned = plans.answer(number, text, self.provider, self.provider.model, cancel)
                message = "Planned again with your answer." if replanned else "Answer recorded."
            else:
                plan, changes = plans.replan(text, self.provider, self.provider.model, cancel)
                message = format_plan_changes(changes, [])
            notes = format_plan_changes(None, plans.notes)
            self.call_from_thread(self._show_block, format_plan(plan))
            if plan.planning_error:
                self.call_from_thread(self._note, f"Planning did not finish: {plan.planning_error}",
                                      "bold red")
            for line in (message, notes):
                if line:
                    self.call_from_thread(self._note, line, "cyan")
        except (PlanError, ProviderError) as error:
            self.call_from_thread(self._note, str(error), "bold red")
        finally:
            self.call_from_thread(self._planning_finished)

    def _planning_finished(self) -> None:
        """Allow new planning and refresh the status lines."""
        self._plan_cancel = None
        self.query_one("#status", Static).update(self.status_line("connected"))
        self._update_plan_status()
        self._update_context_status()

    def _last_context_text(self) -> str:
        """Describe what the last request sent to the model."""
        context = self.context
        built = context.last_built
        window = context.last_window
        if built is None:
            return "No request has been sent yet in this run."
        lines = [f"Last request: {built.summary()}"]
        if window is not None:
            lines.append(f"Window: {window.detail}")
        lines.append("Included: " + ("; ".join(built.included) or "only your message"))
        return "\n".join(lines)

    @work(thread=True, exclusive=True, group="context")
    def refresh_context(self) -> None:
        """Rescan the project in the background and report the changes."""
        changes = self.context.refresh()
        self.call_from_thread(self._show_block, format_changes(changes))
        self.call_from_thread(self._update_context_status)

    def _context_notice(self) -> None:
        """Mention context that did not fit in the last request."""
        built = self.context.last_built if self.context is not None else None
        if built is not None and built.omitted:
            self._note("Context did not fit: " + "; ".join(built.omitted) + ". /context for details.",
                       "dim")
        self._update_context_status()

    # Project tools ------------------------------------------------------------

    def _note(self, text: str, style: str = "yellow") -> None:
        """Write a system notice to the conversation."""
        self.query_one("#conversation", RichLog).write(Text(text, style=style))

    def _announce_tools(self) -> None:
        """Explain whether tools are available, verifying first if unknown."""
        if self.tools.workspace is None:
            self._note(f"Project tools are disabled: {self.tools.unavailable_reason}")
            return
        self._note(f"Checking whether {self.provider.model} can use project tools...")
        self.check_tool_capability(self.provider.model, self.provider)

    @work(thread=True, exclusive=True, group="capability")
    def check_tool_capability(self, model: str, provider: ChatProvider | None = None) -> None:
        """Use a saved result for this provider's exact model build, or test it, in the background.

        The provider instance is passed in, so a result can never be applied to a model the
        session has switched to in the meantime. A remote model is refused before any test
        prompt is sent.
        """
        provider = provider or self.provider
        name = provider.info.name
        if not provider.capabilities.native_tool_calling:
            # Unsupported is reported as such; tools are never enabled by assumption.
            capability = Capability(model, CAP_UNSUPPORTED, SOURCE_RUNTIME,
                                    f"{name} does not support native structured tool calls.")
            self.call_from_thread(self._capability_ready, capability, provider)
            return
        try:
            registry = self.models
            if registry.provider is not provider:
                registry = registry.for_provider(provider)
            registry.check_local(model)
        except ProviderError as error:
            self.call_from_thread(self._note, f"Project tools are disabled: {error}")
            return
        digest = model_digest(provider, model)
        capability = self.tools.gate.known(model, digest, provider.info.id)
        if capability is None and digest is None:
            capability = Capability(model, CAP_FAILED, SOURCE_RUNTIME,
                                    f"{name} did not list this model, so it could not be tested.")
        elif capability is None:
            self.call_from_thread(self._note, "Testing structured tool calling with 3 harmless "
                                              "prompts (nothing is executed)...")
            capability = self.tools.gate.verify(provider, model, digest)
        self.call_from_thread(self._capability_ready, capability, provider)

    def _capability_ready(self, capability: Capability, provider: ChatProvider | None = None) -> None:
        """Show the verification result if it is for the active provider instance and model."""
        if provider is not None and provider is not self.provider:
            return  # The session switched models while the check ran.
        if capability.model == self.provider.model:
            self.capability = capability
            self._note(capability.notice())

    def tools_active(self) -> bool:
        """Return True only when the workspace is valid and tool calling is verified."""
        return (self.tools is not None and self.tools.workspace is not None
                and self.capability is not None and self.capability.enabled
                and self.capability.model == self.provider.model)

    @work(thread=True, exclusive=True, group="tools")
    def run_tool_turn(self, prompt: str) -> None:
        """Answer a prompt with structured tool calls, in a worker thread."""
        try:
            self.models.check_local(self.provider.model)
        except ProviderError as error:
            self.call_from_thread(self._turn_finished, TurnOutcome(error=str(error)))
            self.call_from_thread(self._note, str(error), "bold red")
            return
        session = self.tools.session(self.provider, self.provider.model, self._approve_from_thread)
        context_text, history = "", None
        if self.context is not None:
            definitions = json.dumps(self.provider.tool_definitions(self.tools.registry.specs()))
            window = self.context.window(self.provider, self.provider.model)
            reserved = tool_turn_reserved_tokens(
                window.tokens, TOOL_SYSTEM_PROMPT + definitions,
                self.context.settings.response_tokens, TOOL_RESULT_RESERVE)
            try:
                built = self.context.prepare(
                    prompt, self.provider, self.provider.model, base_system="",
                    reserved_tokens=reserved)
            except ContextOverflow as error:
                self.call_from_thread(self._turn_finished, TurnOutcome(error=str(error)))
                self.call_from_thread(self._note, str(error), "bold red")
                return
            # Project context goes in a separate data message (Phase 4.2); the tool
            # session's own system prompt is the only system message.
            context_text, history = built.context_text, built.history
        state = TurnState(self.tools.limits)
        self._turn = state
        outcome = session.run_turn(prompt, self._post_event, state, context_text, history)
        session.executor.close()
        if self.context is not None and outcome.final_text:
            self.context.record_exchange(prompt, outcome.final_text)
        self.call_from_thread(self._turn_finished, outcome)

    def _post_event(self, event: ToolEvent) -> None:
        """Forward a tool event from the worker thread to the UI thread."""
        self.call_from_thread(self._show_event, event)

    def _approve_from_thread(self, request: ApprovalRequest) -> bool:
        """Show the approval dialog and wait for an explicit answer."""
        waiter = _ApprovalWaiter()
        self.call_from_thread(self.push_screen, ApprovalScreen(request), waiter.resolve)
        while not waiter.answered.wait(0.1):
            if self._turn is not None and self._turn.cancel.is_set():
                self.call_from_thread(self._close_approval)
                return False
        label = "Approved by you" if waiter.approved else "Rejected by you"
        self._post_event(ToolEvent(EVENT_RESULT, label, tool=request.tool))
        return waiter.approved

    def _close_approval(self) -> None:
        """Close an open approval dialog after the turn was cancelled."""
        if isinstance(self.screen, ApprovalScreen):
            self.screen.dismiss(False)

    def _show_event(self, event: ToolEvent) -> None:
        """Display one tool event, keeping each kind visually distinct."""
        conversation = self.query_one("#conversation", RichLog)
        if event.kind == EVENT_TEXT:
            conversation.write(Text(f"{self.model_label}:", style="bold green"))
            conversation.write(Text(event.text))
        elif event.kind == EVENT_REQUESTED:
            arguments = json.dumps(event.arguments, ensure_ascii=False, default=str)
            conversation.write(Text(f"Tool requested: {event.tool or '(invalid)'} {arguments}",
                                    style="magenta"))
        elif event.kind == EVENT_RUNNING:
            self._activity_detail = f"tool: {event.tool}"
            self.query_one("#status", Static).update(self.status_line("tools"))
            conversation.write(Text(f"Running {event.tool}...", style="dim"))
        elif event.kind == EVENT_RESULT and event.result is None:
            style = "bold green" if event.text.startswith("Approved") else "bold red"
            conversation.write(Text(f"{event.text}: {event.tool}", style=style))
        elif event.kind == EVENT_RESULT:
            self._show_result(conversation, event)
        elif event.kind == EVENT_STOPPED:
            conversation.write(Text(f"Stopped: {event.text}", style="bold yellow"))
        elif event.kind == EVENT_ERROR:
            conversation.write(Text(f"Tool error: {event.text}", style="bold red"))

    def _show_result(self, conversation: RichLog, event: ToolEvent) -> None:
        """Display a tool result or failure with a short preview."""
        result = event.result
        if result.status == STATUS_SUCCESS:
            preview = json.dumps(result.content, ensure_ascii=False, default=str)
            if len(preview) > RESULT_PREVIEW_CHARS:
                preview = preview[:RESULT_PREVIEW_CHARS] + "..."
            conversation.write(Text(f"Tool result ({result.tool}, {result.duration_seconds}s): "
                                    f"{preview}", style="cyan"))
        elif result.status == STATUS_REJECTED:
            conversation.write(Text(f"Not run ({result.tool}): {result.error}", style="red"))
        else:
            conversation.write(Text(f"Tool {result.status} ({result.tool}): {result.error}",
                                    style="red"))
        self.conversation_history.append(f"Tool {result.tool}: {result.status}")
        if self.context is not None:
            path = result.content.get("path") if isinstance(result.content, dict) else None
            summary = result.error or f"returned {len(json.dumps(result.content, default=str))} characters"
            self.context.record_tool_result(result.tool, result.status, summary,
                                            path if isinstance(path, str) else None)

    def _turn_finished(self, outcome: TurnOutcome) -> None:
        """Record the final answer and re-enable the prompt."""
        self._turn = None
        if outcome.final_text:
            self.last_answer = outcome.final_text
            self.conversation_history.append(f"{self.model_label}:\n{outcome.final_text}")
        name = self.provider.info.name
        state = f"connection error, check {name}" if outcome.error and name in outcome.error \
            else "connected"
        self._clear_activity(state)
        if self.context is not None:
            self._context_notice()
        prompt_input = self.query_one("#prompt", Input)
        prompt_input.disabled = False
        prompt_input.focus()

    def action_stop_tools(self) -> None:
        """Stop a streaming answer at once, the running tool turn after its step, or planning."""
        if self._chat_worker is not None and not self._chat_stop_requested:
            self._chat_stop_requested = True
            self._chat_worker.cancel()
        if self._plan_cancel is not None and not self._plan_cancel.is_set():
            self._plan_cancel.set()
            self._note("Cancelling planning; the model's reply will be discarded and your "
                       "request kept.")
        if self._plan_run_cancel is not None and not self._plan_run_cancel.is_set():
            self._plan_run_cancel.set()
            self._note("Cancelling after the current tool step…")
        if self._turn is not None and not self._turn.cancel.is_set():
            self._turn.cancel.set()
            self._note("Stopping after the current step...")

    def on_unmount(self) -> None:
        """Cancel any streaming answer, running turn or planning so workers can finish."""
        journal = audit.get_journal()
        journal.remove_listener(self._audit_notice)
        self._record_lifecycle("app.stopped")
        if self._chat_worker is not None:
            self._chat_worker.cancel()
        if self._plan_cancel is not None:
            self._plan_cancel.set()
        if self._plan_run_cancel is not None:
            self._plan_run_cancel.set()
        if self._turn is not None:
            self._turn.cancel.set()
        self._activity_detail = ""

    def action_history_back(self) -> None:
        """Recall an earlier prompt when the input field is focused."""
        prompt_input = self.query_one("#prompt", Input)
        if prompt_input.disabled or not self._prompt_history:
            return
        if self._history_cursor < 0:
            self._history_cursor = len(self._prompt_history)
        if self._history_cursor > 0:
            self._history_cursor -= 1
            prompt_input.value = self._prompt_history[self._history_cursor]

    def action_history_forward(self) -> None:
        """Move forward in prompt history."""
        prompt_input = self.query_one("#prompt", Input)
        if prompt_input.disabled or self._history_cursor < 0:
            return
        if self._history_cursor < len(self._prompt_history) - 1:
            self._history_cursor += 1
            prompt_input.value = self._prompt_history[self._history_cursor]
        else:
            self._history_cursor = -1
            prompt_input.value = ""

    def _remember_prompt(self, prompt: str) -> None:
        """Store a submitted prompt for Up/Down history."""
        if self._prompt_history and self._prompt_history[-1] == prompt:
            self._history_cursor = -1
            return
        self._prompt_history.append(prompt)
        if len(self._prompt_history) > 200:
            self._prompt_history.pop(0)
        self._history_cursor = -1

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """Send a submitted prompt to the local AI."""
        prompt = event.value.strip()

        if not prompt:
            return

        if self.context is not None and prompt.split()[0].lower() in COMMANDS:
            event.input.clear()
            self._remember_prompt(prompt)
            self.handle_command(prompt)
            return

        conversation = self.query_one("#conversation", RichLog)

        if not self.provider.model:
            conversation.write("[bold red]No local model configured.[/bold red]")
            conversation.write(
                Text("Set ollama.model in your config file, then restart CODER AI.")
            )
            return

        conversation.write("")
        conversation.write("[bold cyan]You:[/bold cyan]")
        conversation.write(Text(prompt))

        self.conversation_history.append(f"You:\n{prompt}")

        self._remember_prompt(prompt)
        event.input.clear()
        event.input.disabled = True
        self._set_activity("chat", "thinking...")

        if self.tools_active():
            self.run_tool_turn(prompt)
        elif self.context is not None:
            self._chat_stop_requested = False
            self._chat_worker = self.stream_answer(prompt)
        else:
            self.ask_model(prompt)

    @work
    async def ask_model(self, prompt: str) -> None:
        """Run the chat request without blocking the terminal UI."""
        conversation = self.query_one("#conversation", RichLog)

        try:
            try:
                await asyncio.to_thread(self.models.check_local, self.provider.model)
            except ModelRefused as error:
                self._note(f"Model refused: {error}", "bold red")
                self.query_one("#status", Static).update(self.status_line("model refused"))
                return
            if self.context is None:
                response = await asyncio.to_thread(
                    self.provider.ask,
                    prompt,
                )
            else:
                response = await self._ask_with_context(prompt)
                if response is None:
                    return

            self.last_answer = response
            self.conversation_history.append(f"{self.model_label}:\n{response}")

            conversation.write(Text(f"{self.model_label}:", style="bold green"))
            conversation.write(Text(response))

            self.query_one("#status", Static).update(
                self.status_line("connected")
            )
            if self.context is not None:
                self._context_notice()

        except Exception as error:
            conversation.write("[bold red]Connection Error:[/bold red]")
            conversation.write(Text(str(error)))

            self.query_one("#status", Static).update(
                self.status_line(f"connection error, check {self.provider.info.name}")
            )

        finally:
            prompt_input = self.query_one("#prompt", Input)
            prompt_input.disabled = False
            prompt_input.focus()

    @work(exclusive=True, group="chat")
    async def stream_answer(self, prompt: str) -> None:
        """Stream the answer to a prompt with project context and memory into the conversation.

        Runs as a task on the UI's event loop, so Escape or closing the app cancels it at once,
        even before the first token, and the provider closes its connection. Only a complete
        answer is saved to memory; a stopped or interrupted one stays visible but is not saved.
        """
        conversation = self.query_one("#conversation", RichLog)
        live = self.query_one("#live-answer", Static)
        view = _StreamView(conversation, live, self.LIVE_REFRESH)
        closing = False
        try:
            try:
                await asyncio.to_thread(self.models.check_local, self.provider.model)
            except ModelRefused as error:
                self._note(f"Model refused: {error}", "bold red")
                self.query_one("#status", Static).update(self.status_line("model refused"))
                return
            try:
                built = await asyncio.to_thread(self.context.prepare, prompt, self.provider,
                                                self.provider.model)
            except ContextOverflow as error:
                self._note(str(error), "bold red")
                self.query_one("#status", Static).update(self.status_line())
                return
            async for event in self.provider.stream_chat(built.messages):
                if isinstance(event, TextDelta):
                    if not view.started:
                        conversation.write(Text(f"{self.model_label}:", style="bold green"))
                        self._set_activity("streaming answer", "generating...")
                    view.add(event.text)
                elif isinstance(event, StreamEnd):
                    self._chat_worker = None  # Complete: Escape no longer stops this answer.
                    if not view.started:
                        conversation.write(Text(f"{self.model_label}:", style="bold green"))
                    view.finish()
                    response = event.reply.content
                    self.context.record_exchange(prompt, response)
                    self.last_answer = response
                    self.conversation_history.append(f"{self.model_label}:\n{response}")
                    self.query_one("#status", Static).update(self.status_line("connected"))
                    self._context_notice()
                    self._clear_activity("connected")
        except asyncio.CancelledError:
            closing = not self._chat_stop_requested  # Shutdown: the widgets may be gone.
            if not closing:
                view.finish()
                self._note("Stopped: the answer was cut short and not saved to the conversation."
                           if view.started else "Stopped before the model answered; nothing "
                           "was saved.")
                self._clear_activity("connected")
            raise
        except StreamInterrupted as error:
            view.finish()
            self._note(f"Interrupted: {error} The partial answer above was not saved.",
                       "bold red")
            self._clear_activity(f"connection error, check {self.provider.info.name}")
        except Exception as error:  # Shown like the non-streaming path; the app keeps running.
            view.finish()
            conversation.write("[bold red]Connection Error:[/bold red]")
            conversation.write(Text(str(error)))
            self._clear_activity(f"connection error, check {self.provider.info.name}")
        finally:
            self._chat_worker = None
            if not closing:
                prompt_input = self.query_one("#prompt", Input)
                prompt_input.disabled = False
                prompt_input.focus()

    async def _ask_with_context(self, prompt: str) -> str | None:
        """Send the prompt with project context and memory; None if it could not fit.

        The interactive UI streams instead (stream_answer); this non-streaming path is kept for
        callers that want the whole answer at once.
        """
        try:
            built = await asyncio.to_thread(self.context.prepare, prompt, self.provider,
                                            self.provider.model)
        except ContextOverflow as error:
            self._note(str(error), "bold red")
            self.query_one("#status", Static).update(self.status_line())
            return None
        reply = await asyncio.to_thread(self.provider.chat, built.messages)
        response = reply.content
        await asyncio.to_thread(self.context.record_exchange, prompt, response)
        return response

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Handle clipboard actions for answers and conversations."""
        if event.button.id == "copy-answer":
            if not self.last_answer:
                self.notify("No AI answer available yet.", severity="warning")
                return

            self.copy_text(self.last_answer, "Last answer copied!")

        elif event.button.id == "copy-chat":
            if not self.conversation_history:
                self.notify("No conversation available.", severity="warning")
                return

            full_chat = "\n\n".join(self.conversation_history)
            self.copy_text(full_chat, "Conversation copied!")

    def copy_text(self, content: str, message: str) -> None:
        """Copy text to the system clipboard and notify the user."""
        native = clipboard_command()

        try:
            if native is None:
                # No native tool found; use the terminal's OSC 52 support.
                self.copy_to_clipboard(content)
            else:
                command, encoding = native
                from coder_ai.providers.credentials import child_environment

                subprocess.run(
                    command,
                    input=content.encode(encoding),
                    check=True,
                    timeout=5,
                    env=child_environment(),
                )
            self.notify(message)
        except (OSError, subprocess.SubprocessError) as error:
            self.notify(
                f"Clipboard error: {error}",
                severity="error",
            )
