import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

from recall import __version__
from recall.cli import main
from recall.store import Location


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


SHOP = Location(project="/code/shop", folder="/code/shop", branch="login")


@pytest.fixture
def task(store):
    return store.create_task(SHOP, "codex", title="Google login", goal="Sign in with Google")


def test_tasks_shows_this_project_only(repo, store, task, monkeypatch, capsys):
    monkeypatch.chdir(repo.path)
    assert main(["tasks"]) == 0
    assert "No tasks in this project" in capsys.readouterr().out

    here = Location(project=str(repo.path), folder=str(repo.path), branch="main")
    store.create_task(here, "codex", title="Dark mode", goal="Add it")
    main(["tasks"])
    assert capsys.readouterr().out == (
        "- Task 2: Dark mode (active, branch main, saved by Codex just now)\n"
    )


def test_tasks_all_groups_by_project(store, task, capsys):
    main(["tasks", "--all"])
    assert capsys.readouterr().out.startswith("/code/shop\n- Task 1: Google login")


def test_show(task, capsys):
    assert main(["show", "1"]) == 0
    assert "Goal: Sign in with Google" in capsys.readouterr().out


def test_missing_task_is_one_line_not_a_crash(capsys):
    assert main(["show", "9"]) == 1
    assert capsys.readouterr().err == "recall: There is no task 9.\n"


@pytest.mark.parametrize(("answer", "left"), [("y", 0), ("", 1), ("no", 1)])
def test_delete_asks_first(store, task, monkeypatch, answer, left):
    monkeypatch.setattr("builtins.input", lambda _: answer)
    main(["delete", "1"])
    assert len(store.list_tasks()) == left


def test_delete_without_asking(store, task):
    assert main(["delete", "1", "--yes"]) == 0
    assert store.list_tasks() == []


def test_checks(store, task, capsys):
    main(["checks"])
    assert "No records have been checked" in capsys.readouterr().out

    store.add_check(1, 1, "codex", "claude-code", "correct", None)
    store.add_check(1, 2, "codex", "claude-code", "wrong", "No callback route")
    main(["checks"])
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "2 checked: 1 correct, 0 incomplete, 1 wrong"
    assert lines[1].endswith(
        "task 1, wrong (written by Codex, checked by Claude Code): No callback route"
    )


def test_facts(repo, store, monkeypatch, capsys):
    monkeypatch.chdir(repo.path)
    main(["facts"])
    assert "No facts yet" in capsys.readouterr().out

    store.add_fact(str(repo.path), "claude-code", "Uses pip", "The user said so")
    store.replace_fact(1, str(repo.path), "codex", "Uses uv", "The user said so")
    store.db.execute("UPDATE old_facts SET saved_at = '2026-01-05T12:00:00.000000+00:00'")
    store.add_fact("/code/blog", "codex", "Uses npm", "The user said so")
    store.forget_fact(2)
    main(["facts"])
    today = date.today().isoformat()
    listed = f"- Fact 1: Uses uv (saved {today})\n  Evidence: The user said so\n"
    assert capsys.readouterr().out == f"{repo.path}\n{listed}"
    main(["facts", "--all"])
    assert (
        f"/code/blog\n- Fact 2: Uses npm (forgotten {today}, saved {today})"
        in capsys.readouterr().out
    )

    main(["fact", "1"])
    old = f"  2026-01-05 to {today}, by Claude Code: Uses pip\n    Evidence: The user said so\n"
    assert old in capsys.readouterr().out
    store.end_fact(1, "codex", "2026-01", "The user said so", "Uses poetry")
    main(["facts", "--all"])
    ended = f"- Fact 1, NO LONGER TRUE: Uses uv (saved {today}, true until 2026-01, replaced by"
    assert ended in capsys.readouterr().out
    main(["fact", "1"])
    assert f"  Recall was told that it ended {today}\n" in capsys.readouterr().out

    main(["fact", "1", "--delete"])
    assert main(["fact", "1"]) == 1
    assert "There is no fact 1." in capsys.readouterr().err


def test_howtos(repo, store, monkeypatch, capsys):
    monkeypatch.chdir(repo.path)
    main(["howtos"])
    assert "No how-tos yet" in capsys.readouterr().out

    values = {"when_to_use": "To ship", "how_to_check": "Look", "evidence": "Done today"}
    here = str(repo.path)
    store.add_howto(here, "claude-code", name="Release", steps="1. Push", **values)
    store.replace_howto(1, here, "codex", steps="1. Test\n2. Push", evidence="Failed without")
    store.add_howto("/code/blog", "codex", name="Post", steps="1. Write", **values)
    store.forget_howto(2)
    main(["howtos"])
    assert capsys.readouterr().out == f"{here}\n- How-to 1: Release. Use when: To ship\n"
    main(["howtos", "--all"])
    today = date.today().isoformat()
    line = f"/code/blog\n- How-to 2: Post. Use when: To ship (forgotten {today})\n"
    assert line in capsys.readouterr().out

    main(["howto", "1"])
    now, before = capsys.readouterr().out.split("--- Version 1, ")
    assert "1. Test\n2. Push" in now
    assert "Saved by Codex just now" in now
    assert before.startswith(f"{today} to {today}, by Claude Code\nRelease\n")
    assert "Steps:\n1. Push\n" in before
    main(["howto", "1", "--delete"])
    assert main(["howto", "1"]) == 1
    assert "There is no how-to 1." in capsys.readouterr().err
