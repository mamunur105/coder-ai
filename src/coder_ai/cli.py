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
    task = plan_actions.add_parser("task", help="change a task's status yourself")
    task.add_argument("action", choices=("start", "done", "fail", "block", "unblock", "pause",
                                         "reopen", "cancel"))
    task.add_argument("task_id", help="a task ID such as T2")
    task.add_argument("note", nargs="?", default="", help="a note (required for fail and block)")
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
        elif action == "task":
            _print_report(format_task(plans.task_action(args.action, args.task_id, args.note)))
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
    # Testing installed Ollama models is local model management, so it uses Ollama directly.
    provider = OllamaProvider(OllamaClient(model=active, base_url=host))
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

    if args.command == "plan":
        return run_plan(args.plan_action, args)

    if args.command == "provider":
        return run_provider(args.provider_action, args)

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
