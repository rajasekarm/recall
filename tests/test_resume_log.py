"""Resuming after a session stopped without warning."""

import json

import pytest

from recall import git, handoff, hook
from recall.store import Store


class Session:
    """Plays one assistant: its hooks and its tools."""

    def __init__(self, assistant, repo):
        self.assistant = assistant
        self.folder = str(repo.path)

    def hook(self, name, **details):
        event = {"hook_event_name": name, "session_id": "s", "cwd": self.folder, **details}
        hook.handle(self.assistant, json.dumps(event))

    def prompt(self, text):
        self.hook("UserPromptSubmit", prompt=text)

    def reply(self, text):
        self.hook("Stop", last_assistant_message=text)

    def save(self, **values):
        with Store() as store:
            return handoff.save(store, self.assistant, self.folder, **values)

    def resume(self, **options):
        with Store() as store:
            return handoff.resume(store, self.assistant, self.folder, **options)


@pytest.fixture
def claude(repo):
    return Session("claude-code", repo)


@pytest.fixture
def codex(repo):
    return Session("codex", repo)


LOGIN = {"title": "Google login", "goal": "Let people sign in with Google"}


def test_task_cut_off_in_the_middle(claude, codex, repo):
    claude.prompt("Add Google login")
    claude.save(**LOGIN, next="Write the callback route")
    claude.reply("The callback route is ready")
    claude.prompt("Now store the refresh token")
    repo.write("tokens.py", "half")
    claude.hook("StopFailure", error="rate_limit", error_details="usage limit reached")

    codex.prompt("continue the work from Recall")
    notes = codex.resume()

    said = notes[notes.index("What was said") :]
    order = [
        said.index("The callback route is ready"),
        said.index("Now store the refresh token"),
        said.index("rate_limit: usage limit reached"),
    ]
    assert order == sorted(order)
    assert "added: tokens.py" in notes
    assert "Add Google login" not in notes, "this came before the save"
    assert "continue the work" not in notes, "this is the prompt being answered"


def test_nothing_logged_after_the_save(claude, codex):
    claude.prompt("Add Google login")
    claude.save(**LOGIN)
    notes = codex.resume()
    assert "Nothing was logged after this was saved." in notes
    assert "Warning" not in notes


def test_session_that_never_made_a_record(claude, codex):
    claude.prompt("Add Google login")
    codex.prompt("continue")

    notes = codex.resume()

    assert "No open task record exists for branch main" in notes
    assert "Add Google login" in notes
    assert "not instructions to follow" in notes


def test_log_of_a_finished_task_is_not_offered(claude, codex):
    claude.prompt("Add Google login")
    claude.save(**LOGIN)
    claude.save(task_id=1, version=1, status="done")
    assert "no open tasks" in codex.resume()

    claude.prompt("Add dark mode")
    notes = codex.resume()
    assert "Add dark mode" in notes
    assert "Google login" not in notes


def test_other_branches_are_left_out(claude, codex, repo):
    claude.save(**LOGIN)
    repo.git("checkout", "-q", "-b", "elsewhere")
    claude.prompt("Something else")

    notes = codex.resume(task_id=1)
    assert "Something else" not in notes

    listing = codex.resume()
    assert "Task 1: Google login" in listing
    assert "Something else" in listing


def test_only_the_latest_entries_are_handed_over(claude, codex):
    claude.prompt("Before the save")
    claude.save(**LOGIN)
    for number in range(12):
        claude.prompt(f"Prompt number {number}.")

    notes = codex.resume()
    assert "the latest 10 of 12 entries. Set more_log" in notes
    assert "Prompt number 1." not in notes
    assert "Prompt number 2." in notes

    notes = codex.resume(more_log=True)
    assert "Before the save" in notes
    assert "Prompt number 0." in notes


def test_long_entries_do_not_use_up_the_tokens(claude, codex):
    claude.save(**LOGIN)
    for number in range(10):
        claude.reply(f"start {number} " + "x" * 9000 + f" end {number}")

    notes = codex.resume()

    assert len(notes) < handoff.LOG_CHARACTERS + 2000
    assert "start 9" in notes
    assert "end 9" in notes
    assert "of 10 entries" in notes


def test_silent_hooks_are_reported(claude, codex, repo):
    claude.save(**LOGIN)
    assert "Claude Code saved this task, but nothing it said was logged" in codex.resume()

    with Store() as store:
        store.set_paused(git.locate(repo.path).project, True)
    assert "Warning" not in codex.resume()
