"""The `recall` terminal command."""

import argparse
from collections.abc import Sequence

from recall import __version__


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="recall",
        description="Hand a coding task over between Claude Code and Codex.",
    )
    parser.add_argument("--version", action="version", version=f"recall {__version__}")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command and return its exit code. `argv` is None outside tests."""
    parser = build_parser()
    parser.parse_args(argv)
    parser.print_help()
    return 0
