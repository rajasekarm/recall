"""Resuming after a session stopped without warning."""

import json

import pytest

from recall import git, handoff, hook
from recall.store import Store


class Session:
    """Plays one session of an assistant: its hooks and its tools."""

    def __init__(self, assistant, repo, name=None):
        self.assistant = assistant
        self.folder = str(repo.path)
        self.name = name or assistant

    def hook(self, name, **details):
        event = {"hook_event_name": name, "session_id": self.name, "cwd": self.folder, **details}
        hook.handle(self.assistant, json.dumps(event))

    def prompt(self, text):
        self.hook("UserPromptSubmit", prompt=text)

    def reply(self, text):
        self.hook("Stop", last_assistant_message=text)

    def save(self, **values):
        with Store() as store:
            answer = handoff.save(
                store, self.assistant, self.folder, session=self._sent_id(), **values
            )
        self._after_tool("save_task", answer, values)
        return answer

    def resume(self, **options):
        with Store() as store:
            answer = handoff.resume(
                store, self.assistant, self.folder, session=self._sent_id(), **options
            )
        self._after_tool("resume_task", answer, options)
        return answer

    def _sent_id(self):
        """Codex tells the tools which session calls them. Claude Code tells only its hooks."""
        return self.name if self.assistant == "codex" else None

    def _after_tool(self, tool, answer, given):
        if self.assistant == "claude-code":
            self.hook(
                "PostToolUse",
                tool_name=f"mcp__recall__{tool}",
                tool_input={"folder": self.folder, **given},
                tool_response=[{"type": "text", "text": answer}],
            )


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
    assert "Nothing was logged about this task after it was saved." in notes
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


@pytest.mark.parametrize("assistant", ["claude-code", "codex"])
def test_chat_of_other_sessions_is_left_out(assistant, codex, repo):
    worker = Session(assistant, repo, "worker")
    worker.prompt("Add Google login")
    worker.save(**LOGIN)
    other = Session("claude-code", repo, "other")
    other.prompt("Suggest names for my cat")
    other.reply("Miso or Biscuit")
    worker.reply("The callback route is ready")

    codex.prompt("continue")
    notes = codex.resume()
    assert "The callback route is ready" in notes
    assert "Miso" not in notes
    assert "Left out: 2 log entries" in notes

    notes = codex.resume(more_log=True)
    assert "Add Google login" in notes
    assert "Miso" not in notes, "an assistant may ask for more of the log right away"
    assert "Left out: 2 log entries" in notes

    notes = codex.resume(more_log=True, other_chat=True)
    told_apart = notes.index("It may be unrelated")
    assert notes.index("Add Google login") < told_apart < notes.index("Miso")


def test_session_that_resumed_and_stopped_before_it_saved(claude, codex, repo):
    claude.save(**LOGIN)
    codex.prompt("continue")
    codex.resume()
    codex.reply("Half of the callback is written")
    codex.prompt("Use the state parameter")

    notes = Session("claude-code", repo, "third").resume()
    assert "Half of the callback is written" in notes
    assert "Use the state parameter" in notes
    assert "Left out" not in notes


def test_each_task_gets_its_own_part_of_a_session(claude, codex):
    claude.save(**LOGIN)
    claude.reply("Login is half done")
    claude.prompt("Something else first: add dark mode")
    claude.save(title="Dark mode", goal="Add a dark theme")
    claude.reply("The dark theme has colors")
    claude.prompt("Now the toggle")

    login = codex.resume(task_id=1)
    assert "Login is half done" in login
    said = login[login.index("What was said") :]
    assert "dark" not in said
    assert said.endswith("clearly about this one:\n- Now the toggle"), "this could be about either"
    dark = codex.resume(task_id=2)
    assert "Login is half done" not in dark
    assert "The dark theme has colors" in dark
    assert "Now the toggle" in dark
    assert "about the other task" not in dark


def test_going_back_to_a_task_after_a_side_job(claude, codex):
    claude.save(**LOGIN)
    claude.prompt("Quickly fix the footer")
    claude.save(title="Footer", goal="Fix the footer", status="done")
    claude.reply("The footer is fixed")
    claude.prompt("Back to the login: store the refresh token")

    notes = codex.resume()
    assert "store the refresh token" in notes
    assert "footer" not in notes


def test_save_by_an_unknown_session_leaves_nothing_out(claude, codex, repo):
    """As with an older Recall. Nobody knows which chat is about the task, so all of it is."""
    claude.save(**LOGIN)
    with Store() as store:
        handoff.save(store, "codex", codex.folder, 1, 1, done="The button")
    codex.reply("The callback route is ready")
    claude.prompt("Go on with the login")

    third = Session("claude-code", repo, "third")
    third.prompt("continue")
    notes = third.resume()
    assert "The callback route is ready" in notes
    assert "Go on with the login" in notes
    assert "Left out" not in notes


def test_work_that_moved_to_a_new_branch_is_offered(claude, codex, repo):
    claude.save(**LOGIN)
    repo.git("checkout", "-q", "-b", "login")
    claude.prompt("Go on with the callback")
    assert "Go on with the callback" in codex.resume()


def test_last_reply_of_a_finished_task_is_not_offered(claude, codex):
    claude.prompt("Add Google login")
    claude.save(**LOGIN, status="done")
    claude.reply("Login works")
    assert "no open tasks" in codex.resume()


def test_links_go_away_with_the_log_and_the_task(claude, store):
    def links():
        return store.db.execute("SELECT count(*) FROM session_links").fetchone()[0]

    claude.prompt("Add Google login")
    claude.save(**LOGIN)
    claude.save(title="Footer", goal="Fix the footer")
    store.delete_task(2)
    assert links() == 1

    store.db.execute("UPDATE session_links SET created_at = '2020'")
    store.db.execute(
        "INSERT INTO log SELECT 9, 'x', assistant, project, branch, kind, text, '2020' FROM log"
    )
    Store().close()
    assert links() == 1, "the session is still in the log"
    store.db.execute("UPDATE log SET created_at = '2020'")
    Store().close()
    assert links() == 0


def test_unsaved_return_to_an_earlier_task_is_visible(claude, codex):
    claude.save(title="Colors", goal="Parse colors")
    claude.prompt("Now add sizes")
    claude.save(title="Sizes", goal="Parse sizes")
    for number in range(11):
        claude.prompt(f"Question {number} about sizes")
    claude.prompt("Back to the colors task: it must also accept #abc. " + "x" * 500)
    claude.reply("Understood")

    colors = codex.resume(task_id=1)
    assert "it must also accept #abc" in colors
    assert "x" * 200 not in colors
    assert "(the latest 10 of 12)" in colors
    assert "Now add sizes" not in colors, "that one was saved as the other task"


def test_killed_between_the_save_and_its_link(claude, codex, repo):
    """In Claude Code, the hook that links a save runs after it."""
    claude.prompt("Add Google login")
    claude.save(**LOGIN)
    other = Session("claude-code", repo, "other")
    with Store() as store:
        handoff.save(store, "claude-code", claude.folder, 1, 1, done="The button")
    other.prompt("Suggest names for my cat")
    claude.prompt("Now store the refresh token")

    for _ in range(2):  # The second time, the first resume is the latest link.
        codex.prompt("continue")
        notes = codex.resume()
        assert "store the refresh token" in notes
        assert "names for my cat" not in notes
        assert "Left out: 1 log entries" in notes


def test_killed_after_going_back_to_an_earlier_task(claude, codex):
    claude.save(**LOGIN)
    claude.save(title="Footer", goal="Fix the footer")
    claude.prompt("Back to the login")
    with Store() as store:
        handoff.save(store, "claude-code", claude.folder, 1, 1, done="The button")
    claude.hook("StopFailure", error="rate_limit", error_details="usage limit reached")
    notes = codex.resume(task_id=1)
    assert "usage limit reached" in notes[notes.index("What was said") :]
