"""CODER AI interactive terminal application."""

import asyncio
import shutil
import subprocess
import sys

from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.containers import Container, Horizontal
from textual.widgets import Button, Footer, Header, Input, RichLog, Static

from core.ollama_client import OllamaClient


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


class CoderApp(App):
    """Provide the interactive CODER AI terminal interface."""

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
        height: 3;
        padding: 1;
        color: #86efac;
    }

    #conversation {
        height: 1fr;
        border: round #374151;
        padding: 1;
        background: #151922;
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

    #help {
        height: 2;
        color: #9ca3af;
        content-align: center middle;
    }

    Button {
        margin-left: 1;
    }
    """

    def __init__(self) -> None:
        """Initialize the local AI client and conversation history."""
        super().__init__()
        self.ollama = OllamaClient()
        self.last_answer = ""
        self.conversation_history = []

    def compose(self) -> ComposeResult:
        """Build the terminal interface widgets."""
        yield Header()

        with Container(id="main"):
            yield Static(
                "CODER AI\nYOUR INTELLIGENT DEVELOPMENT TERMINAL",
                id="branding",
            )

            yield Static(
                "● Local AI Ready  |  Developer: Qwen  |  Supervisor: Claude",
                id="status",
            )

            yield RichLog(
                id="conversation",
                highlight=True,
                markup=True,
                wrap=True,
            )

            yield Input(
                placeholder="Describe what you want to build...",
                id="prompt",
            )

            with Horizontal(id="actions"):
                yield Button("Copy Last Answer", id="copy-answer")
                yield Button("Copy Conversation", id="copy-chat")

            yield Static(
                "Enter: Send Prompt    Ctrl+Q: Exit",
                id="help",
            )

        yield Footer()

    def on_mount(self) -> None:
        """Display the initial welcome message."""
        conversation = self.query_one("#conversation", RichLog)

        conversation.write("[bold green]Welcome to CODER AI![/bold green]")
        conversation.write("Your local Qwen developer is connected.")
        conversation.write("Describe a programming task to get started.")
        conversation.write("")

        self.query_one("#prompt", Input).focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """Send a submitted prompt to the local AI."""
        prompt = event.value.strip()

        if not prompt:
            return

        conversation = self.query_one("#conversation", RichLog)
        conversation.write("")
        conversation.write("[bold cyan]You:[/bold cyan]")
        conversation.write(Text(prompt))

        self.conversation_history.append(f"You:\n{prompt}")

        event.input.clear()
        event.input.disabled = True

        self.query_one("#status", Static).update(
            "● Qwen is thinking..."
        )

        self.ask_ollama(prompt)

    @work
    async def ask_ollama(self, prompt: str) -> None:
        """Run the Ollama request without blocking the terminal UI."""
        conversation = self.query_one("#conversation", RichLog)

        try:
            response = await asyncio.to_thread(
                self.ollama.chat,
                prompt,
            )

            self.last_answer = response
            self.conversation_history.append(f"Qwen:\n{response}")

            conversation.write("[bold green]Qwen:[/bold green]")
            conversation.write(Text(response))

            self.query_one("#status", Static).update(
                "● Local AI Ready  |  Qwen connected"
            )

        except Exception as error:
            conversation.write("[bold red]Connection Error:[/bold red]")
            conversation.write(Text(str(error)))

            self.query_one("#status", Static).update(
                "● AI Connection Error  |  Check Ollama"
            )

        finally:
            prompt_input = self.query_one("#prompt", Input)
            prompt_input.disabled = False
            prompt_input.focus()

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
                subprocess.run(
                    command,
                    input=content.encode(encoding),
                    check=True,
                    timeout=5,
                )
            self.notify(message)
        except (OSError, subprocess.SubprocessError) as error:
            self.notify(
                f"Clipboard error: {error}",
                severity="error",
            )


if __name__ == "__main__":
    CoderApp().run()
