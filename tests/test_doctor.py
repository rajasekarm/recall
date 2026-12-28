"""Breaks one part of an installed Recall at a time, and expects `recall doctor` to say so."""

import json
import os

import pytest

from recall import doctor, embedding, hook, install
from recall.cli import main
from recall.store import Location, Store


class Model:
    def embed(self, text):
        return b""


@pytest.fixture
def installed(home, monkeypatch):
    assert install.install().problems == []
    monkeypatch.setattr(embedding, "load", Model)
    return home


@pytest.fixture
def no_start(monkeypatch):
    """Skip starting the real tools, in tests that are about something else."""
    monkeypatch.setattr(doctor, "_start_and_list_tools", lambda command: doctor.TOOLS)


def log_something(assistant):
    with Store() as store:
        store.note_facts_loaded(assistant)
        store.add_log(Location("/shop", "/shop", None), assistant, "s", "prompt", "hello")


def test_everything_works(installed, capsys):
    """This one starts the real tools for both assistants."""
    log_something("claude-code")
    log_something("codex")
    assert main(["doctor"]) == 0
    output = capsys.readouterr().out
    assert output.count("the tools start and answer") == 2
    assert output.count("the hooks are in place") == 2
    assert output.count("the skills are in place") == 2
    assert output.count("last logged just now") == 2
    assert output.count("facts last loaded just now") == 2


def test_a_missing_model_is_reported(installed, no_start, monkeypatch):
    monkeypatch.undo()
    monkeypatch.setenv("RECALL_HOME", str(installed / "elsewhere"))
    lines = doctor.examine().lines
    assert (
        "  PROBLEM  search only compares words, not meaning: the search model is not downloaded"
        in lines
    )


def test_untrusted_codex_hooks_get_a_hint(installed, no_start):
    log_something("claude-code")
    results = doctor.examine()
    assert not results.broken
    hints = [line for line in results.lines if line.startswith("  check")]
    assert len(hints) == 2
    assert all("type /hooks in Codex" in hint for hint in hints)


def test_untrusted_new_hook_is_noticed_while_the_log_works(installed, no_start):
    """What happens in Codex after an update that adds a hook to ones already trusted."""
    log_something("codex")
    with Store() as store:
        store.db.execute("DELETE FROM fact_loads")
    lines = doctor.examine().lines
    assert "  ok       last logged just now" in lines
    assert any("facts were never loaded" in line and "/hooks" in line for line in lines)


def test_nothing_is_connected(home, no_start, capsys):
    assert main(["doctor"]) == 1
    output = capsys.readouterr().out
    assert output.count("the tools are not connected") == 2
    assert "missing hooks: SessionStart, UserPromptSubmit, PostToolUse, Stop, StopFailure" in output
    assert "missing skills: recall-resume, recall-handoff, recall-save" in output
    assert "run: recall install" in output


def test_command_was_removed(installed, capsys):
    (installed / "bin/recall").unlink()
    assert main(["doctor"]) == 1
    output = capsys.readouterr().out
    assert output.count("the tools did not start") == 2
    assert output.count("the hooks start a command that does not exist") == 2


def test_one_hook_is_missing(installed, no_start):
    path = installed / ".codex/hooks.json"
    settings = json.loads(path.read_text())
    del settings["hooks"]["Stop"]
    path.write_text(json.dumps(settings))
    results = doctor.examine()
    assert results.broken
    assert "  PROBLEM  missing hooks: Stop" in results.lines


def test_unreadable_files(installed, no_start):
    (installed / ".claude/settings.json").write_text("{ // comment")
    (installed / ".codex/config.toml").write_text("not toml")
    text = "\n".join(doctor.examine().lines)
    assert "~/.claude/settings.json could not be read" in text
    assert "~/.codex/config.toml could not be read" in text


def test_missing_assistant_is_not_a_problem(home, no_start, monkeypatch):
    monkeypatch.setattr(embedding, "load", Model)
    (home / "bin/codex").unlink()
    install.install()
    results = doctor.examine()
    assert not results.broken
    assert "  not installed" in results.lines


def test_failed_hook_is_mentioned(installed, no_start):
    hook.handle("codex", "not json")
    assert any("a hook failed on" in line for line in doctor.examine().lines)

    old = 1_600_000_000
    os.utime(hook.error_log(), (old, old))
    assert not any("a hook failed on" in line for line in doctor.examine().lines)


def test_broken_database(installed, no_start):
    (installed / ".recall/recall.db").write_text("this is not a database, not even nearly")
    results = doctor.examine()
    assert results.broken
    assert any("database could not be opened" in line for line in results.lines)
