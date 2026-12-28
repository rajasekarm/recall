import json
import subprocess
import sys
from datetime import UTC, date, datetime, timedelta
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


def start_session(repo, assistant):
    event = {"hook_event_name": "SessionStart", "source": "startup", "cwd": str(repo.path)}
    return hook.handle(assistant, json.dumps({**event, "session_id": "s1"}))


def test_new_session_starts_with_the_facts(repo, entries):
    text = start_session(repo, "codex")
    assert text.startswith("When you start work that will change files, call Recall's save_task")
    assert "\n\nRecall has no current facts for this project." in text
    with Store() as store:
        store.add_fact(None, "codex", "Ask before every commit", "The user said so")
        store.add_fact(str(repo.path), "codex", "Use uv, not pip", "The user said so")
        store.add_fact("/elsewhere", "codex", "Use npm", "The user said so")

    today = date.today().isoformat()
    text = start_session(repo, "claude-code")
    assert "\n\nFacts from Recall" in text
    assert "call Recall's save_fact" in text
    assert text.endswith(
        f"\n\nIn this project:\n- Fact 2: Use uv, not pip (saved {today})"
        "\n  Evidence: The user said so"
        f"\n\nIn every project:\n- Fact 1: Ask before every commit (saved {today})"
        "\n  Evidence: The user said so"
    )
    assert entries() == []


def test_long_fact_list_is_cut(repo):
    with Store() as store:
        for number in range(50):
            store.add_fact(str(repo.path), "codex", f"{number} " + "x" * 400, "The user said so")
    text = start_session(repo, "codex")
    assert "- Fact 50: 49 xxx" in text, "the newest facts come first"
    assert "- Fact 1: " not in text
    assert text.endswith("37 more did not fit. Find them with search_facts.")
    assert len(text) < 7000


def test_evidence_makes_room_for_more_facts(repo):
    with Store() as store:
        for number in range(20):
            store.add_fact(str(repo.path), "codex", f"{number} " + "x" * 200, "y" * 200)
    text = start_session(repo, "codex")
    assert text.count("- Fact ") == 20, "every fact fits once the evidence is left out"
    assert "yyy" not in text
    assert "search_facts shows it" in text


def test_new_session_starts_with_the_names_of_howtos(repo):
    assert "call Recall's save_howto" in start_session(repo, "codex")
    values = {"steps": "1. Secret step", "how_to_check": "Look", "evidence": "Done today"}
    with Store() as store:
        for project, name in ((None, "Tidy branches"), (str(repo.path), "Release")):
            store.add_howto(project, "codex", name=name, when_to_use=f"To {name}", **values)
        store.add_howto("/elsewhere", "codex", name="Deploy", when_to_use="To deploy", **values)
    text = start_session(repo, "claude-code")
    assert (
        "\n- How-to 2: Release. Use when: To Release"
        "\n- How-to 1: Tidy branches. Use when: To Tidy branches\n\n" in text
    )
    assert "Secret step" not in text, "the steps are only loaded when they are needed"
    assert "Deploy" not in text


@pytest.mark.parametrize(("count", "shown"), [(20, 20), (60, 48)])
def test_long_list_of_howtos_is_cut(repo, count, shown):
    with Store() as store:
        for number in range(count):
            store.add_howto(
                str(repo.path),
                "codex",
                name=f"{number:02} does something",
                when_to_use="x" * 150,
                steps="1. Go",
                how_to_check="Look",
                evidence="Done today",
            )
    text = start_session(repo, "codex")
    assert text.count("\n- How-to ") == shown
    assert "xxx" not in text, "the names matter more than when to use them"
    assert ("more did not fit. find_howtos lists them." in text) == (shown < count)


def test_facts_reach_the_assistant_through_the_real_command(repo):
    with Store() as store:
        store.add_fact(str(repo.path), "codex", "Le café est fermé", "The user said so")
    event = {"hook_event_name": "SessionStart", "session_id": "s1", "cwd": str(repo.path)}
    command = [Path(sys.executable).with_name("recall"), "hook", "--assistant", "codex"]
    result = subprocess.run(command, input=json.dumps(event).encode(), capture_output=True)
    assert "- Fact 1: Le café est fermé" in result.stdout.decode()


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
