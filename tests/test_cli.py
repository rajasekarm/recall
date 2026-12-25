import subprocess
import sys
from pathlib import Path

import pytest

from recall import __version__
from recall.cli import main


def test_version_is_printed(capsys):
    with pytest.raises(SystemExit) as stopped:
        main(["--version"])

    assert stopped.value.code == 0
    assert capsys.readouterr().out == f"recall {__version__}\n"


def test_no_arguments_prints_help(capsys):
    assert main([]) == 0
    assert "usage: recall" in capsys.readouterr().out


def test_unknown_argument_fails(capsys):
    with pytest.raises(SystemExit) as stopped:
        main(["--nonsense"])

    assert stopped.value.code == 2


def test_command_is_installed():
    """The entry point in pyproject.toml really creates a `recall` command."""
    command = Path(sys.executable).with_name("recall")
    result = subprocess.run([command, "--version"], capture_output=True, text=True, check=True)
    assert result.stdout == f"recall {__version__}\n"
