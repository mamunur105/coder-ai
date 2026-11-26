"""Command-line entry point for the ``coder`` and ``coder-ai`` commands."""

import argparse
import json
import sys
from collections.abc import Sequence

from coder_ai import __version__
from coder_ai.config.settings import ConfigError, load_settings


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
    return parser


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

    from coder_ai.ui.app import CoderApp

    CoderApp(settings).run()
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

    return launch_ui()
