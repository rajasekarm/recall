"""The `recall` terminal command."""

import argparse
from collections.abc import Sequence

from recall import __version__
from recall.handoff import ASSISTANTS


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="recall",
        description="Hand a coding task over between Claude Code and Codex.",
    )
    parser.add_argument("--version", action="version", version=f"recall {__version__}")
    commands = parser.add_subparsers(title="commands", metavar="<command>")

    mcp = commands.add_parser("mcp", help="run the tools (started by the assistant, not by you)")
    mcp.add_argument("--assistant", required=True, choices=ASSISTANTS)
    mcp.set_defaults(run=run_mcp)
    return parser


def run_mcp(options: argparse.Namespace) -> int:
    # Loading the MCP library takes about half a second, so only this command does it.
    from recall.server import build_server

    build_server(options.assistant).run()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command and return its exit code. `argv` is None outside tests."""
    parser = build_parser()
    options = parser.parse_args(argv)
    if "run" not in options:
        parser.print_help()
        return 0
    return options.run(options)
