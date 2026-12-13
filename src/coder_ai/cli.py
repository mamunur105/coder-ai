"""Command-line entry point for the ``coder`` and ``coder-ai`` commands."""

import argparse
import json
import os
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
    autonomy = commands.add_parser(
        "autonomy",
        help="show or set task execution autonomy (Phase 9.1)",
        description="Autonomy adjusts who approves protected tools during plan task runs. "
                    "The policy engine is unchanged: destructive and external actions still "
                    "need explicit approval.",
    )
    autonomy_actions = autonomy.add_subparsers(dest="autonomy_action", metavar="ACTION")
    autonomy_actions.add_parser("show", help="show the effective autonomy level")
    autonomy_set = autonomy_actions.add_parser("set", help="save an autonomy level in config.toml")
    autonomy_set.add_argument(
        "level",
        help="suggest_only | approve_each_action | approve_plan | policy_bounded",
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
        help="show and choose models; only `models use` changes anything (the config file)",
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
    model_show = model_actions.add_parser(
        "show", help="show one model's availability, context window and capabilities")
    model_show.add_argument("name", help="a model name from `coder models list`")
    model_show.add_argument("--json", action="store_true",
                            help="print the result as machine-readable JSON")
    model_use = model_actions.add_parser(
        "use", help="make an installed local model the active one (saved in the config file)")
    model_use.add_argument("name", help="a model name from `coder models list`")
    model_use.add_argument("--yes", action="store_true", help="do not ask for confirmation")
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

    plan = commands.add_parser(
        "plan",
        help="plan a development request as reviewable tasks and track their progress",
        description="Plans are written by your local Ollama model from the project context and "
                    "checked by CODER AI. Planning never edits files, runs commands or tests, or "
                    "contacts anything but Ollama. A plan stays a draft until you approve it, and "
                    "only you change task states.",
        epilog="Without an action, shows the active plan's status. In the terminal, type "
               "/plan help for the same actions.",
    )
    plan_actions = plan.add_subparsers(dest="plan_action", metavar="ACTION")
    create = plan_actions.add_parser("create", help="plan a request with the local model (a draft)")
    create.add_argument("request", help="what you want to build or change")
    plan_show = plan_actions.add_parser("show", help="show the active plan, or a saved one, in full")
    plan_show.add_argument("plan_id", nargs="?", help="a saved plan ID from `coder plan list`")
    plan_list = plan_actions.add_parser("list", help="list this project's saved plans")
    plan_validate = plan_actions.add_parser("validate", help="check the active plan (exit 1 if invalid)")
    approve = plan_actions.add_parser("approve", help="approve the active draft after reviewing it")
    approve.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    reject = plan_actions.add_parser("reject", help="reject the draft, or cancel an approved plan")
    reject.add_argument("--reason", default="", help="why, kept in the plan's history")
    plan_status = plan_actions.add_parser("status", help="show progress and the next task")
    plan_next = plan_actions.add_parser("next", help="show the next recommended task")
    replan = plan_actions.add_parser("replan", help="revise the plan for a change (finished work is kept)")
    replan.add_argument("change", help="what should change, for example 'also export to JSON'")
    answer = plan_actions.add_parser("answer", help="answer one of the plan's questions")
    answer.add_argument("number", type=int, help="the question number")
    answer.add_argument("text", help="your answer")
    plan_actions.add_parser("retry", help="plan the active draft's request again")
    run = plan_actions.add_parser("run", help="run one approved task with tools (needs a tool-capable model)")
    run.add_argument("task_id", help="task id, for example T1")
    run.add_argument("--recover", action="store_true",
                     help="clear an interrupted run record before starting again")
    run.add_argument("--no-verify", action="store_true",
                     help="do not run deterministic verification after a successful run")
    run.add_argument("--no-retry", action="store_true",
                     help="do not automatically retry safe local execution failures")
    run.add_argument("--review", action="store_true",
                     help="run configured AI review after verification passes")
    run.add_argument(
        "--review-provider",
        metavar="PROVIDER",
        help="review provider for --review (default: config or auto routing)",
    )
    plan_review = plan_actions.add_parser(
        "review",
        help="run AI review for a task after deterministic verification passed",
    )
    plan_review.add_argument("task_id", help="task id, for example T1")
    plan_review.add_argument(
        "--provider",
        dest="review_provider",
        metavar="PROVIDER",
        help="claude-code, openai-codex, or gemini-cli (explicit)",
    )
    plan_review.add_argument("--yes", action="store_true", help="approve egress without prompting")
    plan_review.add_argument("--json", action="store_true", help="print machine-readable JSON")
    coordinate = plan_actions.add_parser(
        "coordinate",
        help="run ready tasks sequentially in dependency order (Phase 8.3)",
    )
    coordinate.add_argument("--recover", action="store_true",
                            help="clear interrupted run records before starting")
    coordinate.add_argument("--no-verify", action="store_true",
                            help="skip deterministic verification after each task")
    coordinate.add_argument("--no-retry", action="store_true",
                            help="disable automatic safe execution retries")
    coordinate.add_argument("--review", action="store_true",
                            help="run AI review after each task passes verification")
    coordinate.add_argument("--review-provider", metavar="PROVIDER",
                            help="review provider for --review")
    coordinate.add_argument("--yes", action="store_true",
                            help="approve egress transfers without prompting")
    coordinate.add_argument("--json", action="store_true", help="print machine-readable JSON")
    verify = plan_actions.add_parser("verify", help="re-run deterministic verification for a task")
    route = plan_actions.add_parser(
        "route",
        help="analyze routing for a task (execution and review suggestions)",
    )
    route.add_argument("task_id", metavar="TASK_ID", help="task id, e.g. T1")
    route.add_argument("--json", action="store_true", help="print machine-readable JSON")
    verify.add_argument("task_id", help="task id, for example T1")
    plan_report = plan_actions.add_parser(
        "report",
        help="structured execution report for one task or the whole plan (Phase 9.1)",
    )
    plan_report.add_argument("task_id", nargs="?", help="task id (default: every task)")
    plan_report.add_argument("--json", action="store_true", help="print machine-readable JSON")
    task = plan_actions.add_parser("task", help="change a task's status yourself")
    task.add_argument("action", choices=("start", "done", "fail", "block", "unblock", "pause",
                                         "reopen", "cancel"))
    task.add_argument("task_id", help="a task ID such as T2")
    task.add_argument("note", nargs="?", default="", help="a note (required for fail and block)")
    task.add_argument("--override-verification", action="store_true",
                      help="mark done without passed verification (asks for confirmation)")
    priority = plan_actions.add_parser("priority", help="change a task's priority")
    priority.add_argument("task_id")
    priority.add_argument("level", choices=("high", "medium", "low"))
    remove = plan_actions.add_parser("remove", help="remove a task from a draft")
    remove.add_argument("task_id")
    require = plan_actions.add_parser("require", help="add a requirement (then replan)")
    require.add_argument("text")
    use = plan_actions.add_parser("use", help="make a saved plan the active one")
    use.add_argument("plan_id")
    plan_actions.add_parser("export", help="print the active plan as JSON")
    plan_clear = plan_actions.add_parser("clear", help="delete this project's saved plans")
    plan_clear.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    for sub in (create, plan_show, plan_list, plan_validate, plan_status, plan_next, replan, answer):
        sub.add_argument("--json", action="store_true", help="print machine-readable JSON")

    review_cmd = commands.add_parser(
        "review",
        help="run an external read-only reviewer (Claude Code, Codex, or Gemini CLI)",
        description="Send a CODER AI-built review packet to an official CLI in prompt-only mode. "
                    "Nothing runs until you approve the egress transfer. This is not a chat "
                    "provider and does not modify your project.",
    )
    review_actions = review_cmd.add_subparsers(dest="review_action", metavar="ACTION")
    review_actions.add_parser(
        "status",
        help="show whether external CLI reviewers are available on this machine",
    )
    review_run = review_actions.add_parser(
        "run",
        help="run one review (requires egress consent)",
    )
    review_run.add_argument("--task", metavar="TASK_ID",
                          help="build the packet from a task on the active plan")
    review_run.add_argument("--packet-file", type=Path, metavar="PATH",
                            help="read the packet body from a text file instead of a task")
    review_run.add_argument(
        "--provider",
        default="claude-code",
        choices=("claude-code", "openai-codex", "gemini-cli"),
        help="review provider (default: claude-code)",
    )
    review_run.add_argument("--yes", action="store_true",
                            help="approve the egress transfer without prompting")
    review_run.add_argument("--json", action="store_true",
                            help="print findings as JSON")

    provider = commands.add_parser(
        "provider",
        help="show or choose the AI provider and manage provider API keys",
        description="Ollama (local) is the default provider and needs no API key. API keys are "
                    "kept only in the system credential store, never in the config file, and are "
                    "never shown.",
        epilog="Without an action, lists the providers.",
    )
    provider_actions = provider.add_subparsers(dest="provider_action", metavar="ACTION")
    provider_actions.add_parser("list", help="list the available providers and the active one")
    provider_use = provider_actions.add_parser("use", help="make a provider the active one")
    provider_use.add_argument("name", help="a provider name from `coder provider list`")
    key = provider_actions.add_parser("key", help="manage a provider's API key in the system "
                                                  "credential store")
    key_actions = key.add_subparsers(dest="key_action", metavar="ACTION", required=True)
    key_set = key_actions.add_parser("set", help="save or replace a provider's API key "
                                                 "(hidden input)")
    key_set.add_argument("name", help="the provider")
    key_set.add_argument("--stdin", action="store_true",
                         help="read the key from standard input instead of a hidden prompt")
    key_remove = key_actions.add_parser("remove", help="delete a provider's stored API key")
    key_remove.add_argument("name", help="the provider")
    key_remove.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    key_actions.add_parser("status", help="check whether secure credential storage is available")

    audit_group = commands.add_parser(
        "audit",
        help="check, list, export or archive the local audit journal",
        description="CODER AI records what it does and what you decide (model and tool calls, "
                    "approvals, configuration, credential and deletion events) in a local, "
                    "append-only journal. It never records prompts, answers, file contents, "
                    "tool input or output, command arguments, credentials or absolute paths, and "
                    "it never leaves this computer. The journal is tamper-evident, not "
                    "tamper-proof: verification finds edited, missing, reordered or duplicated "
                    "events, but not the removal of the newest events or a complete rewrite.",
        epilog="Without an action, shows the status. There is no way to switch auditing off.",
    )
    audit_actions = audit_group.add_subparsers(dest="audit_action", metavar="ACTION")
    audit_actions.add_parser("status", help="show the journal's location, size, head and health")
    audit_verify = audit_actions.add_parser(
        "verify", help="check the journal's integrity and hash chain (exit 1 if a problem is found, "
                       "2 if it cannot be read)")
    audit_verify.add_argument("--export", metavar="FILE", dest="export_file",
                              help="verify an exported file instead of the journal")
    audit_list = audit_actions.add_parser("list", help="show recent events, newest first")
    audit_list.add_argument("--limit", type=int, default=20,
                            help="maximum number of events (default 20, at most 1000)")
    audit_list.add_argument("--type", dest="event_type", help="only this event type, e.g. "
                                                              "config.changed")
    audit_list.add_argument("--category", help="only this category, e.g. security")
    audit_list.add_argument("--outcome", help="only this outcome, e.g. refused")
    audit_list.add_argument("--project", help="only this project ID (see `coder context show`)")
    audit_list.add_argument("--json", action="store_true", help="print machine-readable JSON")
    audit_export = audit_actions.add_parser(
        "export", help="write a verifiable JSON Lines copy to a new file (never overwrites)")
    audit_export.add_argument("path", help="the new file to create")
    audit_archive = audit_actions.add_parser(
        "archive", help="verify, keep the journal in the archive folder and start a linked new one")
    audit_archive.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    audit_resolve = audit_actions.add_parser(
        "resolve", help="record that protected actions left without an outcome have an unknown "
                        "outcome, which lifts the block on protected actions")
    audit_resolve.add_argument("--yes", action="store_true", help="do not ask for confirmation")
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
        _print_report(f"Project context is off: {manager.unavailable_reason}")
        return None, 1
    manager.load()
    from coder_ai import audit

    audit.get_journal().project_id = audit.project_ref(manager.project_id)
    return manager, 0


def _confirm(question: str) -> bool:
    """Ask a yes/no question on an interactive terminal; anything but yes means no."""
    from coder_ai.models.report import clean

    if not sys.stdin.isatty():
        print("Refusing without confirmation; run again with --yes.", file=sys.stderr)
        return False
    return input(f"{clean(question)} [y/N] ").strip().lower() in ("y", "yes")


def _print_report(text: str, file=None) -> None:
    """Print text that may hold untrusted content, without terminal control characters."""
    from coder_ai.models.report import clean_lines

    print(clean_lines(text), file=file)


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
            _print_report(format_session(manager))
        return 0
    if action == "refresh":
        changes = manager.refresh(full=args.full)
        if as_json:
            print(json.dumps({"changes": changes.to_dict(), **manager.project_info()}, indent=2))
        else:
            _print_report(format_changes(changes))
            print()
            _print_report(format_project(manager))
        return 0
    manager.ensure_fresh()
    if action == "find":
        matches = manager.retriever.rank(args.query, manager.index, manager.session.files,
                                         limit=max(1, args.limit))
        if as_json:
            print(json.dumps([{"path": match.path, "score": match.score, "reasons": list(match.reasons)}
                              for match in matches], indent=2))
        else:
            _print_report(format_matches(matches))
        return 0
    if as_json:
        print(json.dumps(manager.project_info(), indent=2))
    else:
        _print_report(format_project(manager))
    return 0


def _read_api_key(name: str, from_stdin: bool) -> str | None:
    """Read an API key without echoing it; None if no safe input is available."""
    if from_stdin:
        from coder_ai.providers.credentials import MAX_SECRET_LENGTH

        return sys.stdin.readline(MAX_SECRET_LENGTH + 2)  # parse_secret rejects longer keys
    if not sys.stdin.isatty():
        print("No terminal for hidden input. Pipe the key with --stdin instead.", file=sys.stderr)
        return None
    import getpass

    return getpass.getpass(f"API key for {name} (input is hidden): ")


def run_provider(action: str | None, args: argparse.Namespace) -> int:
    """Show or choose the provider and manage API keys.

    Exit codes: 0 done, 1 refused or storage failed, 2 bad config or invalid request.
    Key values are never printed.
    """
    from coder_ai.config.editor import set_configured_provider
    from coder_ai.config.settings import config_path, resolve_settings
    from coder_ai.models.report import clean
    from coder_ai.providers.base import ProviderConfigurationError
    from coder_ai.providers.credentials import (
        SOURCE_STORE,
        CredentialStore,
        CredentialStoreError,
        env_var_name,
        parse_secret,
    )
    from coder_ai.providers.registry import UnknownProviderError, provider_spec, provider_specs

    store = CredentialStore()

    def key_state(spec) -> str:
        """Describe where the provider's key comes from, without showing it."""
        if not spec.requires_api_key:
            return "no API key needed"
        try:
            resolved = store.resolve(spec.id)
        except CredentialStoreError as error:
            return f"API key unknown ({error})"
        except ProviderConfigurationError as error:
            return f"API key invalid ({error})"
        if resolved is None:
            return f"no API key stored (save one, or set {env_var_name(spec.id)})"
        if resolved.source == SOURCE_STORE:
            return "API key stored"
        return f"API key from {resolved.variable}"

    try:
        if action in (None, "list"):
            settings, sources = resolve_settings()
            print(f"Active provider: {settings.provider} (from {sources['provider']})")
            print("Available providers:")
            for spec in provider_specs():
                marker = "*" if spec.id == settings.provider else " "
                where = "local" if spec.local else "cloud"
                print(f"  {marker} {spec.id:<10} {spec.name}, {where}, {spec.description}; "
                      f"{key_state(spec)}")
            return 0

        if action == "use":
            spec = provider_spec(args.name)
            path = config_path()
            set_configured_provider(path, spec.id)
            print(f"Active provider set to {spec.id} in {path}.")
            if spec.requires_api_key and key_state(spec).startswith(("no API key", "API key invalid")):
                print(f"Note: {spec.name} needs an API key. Save one with "
                      f"`coder provider key set {spec.id}`.")
            try:
                settings, sources = resolve_settings()
            except ConfigError as error:
                print(f"Configuration error: {error}", file=sys.stderr)
                return 2
            if settings.provider != spec.id:
                print(f"Note: {sources['provider']} overrides the config file; the active provider "
                      f"is still {settings.provider}.")
            return 0

        if args.key_action == "status":
            status = store.status()
            if not status.available:
                print(f"Secure credential storage: unavailable. {status.problem}")
                return 1
            print(f"Secure credential storage: available ({status.backend}).")
            for spec in provider_specs():
                if spec.requires_api_key:
                    print(f"  {spec.id}: {key_state(spec)}")
            if not any(spec.requires_api_key for spec in provider_specs()):
                print("No available provider uses an API key.")
            return 0

        spec = provider_spec(args.name)
        if not spec.requires_api_key:
            print(f"{spec.name} does not use an API key; nothing was changed.", file=sys.stderr)
            return 2

        if args.key_action == "set":
            text = _read_api_key(spec.name, args.stdin)
            if text is None:
                return 2
            try:
                secret = parse_secret(text)
            except ValueError as error:
                print(f"Not saved: {error}", file=sys.stderr)
                return 2
            replaced = store.save(spec.id, secret)
            print(f"{'Replaced' if replaced else 'Saved'} the API key for {spec.name} in "
                  f"{store.status().backend}.")
            return 0

        if args.key_action == "remove":
            if not store.has(spec.id):
                print(f"No API key is stored for {spec.name}.")
                return 0
            if not args.yes and not _confirm(f"Delete the stored API key for {spec.name}?"):
                return 1
            if store.delete(spec.id):
                print(f"Deleted the API key for {spec.name}.")
            else:
                print(f"No API key is stored for {spec.name}.")
            return 0
    except (ConfigError, UnknownProviderError) as error:
        print(f"Configuration error: {clean(str(error))}", file=sys.stderr)
        return 2
    except CredentialStoreError as error:
        print(f"Secure credential storage error: {error}", file=sys.stderr)
        return 1
    except ProviderConfigurationError as error:
        print(f"Provider configuration error: {error}", file=sys.stderr)
        return 2
    except OSError as error:
        print(f"Could not update the configuration: {error}", file=sys.stderr)
        return 1
    return 2  # pragma: no cover - argparse rejects unknown actions


def _home_relative(path: Path) -> str:
    """Return path with the home folder shown as ~, for display only."""
    try:
        return str(Path("~") / path.relative_to(Path.home()))
    except ValueError:
        return str(path)


def _report_problems(report, limit: int = 10) -> None:
    """Print a verification report's problems and warnings."""
    for problem in report.problems[:limit]:
        where = f"event {problem.seq}: " if problem.seq is not None else ""
        _print_report(f"  - {where}{problem.kind}: {problem.detail}")
    if report.problem_count > limit:
        _print_report(f"  ... and {report.problem_count - limit} more.")
    for warning in report.warnings[:limit]:
        _print_report(f"  Warning: {warning}")


LIMITS_NOTE = ("The hash chain finds edited, missing (in the middle), reordered or duplicated "
               "events. It cannot find the removal of the newest events or a complete rewrite of "
               "the file: compare the head with one you noted or exported earlier.")


def run_audit(action: str | None, args: argparse.Namespace) -> int:
    """Show, verify, list, export, archive or resolve the audit journal.

    Exit codes: 0 done (or verified), 1 an integrity problem was found or the action was
    refused or declined, 2 the journal (or export) is unavailable or unreadable, or a filter
    is invalid. Nothing is ever deleted.
    """
    from coder_ai import audit
    from coder_ai.audit import JournalBlocked, JournalError, JournalUnavailable, verify_export
    from coder_ai.audit.events import CATALOGUE, Category, Outcome
    from coder_ai.audit.sqlite_store import ExportError

    journal = audit.get_journal()
    store = journal.store
    action = action or "status"
    try:
        if action == "status":
            return _audit_status(journal)
        if action == "verify":
            if args.export_file:
                report = verify_export(Path(args.export_file))
                subject = "Export"
            else:
                report = journal.verify()
                subject = "Audit journal"
            if report.state == "unreadable":
                _print_report(f"{subject} could not be read: {report.reason}", file=sys.stderr)
                return 2
            if report.ok:
                _print_report(f"{subject} verified: {report.events} event(s), head {report.head_seq}"
                              f" {report.head_hash or '-'} (journal {report.journal_id}).")
                _report_problems(report)
                _print_report(LIMITS_NOTE)
                return 0
            _print_report(f"{subject} FAILED verification: {report.problem_count} problem(s) in "
                          f"{report.events} event(s).", file=sys.stderr)
            _report_problems(report)
            _print_report("Nothing was changed. `coder audit archive` keeps this journal as it is "
                          "and starts a new one.")
            return 1
        if action == "list":
            filters = {"type_": args.event_type, "category": args.category,
                       "outcome": args.outcome, "project_id": args.project}
            checks = (("type", args.event_type, set(CATALOGUE)),
                      ("category", args.category, {item.value for item in Category}),
                      ("outcome", args.outcome, {item.value for item in Outcome}))
            for name, value, allowed in checks:
                if value is not None and value not in allowed:
                    _print_report(f"Unknown {name} {value!r}. Choose one of: "
                                  f"{', '.join(sorted(allowed))}.", file=sys.stderr)
                    return 2
            if args.project is not None and audit.project_ref(args.project) is None:
                _print_report("A project ID is 16 lower-case hex characters.", file=sys.stderr)
                return 2
            try:
                items = store.events(limit=max(1, min(args.limit, 1000)), **filters)
            except JournalUnavailable as error:
                if error.kind != "missing":
                    raise
                items = []
            if args.json:
                from coder_ai.models.report import json_text

                print(json_text([{"seq": item.seq, "hash": item.hash, "event": item.record}
                                 for item in items]))
                return 0
            if not items:
                print("No matching audit events.")
                return 0
            for item in items:
                _print_report(_event_line(item))
            return 0
        if action == "export":
            target = Path(args.path).expanduser()
            result = journal.export(target)
            state = "verified" if result.report.ok else (
                f"NOT verified ({result.report.problem_count} problem(s))")
            _print_report(f"Exported {result.events} event(s) to {target} (head {result.head_seq} "
                          f"{result.head_hash or '-'}; journal {state}). Check it with "
                          f"`coder audit verify --export {target}`.")
            return 0
        if action == "archive":
            return _audit_archive(journal, args.yes)
        if action == "resolve":
            return _audit_resolve(journal, args.yes)
    except ExportError as error:
        _print_report(f"Not exported: {error}", file=sys.stderr)
        return 1
    except JournalBlocked as error:
        _print_report(f"Not done: {error}", file=sys.stderr)
        return 1
    except JournalError as error:
        _print_report(f"The audit journal is unavailable: {error}", file=sys.stderr)
        return 2
    return 2  # pragma: no cover - argparse rejects unknown actions


def _event_line(item) -> str:
    """Format one stored event as a single line of safe text."""
    record = item.record
    if record is None:
        return f"{item.seq:>6}  (unreadable event; run `coder audit verify`)"
    parts = [f"{item.seq:>6}", str(record.get("recorded_at", "?")), str(record.get("type")),
             str(record.get("outcome"))]
    actor = record.get("actor") or {}
    parts.append(f"{actor.get('kind')}:{actor.get('id')}")
    resource = record.get("resource")
    if resource:
        parts.append(f"{resource.get('kind')}:{resource.get('ref')}")
    provider = record.get("provider")
    if provider and provider.get("model"):
        parts.append(f"model={provider.get('id')}/{provider.get('model')}")
    for key, value in sorted((record.get("metadata") or {}).items()):
        parts.append(f"{key}={value}")
    error = record.get("error")
    if error:
        parts.append(f"error={error.get('kind')}" + (f" ({error['message']})"
                                                       if error.get("message") else ""))
    from coder_ai.models.report import clean

    return clean("  ".join(parts))


def _audit_status(journal) -> int:
    """Print the journal's location, identity, head, health and archive link."""
    from coder_ai.audit import JournalUnavailable

    store = journal.store
    _print_report(f"Audit journal: {_home_relative(store.path)}")
    try:
        info = store.info()
    except JournalUnavailable as error:
        if error.kind == "missing":
            print("No events recorded yet; the journal is created with the first event.")
            return 0
        raise
    failures = sum(int((item.record or {}).get("metadata", {}).get("failed_events", 0))
                   for item in store.events(limit=100000, type_="journal.recording_failed"))
    verified = store.events(limit=1, type_="journal.verified")
    try:
        store.probe()
        writable = "yes"
    except JournalUnavailable as error:
        writable = f"no ({error})"
    lines = [f"Journal ID:    {info.journal_id}",
             f"Created:       {info.created_at or 'unknown'}",
             f"Events:        {info.events}",
             f"Head:          {info.head_seq or '-'} {info.head_hash or ''}".rstrip(),
             f"Writable:      {writable}"]
    if verified and verified[0].record:
        record = verified[0].record
        state = "verified" if record.get("outcome") == "succeeded" else "FAILED"
        lines.append(f"Last verified: {state} at {record.get('recorded_at')} "
                     f"({record.get('metadata', {}).get('events', '?')} events)")
    else:
        lines.append("Last verified: never (run `coder audit verify`)")
    lines.append(f"Missed events: {failures} recorded as missed by earlier runs")
    lines += _protected_lines(journal)
    current = journal.status()
    if current.failures:
        lines.append(f"This run:      {current.failures} event(s) could not be recorded "
                     f"({current.last_problem})")
    if info.previous:
        previous = info.previous
        lines.append(f"Previous:      journal {previous.get('journal_id')} "
                     f"(head {previous.get('head_seq')} {previous.get('head_hash') or '-'}; "
                     f"{previous.get('verified')} when archived as {previous.get('archive')})")
    if info.archive_pending:
        lines.append("Archive:       an archive was interrupted; it is finished by the next "
                     "recorded event.")
    lines.append("Integrity:     tamper-evident, not tamper-proof. Write down the head (or "
                 "export) to detect later removal of the newest events.")
    _print_report("\n".join(lines))
    return 0


def _pending_line(item) -> str:
    """Format one unresolved protected action (identifiers only) as safe text."""
    from coder_ai.models.report import clean

    run = (item.run_id or "unknown")[:8]
    return clean(f"  - event {item.seq}: {item.type} requested at {item.recorded_at or '?'} "
                 f"(run {run})")


def _protected_lines(journal) -> list[str]:
    """Return status lines saying whether protected actions are allowed, for every process."""
    from coder_ai.audit import JournalError

    try:
        pending = journal.unresolved()
    except JournalError as error:
        return [f"Protected:     refused (the block state cannot be read: {error})"]
    if not pending:
        return ["Protected:     allowed (no protected action is left without an outcome)"]
    lines = [f"Protected:     BLOCKED in every CODER AI process: {len(pending)} action(s) "
             "have no recorded outcome. Check them, then run `coder audit resolve`."]
    lines += [_pending_line(item) for item in pending[:20]]
    if len(pending) > 20:
        lines.append(f"  ... and {len(pending) - 20} more.")
    return lines


def _audit_resolve(journal, yes: bool) -> int:
    """List protected actions without an outcome and, once confirmed, record them as unknown.

    Nothing is removed: each gets a journal.reconciled event saying its outcome is unknown.
    """
    pending = journal.unresolved()
    if not pending:
        print("No protected action is left without an outcome; nothing to resolve.")
        return 0
    _print_report(f"{len(pending)} protected action(s) have no recorded outcome:")
    for item in pending:
        _print_report(_pending_line(item))
    _print_report("CODER AI cannot tell whether these happened. Check each one yourself (for "
                  "example the setting, the stored key, the deleted data or the model). If "
                  "another CODER AI window may still be running one, let it finish first.\n"
                  "Resolving records in the journal that each outcome is unknown; nothing is "
                  "removed or changed, and protected actions are allowed again.")
    if not yes and not _confirm("Record these outcomes as unknown?"):
        print("Not resolved; protected actions stay blocked.")
        return 1
    count = journal.reconcile({item.event_id for item in pending})
    remaining = journal.unresolved()
    _print_report(f"Recorded {count} unknown outcome(s)." + (
        f" {len(remaining)} new unresolved action(s) appeared meanwhile; run this again."
        if remaining else " Protected actions are allowed again."))
    return 0 if not remaining else 1


def _audit_archive(journal, yes: bool) -> int:
    """Verify, confirm, archive the journal and report where it was kept.

    Refused (exit 1) before asking anything while protected actions are unresolved.
    """
    from coder_ai.audit import JournalError
    from coder_ai.audit.sqlite_store import JournalBlocked

    store = journal.store
    report = store.verify()
    if report.state == "unreadable" and report.reason and "No audit journal" in report.reason:
        print("No audit journal exists yet; there is nothing to archive.")
        return 1
    try:
        pending = journal.unresolved()
    except JournalError:  # A damaged journal can still be archived (as failed).
        pending = ()
    if pending:
        raise JournalBlocked(f"{len(pending)} protected action(s) have no recorded outcome. "
                             "Archiving now would hide them, so nothing was archived; run "
                             "`coder audit resolve` first.", pending)
    if report.ok:
        _print_report(f"The journal verifies: {report.events} event(s), head {report.head_seq}.")
    else:
        _print_report(f"The journal does NOT verify ({report.state}): it will be archived as "
                      "failed, never as verified.")
        _report_problems(report, limit=5)
    _print_report("Archiving moves the journal into the archive folder unchanged and starts a "
                  "new journal linked to its identity and head. Nothing is deleted. Other "
                  "CODER AI windows wait for it, then use the new journal.")
    if not yes and not _confirm("Archive the audit journal and start a new one?"):
        print("Not archived.")
        return 1
    report, result = journal.archive()
    _print_report(f"Archived journal {result.previous_journal_id} (head {result.previous_head_seq}, "
                  f"{result.previous_verified}) as {_home_relative(store.archive_directory / result.archive_name)}.\n"
                  f"New journal: {result.new_journal_id}.")
    return 0


def run_review(action: str | None, args: argparse.Namespace) -> int:
    """External read-only review (Phase 6.1+). Exit codes: 0 ok, 1 failed/refused, 2 config."""
    from coder_ai.agent import PlanOrchestrator, PlanError
    from coder_ai.models.report import json_text
    from coder_ai.providers import egress_gate
    from coder_ai.providers.claude_code.probe import probe_claude_cli
    from coder_ai.providers.codex_cli.probe import probe_codex_cli
    from coder_ai.providers.gemini_cli.probe import probe_gemini_cli
    from coder_ai.review.base import ReviewerError
    from coder_ai.review.packet import ReviewPacket
    from coder_ai.review.registry import create_reviewer
    from coder_ai.review.service import run_review as run_reviewer, run_review_for_task

    action = action or "status"
    if action == "status":
        claude = probe_claude_cli()
        codex = probe_codex_cli()
        gemini = probe_gemini_cli()
        lines = [
            f"Claude Code reviewer (claude-code): "
            f"{'available' if claude.enabled else 'disabled'}",
        ]
        if claude.version:
            lines.append(f"  CLI version: {claude.version}")
        if claude.executable:
            lines.append(f"  Executable: {claude.executable}")
        if claude.reason:
            lines.append(f"  Note: {claude.reason}")
        lines.append(
            f"OpenAI Codex reviewer (openai-codex): "
            f"{'available' if codex.enabled else 'disabled'}",
        )
        if codex.version:
            lines.append(f"  CLI version: {codex.version}")
        if codex.executable:
            lines.append(f"  Executable: {codex.executable}")
        if codex.reason:
            lines.append(f"  Note: {codex.reason}")
        lines.append(
            f"Google Gemini reviewer (gemini-cli): "
            f"{'available' if gemini.enabled else 'disabled'}",
        )
        if gemini.version:
            lines.append(f"  CLI version: {gemini.version}")
        if gemini.executable:
            lines.append(f"  Executable: {gemini.executable}")
        if gemini.reason:
            lines.append(f"  Note: {gemini.reason}")
        lines.append(
            "Usage limits and terms are governed by each vendor's current plan; CODER AI does "
            "not promise unlimited CLI use.")
        _print_report("\n".join(lines))
        return 0 if (claude.enabled or codex.enabled or gemini.enabled) else 1

    if action != "run":
        _print_report("Unknown review action. Try: coder review status | coder review run",
                      file=sys.stderr)
        return 1

    previous = egress_gate.egress_approver()

    def approver(view: egress_gate.EgressConsentView) -> bool:
        if args.yes:
            return True
        _print_report(view.preview)
        labels = {
            "claude-code": "Claude Code",
            "openai-codex": "OpenAI Codex",
            "gemini-cli": "Google Gemini",
        }
        label = labels.get(args.provider, args.provider)
        return _confirm(f"Send this review packet to {label}?")

    egress_gate.set_egress_approver(approver)
    try:
        reviewer = create_reviewer(args.provider)
        available = reviewer.availability()
        if not available.available:
            _print_report(available.reason or "The selected reviewer is not available.",
                          file=sys.stderr)
            return 1
        if args.packet_file and args.task:
            _print_report("Use either --task or --packet-file, not both.", file=sys.stderr)
            return 1
        if args.packet_file:
            text = args.packet_file.read_text(encoding="utf-8")
            packet = ReviewPacket(title=args.packet_file.name, body=text)
            result = run_reviewer(reviewer, packet)
        elif args.task:
            manager, code = _context_manager()
            if manager is None:
                return code
            plans = PlanOrchestrator(manager)
            plans.load()
            if plans.plan is None:
                raise PlanError("There is no active plan.")
            result = run_review_for_task(
                reviewer, plans.plan, args.task, manager.workspace.root,
                require_verification_passed=True)
        else:
            _print_report("coder review run needs --task TASK_ID or --packet-file PATH.",
                          file=sys.stderr)
            return 1
    except (PlanError, ReviewerError, OSError) as error:
        _print_report(f"Review failed: {error}", file=sys.stderr)
        return 1
    finally:
        egress_gate.set_egress_approver(previous)

    if args.json:
        payload = {
            "findings": [
                {
                    "severity": item.severity,
                    "claim": item.claim,
                    "file": item.file,
                    "line": item.line,
                    "evidence": item.evidence,
                }
                for item in result.findings.findings
            ],
            "duration_seconds": result.duration_seconds,
            "cli_version": result.cli_version,
        }
        print(json_text(payload))
    else:
        _print_report(f"Review completed in {result.duration_seconds:.1f}s "
                      f"({len(result.findings.findings)} finding(s)).")
        for index, item in enumerate(result.findings.findings, start=1):
            location = ""
            if item.file:
                location = f" ({item.file}"
                if item.line is not None:
                    location += f":{item.line}"
                location += ")"
            _print_report(f"{index}. [{item.severity}]{location} {item.claim}")
    return 0


def run_autonomy(action: str | None, args: argparse.Namespace) -> int:
    """Show or set autonomy level."""
    from coder_ai.autonomy.config import load_autonomy_settings, save_autonomy_level, supported_levels_text
    from coder_ai.autonomy.levels import describe_level
    from coder_ai.config.settings import ConfigError

    action = action or "show"
    try:
        if action == "show":
            settings = load_autonomy_settings()
            print(f"Autonomy: {settings.level}")
            print(describe_level(settings.level))
            print(f"Supported levels: {supported_levels_text()}")
            return 0
        if action == "set":
            saved = save_autonomy_level(args.level)
            print(f"Autonomy level saved: {saved.level} ({describe_level(saved.level)})")
            return 0
    except (ConfigError, ValueError) as error:
        _print_report(str(error), file=sys.stderr)
        return 1
    _print_report(f"Unknown autonomy action {action!r}", file=sys.stderr)
    return 1


def run_plan(action: str | None, args: argparse.Namespace) -> int:
    """Plan and track work. Exit codes: 0 done, 1 refused, invalid or failed, 2 bad config."""
    from coder_ai.agent import PlanError, PlanOrchestrator
    from coder_ai.agent.report import (
        format_list,
        format_next,
        format_plan,
        format_plan_changes,
        format_status,
        format_task,
        plan_json,
    )
    from coder_ai.agent.validator import validate_plan
    from coder_ai.models.report import json_text
    from coder_ai.providers import ChatProvider, create_provider
    from coder_ai.providers.base import ProviderConfigurationError, ProviderError

    action = action or "status"
    manager, code = _context_manager()
    if manager is None:
        return code
    plans = PlanOrchestrator(manager)
    plans.load()
    as_json = getattr(args, "json", False)

    def client() -> ChatProvider:
        """Return the configured provider (Ollama by default) after the remote-model check.

        Only the model list is read; a remote model is refused before anything is sent.
        """
        from coder_ai.model_registry import ModelRegistry

        settings = load_settings()
        provider = create_provider(settings)
        ModelRegistry(provider).check_local(settings.model)
        if not as_json:
            print(f"Planning with {settings.model} (local, nothing is executed)...", flush=True)
        return provider

    def show(plan, extra: str = "") -> None:
        """Print a plan as JSON or text."""
        if as_json:
            print(json_text(plan_json(plan)))
        else:
            _print_report(format_plan(plan))
            if extra:
                _print_report(extra)

    try:
        if action == "clear":
            if not args.yes and not _confirm(f"Delete every saved plan for {manager.workspace.root.name}?"):
                return 1
            print(f"Deleted {plans.store.clear(plans.project_id)} saved plan(s). Your project files "
                  "were not touched.")
            return 0
        if action == "list":
            items = plans.plans()
            active = plans.plan.id if plans.plan else None
            if as_json:
                print(json.dumps([{"id": plan.id, "status": plan.status, "summary": plan.summary,
                                   "active": plan.id == active} for plan in items], indent=2))
            else:
                _print_report(format_list(items, active))
            return 0
        if action == "create":
            provider = client()
            plan = plans.create(args.request, provider, provider.model)
            show(plan, format_plan_changes(None, plans.notes))
            return 1 if plan.planning_error else 0
        if action == "use":
            _print_report(format_plan(plans.use(args.plan_id)))
            return 0
        if action == "show" and args.plan_id:
            plan = plans.store.load(plans.project_id, args.plan_id)
            if plan is None:
                raise PlanError(f"No readable saved plan {args.plan_id!r} for this project.")
            show(plan)
            return 0
        if plans.plan is None:
            raise PlanError("There is no active plan. Create one with: coder plan create REQUEST")
        if action == "show":
            show(plans.plan)
        elif action == "export":
            print(json_text(plan_json(plans.plan)))
        elif action == "validate":
            report = validate_plan(plans.plan)
            if as_json:
                print(json.dumps(report.to_dict(), indent=2))
            else:
                print("The plan is valid." if report.ok else "The plan is not valid:")
                _print_report("\n".join([f"Error:   {e}" for e in report.errors]
                                        + [f"Warning: {w}" for w in report.warnings]))
            return 0 if report.ok else 1
        elif action == "status":
            if as_json:
                data = plan_json(plans.plan)
                print(json.dumps({key: data[key] for key in ("id", "status", "summary", "request",
                                                             "progress", "validation",
                                                             "execution_order")}, indent=2))
            else:
                _print_report(format_status(plans.plan))
        elif action == "next":
            following = plans.next_task()
            if as_json:
                print(json.dumps({"next_task": following.id if following else None,
                                  "plan_status": plans.plan.status}, indent=2))
            else:
                _print_report(format_next(plans.plan))
        elif action == "approve":
            _print_report(format_plan(plans.plan))
            report = validate_plan(plans.plan)
            if report.ok and not args.yes and not _confirm("Approve this plan?"):
                return 1
            plans.approve()
            print("Plan approved by you. Nothing has been executed; mark tasks as you work on them "
                  "(coder plan task start T1).")
        elif action == "reject":
            plan = plans.reject(args.reason)
            print(f"Plan {plan.status}. Its history is kept.")
        elif action == "replan":
            provider = client()
            plan, changes = plans.replan(args.change, provider, provider.model)
            show(plan, format_plan_changes(changes, plans.notes))
        elif action == "answer":
            question = next((q for q in plans.plan.blocking_questions if q.number == args.number), None)
            provider = client() if question is not None else None
            plan, replanned = plans.answer(args.number, args.text, provider,
                                           provider.model if provider else "")
            show(plan, "Planned again with your answer." if replanned else "Answer recorded.")
            return 1 if plan.planning_error else 0
        elif action == "retry":
            provider = client()
            plan = plans.retry(provider, provider.model)
            show(plan, format_plan_changes(None, plans.notes))
            return 1 if plan.planning_error else 0
        elif action == "route":
            from coder_ai.model_registry import ModelRegistry
            from coder_ai.routing.audit import record_routing_decision
            from coder_ai.routing.router import TaskRouter
            from coder_ai.tools.capability import CapabilityGate

            task = plans.plan.task(args.task_id)
            if task is None:
                raise PlanError(f"No task {args.task_id!r} in the active plan.")
            provider = client()
            digest = None
            try:
                digest = provider.model_build(provider.model)
            except Exception:
                pass
            gate = CapabilityGate()
            capability = gate.verify(provider, provider.model, digest)
            router = TaskRouter(ModelRegistry(provider, gate), capability)
            execution = router.route_execution(task, provider, provider.model, capability)
            review = router.route_review(task)
            record_routing_decision(
                execution if execution.analysis.role == "executor" else review,
                plan_id=plans.plan.id,
                project_id=manager.project_id,
            )
            if as_json:
                payload = {
                    "analysis": {
                        "task_id": execution.analysis.task_id,
                        "category": execution.analysis.category,
                        "complexity": execution.analysis.complexity,
                        "role": execution.analysis.role,
                        "capabilities": list(execution.analysis.required_capabilities),
                    },
                    "execution": {
                        "outcome": execution.outcome,
                        "reason": execution.reason,
                        "provider": execution.provider_id,
                        "model": execution.model_id,
                        "summary": execution.summary(),
                    },
                    "review_suggestion": {
                        "outcome": review.outcome,
                        "reason": review.reason,
                        "reviewer": review.reviewer_id,
                        "summary": review.summary(),
                    },
                }
                print(json.dumps(payload, indent=2))
            else:
                lines = [
                    f"Task {task.id} — category {execution.analysis.category}, "
                    f"complexity {execution.analysis.complexity}, role {execution.analysis.role}.",
                    f"Execution routing: {execution.summary()}",
                    f"Review routing: {review.summary()}",
                ]
                _print_report("\n".join(lines))
            return 0 if execution.outcome == "selected" or execution.analysis.role == "reviewer" else 1
        elif action == "review":
            from coder_ai.providers import egress_gate
            from coder_ai.review.workflow import ReviewWorkflowError

            previous = egress_gate.egress_approver()

            def review_approver(view: egress_gate.EgressConsentView) -> bool:
                if args.yes:
                    return True
                _print_report(view.preview)
                return _confirm("Send this review packet to the external reviewer?")

            egress_gate.set_egress_approver(review_approver)
            try:
                outcome = plans.run_ai_review(
                    args.task_id,
                    review_provider=args.review_provider,
                    egress_approver=review_approver,
                )
            except ReviewWorkflowError as error:
                _print_report(str(error), file=sys.stderr)
                return 1
            finally:
                egress_gate.set_egress_approver(previous)
            review = outcome.review
            if as_json:
                payload = {
                    "task": outcome.task_id,
                    "status": review.status,
                    "provider": review.provider_id,
                    "summary": review.summary,
                    "findings": [
                        {
                            "id": item.finding_id,
                            "severity": item.severity,
                            "category": item.category,
                            "title": item.title,
                            "explanation": item.explanation,
                            "file": item.file,
                            "line": item.line,
                        }
                        for item in review.findings
                    ],
                }
                print(json.dumps(payload, indent=2))
            else:
                print(f"AI review {review.status} via {review.provider_id}: {review.summary}")
                for item in review.findings:
                    print(f"- [{item.severity}] {item.title} ({item.category})")
            return 0 if review.status == "passed" else 1
        elif action == "coordinate":
            from coder_ai.providers import egress_gate
            from coder_ai.review.config import load_reviewer_settings
            from coder_ai.tools.builtin import builtin_registry
            from coder_ai.tools.capability import CapabilityGate
            from coder_ai.tools.permissions import ApprovalRequest

            provider = client()
            digest = None
            try:
                digest = provider.model_build(provider.model)
            except Exception:
                pass
            gate = CapabilityGate()
            capability = gate.verify(provider, provider.model, digest)
            registry = builtin_registry(manager.workspace)

            def cli_approve(request: ApprovalRequest) -> bool:
                if args.json:
                    return False
                _print_report(
                    f"Tool {request.tool} requested.\n{request.action}: {request.target}\n"
                    f"{request.impact}")
                return _confirm(f"Approve {request.tool} for this task?")

            review_settings = load_reviewer_settings()
            previous_egress = egress_gate.egress_approver()
            review_approver = None
            if args.review or args.review_provider or review_settings.enabled:
                def review_approver(view: egress_gate.EgressConsentView) -> bool:
                    if args.yes or args.json:
                        return args.yes
                    _print_report(view.preview)
                    return _confirm("Send this review packet to the external reviewer?")

                egress_gate.set_egress_approver(review_approver)
            try:
                outcome = plans.coordinate_plan(
                    provider, provider.model, registry, cli_approve, capability,
                    verify=not args.no_verify,
                    allow_retry=not args.no_retry,
                    ai_review=args.review or review_settings.enabled,
                    review_provider=args.review_provider,
                    egress_approver=review_approver,
                    recover=args.recover,
                )
            finally:
                if review_approver is not None:
                    egress_gate.set_egress_approver(previous_egress)
            report = outcome.report
            if args.json:
                print(json.dumps({
                    "summary": report.summary(),
                    "attempted": report.attempted,
                    "succeeded": report.succeeded,
                    "failed": report.failed,
                    "skipped": report.skipped,
                    "blocked": report.blocked,
                    "stopped_reason": report.stopped_reason,
                    "entries": [
                        {"task": entry.task_id, "action": entry.action, "detail": entry.detail}
                        for entry in report.entries
                    ],
                }, indent=2))
            else:
                print(report.summary())
            return 0 if report.failed == 0 and report.stopped_reason is None else 1
        elif action == "run":
            from coder_ai.review.config import load_reviewer_settings
            from coder_ai.tools.builtin import builtin_registry
            from coder_ai.tools.capability import CapabilityGate
            from coder_ai.tools.permissions import ApprovalRequest

            provider = client()
            digest = None
            try:
                digest = provider.model_build(provider.model)
            except Exception:
                pass
            gate = CapabilityGate()
            capability = gate.verify(provider, provider.model, digest)
            registry = builtin_registry(manager.workspace)

            def cli_approve(request: ApprovalRequest) -> bool:
                if as_json:
                    return False
                _print_report(
                    f"Tool {request.tool} requested.\n{request.action}: {request.target}\n"
                    f"{request.impact}")
                return _confirm(f"Approve {request.tool} for this task?")

            from coder_ai.providers import egress_gate

            review_settings = load_reviewer_settings()
            review_wanted = (
                args.review or args.review_provider is not None or review_settings.enabled
            )
            previous_egress = egress_gate.egress_approver()
            review_approver = None
            if review_wanted:
                def review_approver(view: egress_gate.EgressConsentView) -> bool:
                    if as_json:
                        return False
                    _print_report(view.preview)
                    return _confirm("Send this review packet to the external reviewer?")

                egress_gate.set_egress_approver(review_approver)
            try:
                result = plans.run_task(
                    args.task_id, provider, provider.model, registry, cli_approve, capability,
                    recover=args.recover, verify=not args.no_verify, allow_retry=not args.no_retry,
                    ai_review=args.review or review_settings.enabled,
                    review_provider=args.review_provider,
                    egress_approver=review_approver,
                )
            finally:
                if review_wanted:
                    egress_gate.set_egress_approver(previous_egress)
            task_after = result.plan.task(result.task_id)
            exit_ok = result.execution.status == "succeeded"
            if result.verification is not None:
                exit_ok = exit_ok and result.verification.status == "passed"
            if as_json:
                payload = {
                    "task": result.task_id,
                    "execution": {
                        "status": result.execution.status,
                        "tool_calls": result.execution.tool_calls,
                        "changeset_id": result.execution.changeset_id,
                        "summary": result.execution.summary,
                    },
                    "error": result.error,
                }
                if result.verification is not None:
                    payload["verification"] = {
                        "status": result.verification.status,
                        "summary": result.verification.summary,
                        "checks": len(result.verification.checks),
                    }
                if task_after is not None:
                    payload["task_status"] = task_after.status
                print(json_text(payload))
            else:
                print(f"{result.task_id} run {result.execution.status} "
                      f"({result.execution.tool_calls} tool calls).")
                if result.execution.summary:
                    _print_report(result.execution.summary)
                if result.verification is not None:
                    print(f"Verification: {result.verification.status} — "
                          f"{result.verification.summary}")
                    if task_after is not None and task_after.status == "completed":
                        print(f"{result.task_id} marked completed after verification passed.")
                if result.retry_rounds:
                    print(f"Automatic retries used: {result.retry_rounds}.")
                if result.failure_classification is not None:
                    _print_report(result.failure_classification.summary())
                if result.ai_review is not None:
                    print(f"AI review: {result.ai_review.status} — {result.ai_review.summary}")
                if result.supervisor_decision is not None:
                    _print_report(result.supervisor_decision.summary())
                if result.error:
                    _print_report(result.error, file=sys.stderr)
            if result.ai_review is not None and result.ai_review.status in ("failed", "refused"):
                exit_ok = False
            return 0 if exit_ok else 1
        elif action == "report":
            from coder_ai.agent.execution_report import (
                build_plan_report,
                build_task_report,
                format_task_report_text,
            )
            from coder_ai.autonomy.config import load_autonomy_settings

            settings = load_settings()
            autonomy = load_autonomy_settings()
            if getattr(args, "task_id", None):
                task = plans.plan.task(args.task_id)
                if task is None:
                    raise PlanError(f"No task {args.task_id.upper()} in this plan.")
                payload = build_task_report(
                    plans.plan,
                    task,
                    provider_id=settings.provider,
                    model=settings.model,
                )
                payload["autonomy_level"] = autonomy.level
                if args.json:
                    print(json_text(payload))
                else:
                    _print_report(format_task_report_text(payload))
                    print(f"Autonomy: {autonomy.level}")
                return 0
            report = build_plan_report(
                plans.plan,
                provider_id=settings.provider,
                model=settings.model,
            )
            body = report.to_dict()
            body["autonomy_level"] = autonomy.level
            if args.json:
                print(json_text(body))
            else:
                for entry in report.tasks:
                    _print_report(format_task_report_text(entry))
                    print("")
                print(f"Autonomy: {autonomy.level}")
            return 0
        elif action == "verify":
            result = plans.verify_task(args.task_id)
            task_after = result.plan.task(result.task_id)
            if as_json:
                print(json_text({
                    "task": result.task_id,
                    "verification": {
                        "status": result.verification.status,
                        "summary": result.verification.summary,
                        "checks": len(result.verification.checks),
                    },
                    "task_status": task_after.status if task_after else None,
                }))
            else:
                print(f"{result.task_id} verification {result.verification.status}: "
                      f"{result.verification.summary}")
                if task_after is not None and task_after.status == "completed":
                    print(f"{result.task_id} marked completed.")
            return 0 if result.verification.status == "passed" else 1
        elif action == "task":
            if args.action == "done" and args.override_verification and not as_json:
                if not _confirm("Mark done without passed verification? This is recorded."):
                    return 1
            _print_report(format_task(plans.task_action(
                args.action, args.task_id, args.note,
                override_verification=args.override_verification)))
        elif action == "priority":
            _print_report(format_task(plans.set_priority(args.task_id, args.level), detail=False))
        elif action == "remove":
            plans.remove_task(args.task_id)
            print(f"Removed {args.task_id.upper()} from the draft.")
        elif action == "require":
            plans.add_requirement(args.text)
            print("Requirement recorded. Run `coder plan replan \"...\"` to update the tasks.")
    except PlanError as error:
        _print_report(str(error), file=sys.stderr)
        return 1
    except ConfigError as error:
        print(f"Configuration error: {error}", file=sys.stderr)
        return 2
    except ProviderConfigurationError as error:
        _print_report(f"Provider configuration error: {error}", file=sys.stderr)
        return 2
    except ProviderError as error:
        _print_report(f"Provider error: {error}", file=sys.stderr)
        return 1
    if plans.save_error:
        print(f"Warning: the plan could not be saved ({plans.save_error}).", file=sys.stderr)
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
    from coder_ai.providers.audited import audited
    from coder_ai.providers.ollama import OllamaProvider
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
    # Testing installed Ollama models is local model management, so it uses Ollama directly;
    # its test requests are still recorded in the audit journal.
    provider = audited(OllamaProvider(OllamaClient(model=active, base_url=host)))
    rows = run_tests(provider, rows, names, refresh, store, inventory.status.api_version, active, progress)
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


def _active_registry():
    """Return (settings, sources, registry) for the active provider, or an exit code.

    Only the active provider is created; creating it contacts nothing.
    """
    from coder_ai.config.settings import ConfigError, resolve_settings
    from coder_ai.model_registry import ModelRegistry
    from coder_ai.providers import create_provider
    from coder_ai.providers.base import ProviderConfigurationError
    from coder_ai.tools.capability import CapabilityGate

    try:
        settings, sources = resolve_settings()
        provider = create_provider(settings)
    except ConfigError as error:
        _print_report(f"Configuration error: {error}", file=sys.stderr)
        return 2
    except ProviderConfigurationError as error:
        _print_report(f"Provider configuration error: {error}", file=sys.stderr)
        return 2
    return settings, sources, ModelRegistry(provider, CapabilityGate())


def list_models() -> int:
    """List the active provider's models with availability, locality and tool-test state.

    Exit codes: 0 listed, 1 the provider could not be asked, 2 bad configuration.
    """
    from coder_ai.model_registry import location
    from coder_ai.providers.base import ProviderError
    from coder_ai.providers.models import Availability

    context = _active_registry()
    if isinstance(context, int):
        return context
    settings, sources, registry = context
    provider = registry.provider
    info = provider.info
    try:
        models = registry.models()
    except ProviderError as error:
        _print_report(f"Could not list {info.name}'s models: {error}")
        _print_report(f"Active model: {settings.model} (from {sources['model']}), availability "
                      "unknown.")
        return 1
    active = registry.ref(settings.model) if settings.model else None
    rows = [("", "MODEL", "AVAILABILITY", "LOCATION", "TOOL CALLING")]
    for item in models:
        rows.append(("*" if item.ref == active else "", item.display_name,
                     item.availability.value.replace("_", " "), location(item),
                     registry.tool_state(item)))
    if active is not None and all(item.ref != active for item in models):
        missing = registry.lookup(settings.model)
        rows.append(("*", missing.display_name, missing.availability.value.replace("_", " "),
                     location(missing), "-"))
    lines = [f"Provider: {info.name} ({info.id})",
             f"{len(models)} model(s) available through {info.endpoint}", ""]
    if len(rows) > 1:
        widths = [max(len(row[column]) for row in rows) for column in range(4)]
        lines += ["  ".join(cell.ljust(width) for cell, width in zip(row[:4], widths))
                  + "  " + row[4] for row in rows]
        lines.append("")
    else:
        lines.append("No models are installed.")
    if active is not None:
        state = registry.lookup(settings.model).availability
        lines.append(f"* active model: {settings.model} (from {sources['model']})"
                     + ("" if state is Availability.AVAILABLE else
                        f", {state.value.replace('_', ' ')}"))
    lines.append("Details: `coder models show NAME`. Select: `coder models use NAME`.")
    _print_report("\n".join(lines))
    return 0


def _blank_model_name(name: str, command: str) -> bool:
    """Report an empty or whitespace-only model name; return True if it was blank.

    Checked before any provider is created, so nothing is contacted or changed.
    """
    if name.strip():
        return False
    _print_report(f"A model name is required: `coder models {command} NAME`. "
                  "`coder models list` shows the models.", file=sys.stderr)
    return True


def show_model(name: str, as_json: bool) -> int:
    """Show one model's identity, availability, context window and capability profile.

    Exit codes: 0 available, 1 not installed or unknown, 2 bad configuration or no name.
    """
    from coder_ai.config.settings import ConfigError
    from coder_ai.context.limits import read_context_settings
    from coder_ai.model_registry import location
    from coder_ai.providers.models import Availability

    if _blank_model_name(name, "show"):
        return 2
    context = _active_registry()
    if isinstance(context, int):
        return context
    settings, _, registry = context
    info = registry.provider.info
    descriptor = registry.details(name)
    profile = registry.profile(name, descriptor)
    window = None
    if descriptor.availability is Availability.AVAILABLE and not descriptor.remote:
        try:
            window = registry.context_window(descriptor.ref.model_id, read_context_settings(),
                                             descriptor)
        except ConfigError as error:
            _print_report(f"Configuration error: {error}", file=sys.stderr)
            return 2
    active = bool(settings.model) and registry.ref(settings.model) == descriptor.ref
    code = 0 if descriptor.availability is Availability.AVAILABLE else 1
    if as_json:
        print(json.dumps({"model": descriptor.to_dict(), "active": active,
                          "profile": profile.to_dict(),
                          "context_window": window.to_dict() if window else None}, indent=2))
        return code
    lines = [f"Model         {descriptor.ref.model_id}",
             f"Provider      {info.name} ({descriptor.ref.provider_id}) at {info.endpoint}",
             f"Active        {'yes' if active else 'no'}",
             f"Availability  {descriptor.availability.value.replace('_', ' ')}"
             + (f": {descriptor.detail}" if descriptor.detail else ""),
             f"Location      {location(descriptor)}",
             f"Build         {descriptor.build_id or 'unknown'}"]
    if profile.context_length is not None:
        lines.append(f"Max context   {profile.context_length:,} tokens "
                     f"({profile.context_source.value})")
    else:
        lines.append("Max context   unknown")
    if window is not None:
        lines.append(f"Usable window {window.tokens:,} tokens ({window.source}): {window.detail}")
    lines.append("Max output    unknown" if profile.max_output_tokens is None else
                 f"Max output    {profile.max_output_tokens:,} tokens "
                 f"({profile.max_output_source.value})")
    lines += ["", "Capabilities (support, evidence, detail):"]
    width = max(len(key) for key in profile.capabilities)
    for key, status in profile.capabilities.items():
        lines.append(f"  {key:<{width}}  {status.support.value:<11}  {status.source.value:<17}  "
                     f"{status.detail}")
    lines += ["", "Tool calling is used only after a structured tool-call test passes for this "
                  "exact build (`coder models test-tools NAME`); reported metadata never enables "
                  "it."]
    if descriptor.remote:
        from coder_ai.model_registry import remote_refusal

        lines += ["", remote_refusal(descriptor.ref.model_id, info.name)]
    _print_report("\n".join(lines))
    return code


def use_model(name: str, yes: bool) -> int:
    """Make an installed local model the active one in the config file, after confirmation.

    Exit codes: 0 saved or unchanged, 1 refused or declined, 2 bad configuration or no name.
    Unlike `coder setup`, this does not test the model; tools stay off until its tool-call
    test passes.
    """
    from coder_ai.config.editor import set_configured_model
    from coder_ai.config.settings import ConfigError, config_path
    from coder_ai.model_registry import ModelRefused

    if _blank_model_name(name, "use"):
        return 2
    context = _active_registry()
    if isinstance(context, int):
        return context
    settings, sources, registry = context
    info = registry.provider.info
    try:
        descriptor = registry.eligible(name)
    except ModelRefused as error:
        _print_report(f"Not changed: {error}", file=sys.stderr)
        return 1
    model = descriptor.ref.model_id
    if settings.model and registry.ref(settings.model) == descriptor.ref:
        _print_report(f"{model} is already the active model (from {sources['model']}); nothing "
                      "was changed.")
        return 0
    path = config_path()
    tools = registry.tool_state(descriptor)
    _print_report(f"Active model: {settings.model or 'none'} (from {sources['model']}).\n"
                  f"New model: {model} from {info.name}, local; tool-call test: {tools}.")
    if tools != "verified":
        _print_report("Project tools stay off with it until its tool-call test passes "
                      "(`coder models test-tools NAME`).")
    if not yes and not _confirm(f"Make {model} the active model? This updates {path}."):
        _print_report("Not changed.")
        return 1
    try:
        set_configured_model(path, model)
    except (OSError, ConfigError) as error:
        _print_report(f"Could not save the configuration: {error}. It was not changed.",
                      file=sys.stderr)
        return 1
    _print_report(f"Saved {model} as the active model in {path}. Restart CODER AI to use it.")
    override = os.environ.get("CODER_AI_MODEL", "").strip()
    if override and registry.ref(override) != descriptor.ref:
        _print_report(f"Warning: CODER_AI_MODEL={override} is set in your environment and "
                      f"overrides the config file, so {override} stays active until you unset it.")
    return 0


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
    from coder_ai.providers.base import ProviderConfigurationError

    folder = Path.cwd()
    try:
        app = CoderApp(settings, tools=ToolRuntime.for_folder(folder),
                       context=ContextManager.for_folder(folder, settings=context_settings))
    except ProviderConfigurationError as error:
        print(f"Provider configuration error: {error}", file=sys.stderr)
        print("Run `coder provider list` to check the provider setup.", file=sys.stderr)
        return 2
    if settings.model:
        from coder_ai.model_registry import ModelRefused, ModelRegistry
        from coder_ai.providers.base import ProviderError

        try:
            ModelRegistry(app.provider).check_local(settings.model)
        except ModelRefused as error:
            _print_report(f"Model refused: {error}", file=sys.stderr)
            return 2
        except ProviderError:
            pass  # Unreachable now: every request is checked again before anything is sent.
    app.run()
    return 0


def _subcommand(args: argparse.Namespace) -> str | None:
    """Return the chosen action of a command group (a fixed parser choice), if any."""
    if args.command == "provider" and getattr(args, "provider_action", None) == "key":
        return f"key-{args.key_action}"
    for name in ("models_action", "context_action", "plan_action", "provider_action",
                 "audit_action"):
        value = getattr(args, name, None)
        if isinstance(value, str):
            return value
    return None


def main(argv: Sequence[str] | None = None) -> int:
    """Parse arguments, run the requested command and return an exit code.

    The command and its action (never its arguments) and the exit code are recorded in the
    audit journal. A protected action whose audit record cannot be written is not performed
    (exit 1). Any audit recording problem during the command is printed to stderr.
    """
    from coder_ai import audit
    from coder_ai.audit import AuditEvent, AuditUnavailable, Outcome, Resource, ResourceKind

    args = build_parser().parse_args(argv)
    journal = audit.get_journal()
    notices: list = []
    listener = notices.append
    journal.add_listener(listener)
    code = 1
    try:
        code = _run(args)
    except AuditUnavailable as error:
        _print_report(f"Not done: {error}", file=sys.stderr)
        code = 1
    except KeyboardInterrupt:
        code = 130
        raise
    finally:
        command = args.command or "tui"
        subcommand = _subcommand(args)
        journal.record(AuditEvent(
            "cli.command", Outcome.SUCCEEDED if code == 0 else
            Outcome.CANCELLED if code == 130 else Outcome.FAILED, audit.actor("cli"),
            resource=Resource(ResourceKind.COMMAND, audit.identifier(command)),
            metadata={"command": command, "subcommand": subcommand, "exit_code": code}))
        journal.remove_listener(listener)
        _print_notices(notices)
    return code


def _print_notices(notices: list) -> None:
    """Print each distinct audit notice once, to stderr."""
    seen: set[str] = set()
    for notice in notices:
        if notice.message not in seen:
            seen.add(notice.message)
            label = "Audit error" if notice.level == "error" else "Audit warning"
            _print_report(f"{label}: {notice.message}", file=sys.stderr)


def _run(args: argparse.Namespace) -> int:
    """Run the parsed command and return its exit code."""
    if args.command == "setup":
        from coder_ai.setup.initial import run_setup

        return run_setup()

    if args.command == "doctor":
        from coder_ai.setup.doctor import run_doctor

        return run_doctor()

    if args.command == "autonomy":
        return run_autonomy(args.autonomy_action, args)

    if args.command == "hardware":
        return show_hardware(args.json)

    if args.command == "context":
        return run_context(args.context_action, args)

    if args.command == "plan":
        return run_plan(args.plan_action, args)

    if args.command == "provider":
        return run_provider(args.provider_action, args)

    if args.command == "review":
        return run_review(args.review_action, args)

    if args.command == "audit":
        return run_audit(args.audit_action, args)

    if args.command == "models":
        if args.models_action == "test-tools":
            return show_tool_tests(args.model, args.all, args.refresh, args.json)
        if args.models_action == "recommend" and args.tools:
            return show_tools_recommendation(args.json)
        if args.models_action in ("compatibility", "recommend"):
            return show_compatibility(args.models_action, args.json)
        if args.models_action == "show":
            return show_model(args.name, args.json)
        if args.models_action == "use":
            return use_model(args.name, args.yes)
        if args.models_action == "list" and not args.json:
            return list_models()
        listing = args.models_action == "list"
        return show_models(list_only=listing, as_json=listing and args.json)

    return launch_ui()
