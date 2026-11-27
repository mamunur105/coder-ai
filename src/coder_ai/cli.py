"""Command-line entry point for the ``coder`` and ``coder-ai`` commands."""

import argparse
import json
import sys
from pathlib import Path
from collections.abc import Sequence

from coder_ai import __version__
from coder_ai.config.settings import ConfigError, load_settings

EXIT_NO_SUITABLE_MODEL = 3


def build_parser() -> argparse.ArgumentParser:
    """Build the argument parser for all CODER AI commands."""
    parser = argparse.ArgumentParser(
        usage="%(prog)s [-h] [--version] [COMMAND]",
        description="CODER AI: a local-first AI coding terminal powered by Ollama.",
        epilog="Run without a command to open the interactive terminal.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    commands = parser.add_subparsers(dest="command", metavar="COMMAND")
    commands.add_parser(
        "setup",
        help="create the config and log directories, then check your environment",
    )
    commands.add_parser(
        "doctor",
        help="check Python, configuration, Ollama connectivity and installed models",
    )
    hardware = commands.add_parser(
        "hardware",
        help="show a read-only profile of this computer's CPU, memory, GPU and storage",
    )
    hardware.add_argument(
        "--json",
        action="store_true",
        help="print the profile as machine-readable JSON",
    )
    models = commands.add_parser(
        "models",
        help="show Ollama's status and the models it has installed (read-only)",
    )
    model_actions = models.add_subparsers(dest="models_action", metavar="ACTION")
    listing = model_actions.add_parser("list", help="list installed models and their metadata")
    listing.add_argument(
        "--json",
        action="store_true",
        help="print the inventory as machine-readable JSON",
    )
    for action, text in (
        ("compatibility", "assess how well each installed model suits this hardware"),
        ("recommend", "show the most suitable installed model for CODER AI"),
    ):
        assessment = model_actions.add_parser(action, help=text)
        assessment.add_argument("--json", action="store_true",
                                help="print the result as machine-readable JSON")
        if action == "recommend":
            assessment.add_argument(
                "--tools", action="store_true",
                help="recommend a model that passed the structured tool-call test")
    tests = model_actions.add_parser(
        "test-tools",
        help="test whether installed models make genuine structured tool calls",
        description="Send harmless test prompts to local models through Ollama and check for "
                    "genuine structured tool calls. Nothing the model returns is executed, and "
                    "nothing is downloaded. Saved results are reused unless --refresh is given.",
    )
    tests.add_argument("model", nargs="?", help="installed model to test (default: the active model)")
    tests.add_argument("--all", action="store_true", help="test every installed, suitable local model")
    tests.add_argument("--refresh", action="store_true", help="test again even if a result is saved")
    tests.add_argument("--json", action="store_true", help="print the results as machine-readable JSON")

    context = commands.add_parser(
        "context",
        help="show or manage the local project context and conversation memory",
        description="Project context is gathered read-only from the current folder and stored in "
                    "the CODER AI data folder, never in your project. Secret-looking files, "
                    "dependencies, binaries and .gitignore'd files are skipped. These commands "
                    "send nothing to Ollama or anywhere else.",
        epilog="In the terminal, each message is sent with the most relevant context that fits "
               "the model's context window. Type /help there for /project, /refresh, /session, "
               "/context, /new and /clear. Optional limits go in the [context] table of "
               "config.toml (max_tokens, response_tokens).",
    )
    context_actions = context.add_subparsers(dest="context_action", metavar="ACTION")
    show = context_actions.add_parser("show", help="show what CODER AI knows about this project")
    refresh = context_actions.add_parser(
        "refresh", help="rescan the project; only new or changed files are re-read")
    refresh.add_argument("--full", action="store_true",
                         help="ignore the saved index and re-read every file")
    session = context_actions.add_parser("session", help="show this project's current conversation")
    find = context_actions.add_parser("find", help="show which files a request would retrieve")
    find.add_argument("query", help="a request or keywords, for example 'where is the config loaded'")
    find.add_argument("--limit", type=int, default=8, help="maximum number of files (default 8)")
    for sub in (show, refresh, session, find):
        sub.add_argument("--json", action="store_true", help="print machine-readable JSON")
    clear = context_actions.add_parser(
        "clear", help="delete this project's saved index (and optionally its conversations)")
    clear.add_argument("--sessions", action="store_true",
                       help="also delete this project's saved conversations")
    clear.add_argument("--all-projects", action="store_true",
                       help="delete saved context and conversations for every project")
    clear.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    return parser


def _context_manager():
    """Return a loaded context manager for the current folder, or an exit code."""
    from coder_ai.config.settings import ConfigError
    from coder_ai.context.limits import read_context_settings
    from coder_ai.context.manager import ContextManager

    try:
        settings = read_context_settings()
    except ConfigError as error:
        print(f"Configuration error: {error}", file=sys.stderr)
        return None, 2
    manager = ContextManager.for_folder(Path.cwd(), settings=settings)
    if not manager.available:
        print(f"Project context is off: {manager.unavailable_reason}")
        return None, 1
    manager.load()
    return manager, 0


def _confirm(question: str) -> bool:
    """Ask a yes/no question on an interactive terminal; anything but yes means no."""
    if not sys.stdin.isatty():
        print("Refusing without confirmation; run again with --yes.", file=sys.stderr)
        return False
    return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")


def run_context(action: str | None, args: argparse.Namespace) -> int:
    """Show or manage project context. Exit codes: 0 done, 1 refused or declined, 2 bad config."""
    from coder_ai.context.report import format_changes, format_matches, format_project, format_session
    from coder_ai.context.store import ContextStore

    action = action or "show"
    if action == "clear" and args.all_projects:
        if not args.yes and not _confirm("Delete saved context and conversations for every project?"):
            return 1
        store = ContextStore()
        print("Deleted all saved project context." if store.clear_all() else "Nothing was saved.")
        return 0

    manager, code = _context_manager()
    if manager is None:
        return code
    as_json = getattr(args, "json", False)
    if action == "clear":
        if args.sessions and not args.yes and not _confirm(
                f"Delete every saved conversation for {manager.workspace.root.name}?"):
            return 1
        removed = manager.store.clear_index(manager.project_id)
        print("Deleted the saved project index." if removed else "No saved index to delete.")
        if args.sessions:
            count = manager.store.clear_sessions(manager.project_id)
            print(f"Deleted {count} saved conversation(s).")
        print("Your project files were not touched.")
        return 0
    if action == "session":
        if as_json:
            print(json.dumps(manager.session_info(), indent=2))
        else:
            print(format_session(manager))
        return 0
    if action == "refresh":
        changes = manager.refresh(full=args.full)
        if as_json:
            print(json.dumps({"changes": changes.to_dict(), **manager.project_info()}, indent=2))
        else:
            print(format_changes(changes))
            print()
            print(format_project(manager))
        return 0
    manager.ensure_fresh()
    if action == "find":
        matches = manager.retriever.rank(args.query, manager.index, manager.session.files,
                                         limit=max(1, args.limit))
        if as_json:
            print(json.dumps([{"path": match.path, "score": match.score, "reasons": list(match.reasons)}
                              for match in matches], indent=2))
        else:
            print(format_matches(matches))
        return 0
    if as_json:
        print(json.dumps(manager.project_info(), indent=2))
    else:
        print(format_project(manager))
    return 0


def _tool_context():
    """Return (inventory, exit code, active model, profile, store) for tool commands."""
    from coder_ai.config.settings import ConfigError, resolve_settings
    from coder_ai.hardware import detect_hardware
    from coder_ai.models.inventory import collect_inventory
    from coder_ai.tools.validation_store import ValidationStore

    inventory, code = collect_inventory()
    try:
        active = resolve_settings()[0].model
    except ConfigError:
        active = ""
    profile = detect_hardware() if code == 0 else None
    return inventory, code, active, profile, ValidationStore()


def show_tool_tests(model: str | None, test_all: bool, refresh: bool, as_json: bool) -> int:
    """Test installed models for structured tool calling; never downloads anything.

    Exit codes: 0 tests completed, 1 Ollama unavailable or model not installed,
    2 invalid configuration.
    """
    from coder_ai.core.ollama_client import OllamaClient
    from coder_ai.models.report import format_inventory
    from coder_ai.tools.readiness import readiness_json, readiness_rows, readiness_table, run_tests

    inventory, code, active, profile, store = _tool_context()
    if code != 0:
        print(format_inventory(inventory, include_status=False))
        return code
    rows = readiness_rows(inventory, profile, store)
    installed = {row.model.name for row in rows}
    if test_all:
        names = sorted(installed)
    else:
        wanted = model or active
        found = inventory.find(wanted) if wanted else None
        if found is None:
            print(f"{wanted or 'No model'} is not installed in Ollama. This command only tests "
                  "installed models; run `coder setup` to download one with your consent.")
            return 1
        names = [found.name]

    def progress(text: str) -> None:
        """Print progress unless JSON output was requested."""
        if not as_json:
            print(text, flush=True)

    host = inventory.status.host or ""
    client = OllamaClient(model=active, base_url=host)
    rows = run_tests(client, rows, names, refresh, store, inventory.status.api_version, active, progress)
    if as_json:
        print(json.dumps(readiness_json(rows, active), indent=2))
    else:
        print()
        print(readiness_table(rows))
        print()
        print("Only 'verified' enables project tools. Saved results are reused until the model "
              "changes; use --refresh to test again.")
    return 0


def show_tools_recommendation(as_json: bool) -> int:
    """Recommend a model for project tools from saved test results.

    Exit codes: 0 a verified suitable model is installed, 1 Ollama unavailable,
    2 invalid config, 3 no installed model has passed the tool-call test.
    """
    from coder_ai.models.report import format_inventory
    from coder_ai.tools.readiness import (
        format_tools_recommendation,
        readiness_json,
        readiness_rows,
        recommend_for_tools,
    )

    inventory, code, active, profile, store = _tool_context()
    if code != 0:
        print(format_inventory(inventory, include_status=False))
        return code
    rows = readiness_rows(inventory, profile, store)
    result = recommend_for_tools(rows, profile)
    if as_json:
        print(json.dumps(readiness_json(rows, active, result), indent=2))
    else:
        print(format_tools_recommendation(result, rows, active))
    return 0 if result.best is not None else EXIT_NO_SUITABLE_MODEL


def show_compatibility(view: str, as_json: bool) -> int:
    """Assess installed models against the hardware; read-only.

    Exit codes: 0 success, 1 Ollama unavailable, 2 invalid config,
    3 (recommend only) no suitable installed model.
    """
    from coder_ai.compatibility import evaluate
    from coder_ai.compatibility.recommend import ollama_summary
    from coder_ai.compatibility.report import format_compatibility, format_recommendation
    from coder_ai.hardware import detect_hardware
    from coder_ai.models.inventory import collect_inventory
    from coder_ai.models.report import format_inventory

    inventory, code = collect_inventory()
    if code != 0:
        if as_json:
            print(json.dumps({"schema_version": 1, "ollama": ollama_summary(inventory),
                              "assessments": [], "recommendation": None}, indent=2))
        else:
            print(format_inventory(inventory, include_status=False))
        return code

    report = evaluate(inventory, detect_hardware())
    if as_json:
        data = report.to_dict()
        if view == "recommend":
            data.pop("assessments")
        print(json.dumps(data, indent=2))
    elif view == "recommend":
        print(format_recommendation(report))
    else:
        print(format_compatibility(report))

    if view == "recommend" and report.recommendation.recommended is None:
        return EXIT_NO_SUITABLE_MODEL
    return 0


def show_models(list_only: bool, as_json: bool) -> int:
    """Print Ollama status and the model inventory; return its exit code."""
    from coder_ai.models.inventory import collect_inventory
    from coder_ai.models.report import format_inventory

    inventory, code = collect_inventory()
    if as_json:
        print(json.dumps(inventory.to_dict(), indent=2))
    else:
        print(format_inventory(inventory, include_status=not list_only))
    return code


def show_hardware(as_json: bool) -> int:
    """Detect hardware and print it as text or JSON."""
    from coder_ai.hardware import detect_hardware
    from coder_ai.hardware.report import format_profile

    profile = detect_hardware()
    if as_json:
        print(json.dumps(profile.to_dict(), indent=2))
    else:
        print(format_profile(profile))
    return 0


def launch_ui() -> int:
    """Load settings and run the Textual terminal application."""
    try:
        settings = load_settings()
    except ConfigError as error:
        print(f"Configuration error: {error}", file=sys.stderr)
        print("Fix the config file or run `coder doctor` for details.", file=sys.stderr)
        return 2

    from coder_ai.context.limits import read_context_settings
    from coder_ai.context.manager import ContextManager
    from coder_ai.tools.runtime import ToolRuntime
    from coder_ai.ui.app import CoderApp

    try:
        context_settings = read_context_settings()
    except ConfigError as error:
        print(f"Configuration error: {error}", file=sys.stderr)
        return 2
    folder = Path.cwd()
    CoderApp(settings, tools=ToolRuntime.for_folder(folder),
             context=ContextManager.for_folder(folder, settings=context_settings)).run()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Parse arguments, run the requested command and return an exit code."""
    args = build_parser().parse_args(argv)

    if args.command == "setup":
        from coder_ai.setup.initial import run_setup

        return run_setup()

    if args.command == "doctor":
        from coder_ai.setup.doctor import run_doctor

        return run_doctor()

    if args.command == "hardware":
        return show_hardware(args.json)

    if args.command == "context":
        return run_context(args.context_action, args)

    if args.command == "models":
        if args.models_action == "test-tools":
            return show_tool_tests(args.model, args.all, args.refresh, args.json)
        if args.models_action == "recommend" and args.tools:
            return show_tools_recommendation(args.json)
        if args.models_action in ("compatibility", "recommend"):
            return show_compatibility(args.models_action, args.json)
        listing = args.models_action == "list"
        return show_models(list_only=listing, as_json=listing and args.json)

    return launch_ui()
