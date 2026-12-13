"""Approval dialog for protected tool actions; rejecting is always the default."""

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Static

from coder_ai.autonomy.config import load_autonomy_settings
from coder_ai.autonomy.levels import describe_level
from coder_ai.models.report import clean_lines, json_text
from coder_ai.tools.permissions import ApprovalRequest, PermissionLevel

CONFIRM_WORD = "approve"
_SENSITIVE_ARG_KEYS = frozenset({"content", "new_content", "text", "patch", "body"})


class ApprovalScreen(ModalScreen[bool]):
    """Ask the user to approve or reject one protected tool action."""

    BINDINGS = [("escape", "reject", "Reject")]

    CSS = """
    ApprovalScreen {
        align: center middle;
    }

    #approval {
        width: 80%;
        max-width: 100;
        height: auto;
        padding: 1 2;
        border: thick #f59e0b;
        background: #151922;
    }

    #approval-title {
        text-style: bold;
        color: #fbbf24;
        margin-bottom: 1;
    }

    #approval-buttons {
        height: 3;
        margin-top: 1;
        align: right middle;
    }

    #approval-buttons Button {
        margin-left: 1;
    }
    """

    def __init__(self, request: ApprovalRequest) -> None:
        """Store the request to display."""
        super().__init__()
        self.request = request

    @staticmethod
    def _safe_arguments(arguments: dict) -> dict:
        """Return argument names and short values; omit large text bodies."""
        safe: dict = {}
        for key, value in arguments.items():
            if key in _SENSITIVE_ARG_KEYS and isinstance(value, str):
                safe[key] = f"<{len(value)} characters>"
            elif isinstance(value, str) and len(value) > 120:
                safe[key] = value[:120] + "…"
            else:
                safe[key] = value
        return safe

    def details(self) -> str:
        """Return the description of the requested action, without terminal control characters."""
        request = self.request
        autonomy = load_autonomy_settings().level
        policy_hint = {
            PermissionLevel.READ_ONLY: "Policy: read-only (allowed).",
            PermissionLevel.WRITE_REQUIRES_APPROVAL: "Policy: write — needs your approval.",
            PermissionLevel.COMMAND_REQUIRES_APPROVAL: "Policy: command — needs your approval.",
            PermissionLevel.EXTERNAL_REQUIRES_APPROVAL: "Policy: external — needs approval and egress consent.",
        }.get(request.permission, "Policy: protected action.")
        lines = [
            f"Autonomy:    {autonomy} ({describe_level(autonomy)})",
            policy_hint,
            f"Tool:        {request.tool}",
            f"Action:      {request.action}",
            f"Target:      {request.target}",
            f"Arguments:   {json_text(self._safe_arguments(request.arguments), indent=None)}",
            f"Impact:      {request.impact}",
            "",
            "The model asked for this. Reject is the default; Approve only if you want it to run.",
        ]
        if request.destructive:
            lines.append(f"Destructive: type '{CONFIRM_WORD}' below to enable Approve.")
        return clean_lines("\n".join(lines))

    def compose(self) -> ComposeResult:
        """Build the dialog with Reject focused by default."""
        with Vertical(id="approval"):
            yield Static("Approve this action?", id="approval-title")
            yield Static(self.details(), id="approval-details", markup=False)
            if self.request.destructive:
                yield Input(placeholder=f"Type {CONFIRM_WORD} to enable Approve", id="approval-confirm")
            with Horizontal(id="approval-buttons"):
                yield Button("Reject", id="reject", variant="primary")
                yield Button("Approve", id="approve", variant="warning",
                             disabled=self.request.destructive)

    def on_mount(self) -> None:
        """Focus Reject so Enter never approves by accident."""
        self.query_one("#reject", Button).focus()

    def on_input_changed(self, event: Input.Changed) -> None:
        """Enable Approve only after the confirmation word is typed."""
        event.stop()
        self.query_one("#approve", Button).disabled = event.value.strip().lower() != CONFIRM_WORD

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """Ignore Enter in the confirmation box; it must not approve."""
        event.stop()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Close the dialog with the chosen answer."""
        event.stop()
        self.dismiss(event.button.id == "approve")

    def action_reject(self) -> None:
        """Reject on Escape."""
        self.dismiss(False)


class ConfirmScreen(ModalScreen[bool]):
    """Ask a yes/no question; No is focused, and Escape or Enter on No declines."""

    BINDINGS = [("escape", "decline", "No")]

    CSS = """
    ConfirmScreen {
        align: center middle;
    }

    #confirm {
        width: 80%;
        max-width: 100;
        height: auto;
        padding: 1 2;
        border: thick #38bdf8;
        background: #151922;
    }

    #confirm-title {
        text-style: bold;
        color: #7dd3fc;
        margin-bottom: 1;
    }

    #confirm-buttons {
        height: 3;
        margin-top: 1;
        align: right middle;
    }

    #confirm-buttons Button {
        margin-left: 1;
    }
    """

    def __init__(self, title: str, details: str) -> None:
        """Store the question and its explanation."""
        super().__init__()
        self.title_text = title
        self.details = details

    def compose(self) -> ComposeResult:
        """Build the dialog with No focused by default."""
        with Vertical(id="confirm"):
            yield Static(clean_lines(self.title_text), id="confirm-title", markup=False)
            yield Static(clean_lines(self.details), id="confirm-details", markup=False)
            with Horizontal(id="confirm-buttons"):
                yield Button("No", id="no", variant="primary")
                yield Button("Yes", id="yes", variant="warning")

    def on_mount(self) -> None:
        """Focus No so Enter never confirms by accident."""
        self.query_one("#no", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Close the dialog with the chosen answer."""
        event.stop()
        self.dismiss(event.button.id == "yes")

    def action_decline(self) -> None:
        """Decline on Escape."""
        self.dismiss(False)
