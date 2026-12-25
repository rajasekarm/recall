import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from recall import hook
from recall.cli import main
from recall.store import MAX_LOG_TEXT, Location, Store

KEY = "gh" + "p_" + "aB3" * 12


@pytest.fixture
def send(repo):
    def send(name, assistant="claude-code", **details):
        event = {"hook_event_name": name, "session_id": "s1", "cwd": str(repo.path), **details}
        hook.handle(assistant, json.dumps(event))

    return send


@pytest.fixture
def entries(repo):
    def entries():
        with Store() as store:
            return store.list_log(str(repo.path), limit=100)

    return entries


def test_prompt_and_reply_are_logged(send, entries):
    send("UserPromptSubmit", prompt="Fix the login bug")
    send("Stop", last_assistant_message="Fixed it", stop_hook_active=False)
    send("UserPromptSubmit", assistant="codex", prompt="Now add a test")

    logged = entries()
    assert [(entry.assistant, entry.kind, entry.text) for entry in logged] == [
        ("claude-code", "prompt", "Fix the login bug"),
        ("claude-code", "reply", "Fixed it"),
        ("codex", "prompt", "Now add a test"),
    ]
    assert logged[0].branch == "main"
    assert logged[0].session == "s1"


def test_running_out_of_tokens_is_logged(send, entries):
    send("StopFailure", error="rate_limit", error_details="429 Too Many Requests")
    assert (entries()[0].kind, entries()[0].text) == ("error", "rate_limit: 429 Too Many Requests")


def test_events_without_text_are_skipped(send, entries):
    send("Stop", last_assistant_message=None)
    send("SessionStart", source="startup")
    assert entries() == []
    assert not hook.error_log().exists()


def test_secrets_never_reach_the_file(send, entries, recall_home):
    send("UserPromptSubmit", prompt=f"Use {KEY} please")
    assert entries()[0].text == "Use [hidden: GitHub token] please"
    assert all(KEY.encode() not in file.read_bytes() for file in recall_home.iterdir())


def test_secrets_are_hidden_in_task_records_too(store):
    shop = Location(project="/shop", folder="/shop", branch=None)
    task = store.create_task(shop, "codex", title="Login", goal=f"Use {KEY}")
    assert task.goal == "Use [hidden: GitHub token]"
    task = store.update_task(task.id, 1, shop, "codex", next=f"Try {KEY}")
    assert task.next == "Try [hidden: GitHub token]"


def test_long_text_is_cut_after_hiding_secrets(send, entries):
    padding = "x" * (MAX_LOG_TEXT - 11) + " "
    send("UserPromptSubmit", prompt=padding + KEY + "y " + "z" * 500)
    text = entries()[0].text
    assert "more characters]" in text
    assert "aB3" not in text
    assert len(text) < MAX_LOG_TEXT + 100


def test_old_entries_are_deleted(send, entries):
    send("UserPromptSubmit", prompt="Old")
    send("UserPromptSubmit", prompt="Almost old")
    with Store() as store:
        for entry, days in ((1, 15), (2, 13)):
            old = (datetime.now(UTC) - timedelta(days=days)).isoformat(timespec="microseconds")
            store.db.execute("UPDATE log SET created_at = ? WHERE id = ?", (old, entry))
    assert [entry.text for entry in entries()] == ["Almost old"]


def test_pause_stops_the_log(send, entries, repo, monkeypatch, capsys):
    monkeypatch.chdir(repo.path)
    main(["pause"])
    send("UserPromptSubmit", prompt="Private")
    assert entries() == []
    main(["log"])
    assert "log is paused" in capsys.readouterr().out

    main(["unpause"])
    send("UserPromptSubmit", prompt="Public")
    main(["log"])
    assert "[You to Claude Code, just now, on branch main]\nPublic" in capsys.readouterr().out


def test_log_can_be_deleted(send, entries, repo, monkeypatch, capsys):
    monkeypatch.chdir(repo.path)
    send("UserPromptSubmit", prompt="Oops")
    main(["log", "--delete"])
    assert capsys.readouterr().out == "Deleted 1 entries.\n"
    assert entries() == []


@pytest.mark.parametrize("text", ["not json", "{}", '{"hook_event_name": "UserPromptSubmit"}'])
def test_bad_input_never_disturbs_the_assistant(text, capsys):
    hook.handle("codex", text)
    assert capsys.readouterr() == ("", "")
    assert "codex" in hook.error_log().read_text()


def test_real_command_prints_nothing(repo, entries):
    """Codex rejects plain text from a Stop hook, and Claude Code would read it as context."""
    event = {
        "hook_event_name": "Stop",
        "session_id": "s1",
        "cwd": str(repo.path),
        "last_assistant_message": "Done é",
    }
    command = [Path(sys.executable).with_name("recall"), "hook", "--assistant", "codex"]
    result = subprocess.run(command, input=json.dumps(event).encode(), capture_output=True)
    assert (result.returncode, result.stdout, result.stderr) == (0, b"", b"")
    assert entries()[0].text == "Done é"
