"""Reminders to save, driven by the same events that Claude Code sends."""

import json

import pytest

from recall import handoff, hook
from recall.store import Store


class Session:
    """A Claude Code session that works in a repository. Each step returns its reminder."""

    def __init__(self, repo, name="s1", folder=None):
        self.repo, self.name, self.folder = repo, name, str(folder or repo.path)

    def _send(self, event, **details):
        base = {"hook_event_name": event, "session_id": self.name, "cwd": self.folder}
        return hook.handle("claude-code", json.dumps({**base, **details}))

    def prompt(self, text="Go on"):
        return self._send("UserPromptSubmit", prompt=text)

    def tool(self, name, response="", agent=None, **given):
        details = {"agent_id": agent} if agent else {}
        answer = self._send(
            "PostToolUse", tool_name=name, tool_input=given, tool_response=response, **details
        )
        if not answer:
            return ""
        output = json.loads(answer)["hookSpecificOutput"]
        assert output["hookEventName"] == "PostToolUse"
        return output["additionalContext"]

    def edit(self, text, tool="Edit"):
        self.repo.write("app", text)
        return self.tool(tool)

    def save(self, task_id=None, version=None, **values):
        with Store() as store:
            answer = handoff.save(store, "claude-code", self.folder, task_id, version, **values)
        given = {"folder": self.folder, "task_id": task_id}
        blocks = [{"type": "text", "text": answer}]
        assert self.tool("mcp__recall__save_task", blocks, **given) == ""


@pytest.fixture
def session(repo):
    session = Session(repo)
    assert session.prompt("Fix the total") == ""
    yield session
    assert not hook.error_log().exists()


def test_first_change_without_a_record_gets_a_reminder(session):
    assert session.tool("Bash") == "", "looking around is not work"
    reminder = session.edit("two")
    assert "no open task record" in reminder
    assert "mcp__recall__save_task" in reminder
    assert session.edit("three") == "", "one reminder is enough for now"


@pytest.mark.parametrize("tool", ["Bash", "Agent"])
def test_changes_count_whoever_makes_them(session, tool):
    assert "no open task record" in session.edit("two", tool)


def test_ignored_reminder_comes_back(session):
    reminders = [bool(session.edit(f"change {number}")) for number in range(7)]
    assert reminders == [True, False, False, False, False, True, False]


def test_saved_task_is_kept_up_to_date(session):
    session.edit("two")
    session.save(title="Total", goal="Sum it")
    reminders = [session.edit(f"change {number}") for number in range(5)]
    assert reminders[:4] == [""] * 4
    assert "since you last saved task 1." in reminders[4]
    session.save(1, 1, done="All of it")
    assert session.edit("more") == ""


def test_commit_is_a_moment_to_save(session, repo):
    session.edit("two")
    session.save(title="Total", goal="Sum it")
    session.edit("three")
    repo.commit("Fix the total")
    assert "saved task 1." in session.tool("Bash")
    session.save(1, 1, status="done")
    assert session.tool("Bash") == ""


def test_commit_of_saved_work_needs_nothing(session, repo):
    session.edit("two")
    session.save(title="Total", goal="Sum it", status="done")
    repo.commit("Fix the total")
    assert session.tool("Bash") == ""


def test_edit_and_commit_in_one_command(session, repo):
    repo.commit("Fix the total", app="two")
    assert "no open task record" in session.tool("Bash")


def test_moving_to_other_commits_is_not_work(session, repo):
    repo.git("checkout", "-q", "-b", "other")
    repo.commit("Other work", app="two")
    session.prompt()
    repo.git("checkout", "-q", "main")
    assert session.tool("Bash") == ""
    repo.git("merge", "-q", "--ff-only", "other")
    assert session.tool("Bash") == ""


def test_your_own_edits_do_not_count(session, repo):
    repo.write("app", "by hand")
    assert session.prompt("I changed app myself") == ""
    assert session.tool("Bash") == ""


def test_next_prompt_reminds_of_what_was_left_unsaved(session):
    session.edit("two")
    assert session.prompt() == "", "it was reminded of that one already"
    session.edit("three")
    assert "no open task record" in session.prompt()
    assert session.prompt() == ""


def test_finished_task_does_not_cover_new_work(session):
    session.edit("two")
    session.save(title="Total", goal="Sum it", status="done")
    assert "no open task record" in session.edit("three")


def test_resumed_task_is_the_record(session, store):
    session.save(title="Total", goal="Sum it")
    later = Session(session.repo, "s2")
    later.prompt("Continue")
    answer = handoff.resume(store, "claude-code", later.folder)
    later.tool("mcp__recall__resume_task", answer, folder=later.folder)
    assert later.edit("two") == ""
    store.delete_task(1)
    assert "no open task record" in later.edit("three")


def test_reading_an_old_task_does_not_make_it_the_record(session, store):
    session.save(title="Total", goal="Sum it", status="done")
    later = Session(session.repo, "s2")
    later.prompt("New work")
    answer = handoff.resume(store, "claude-code", later.folder, 1)
    later.tool("mcp__recall__resume_task", answer, folder=later.folder, task_id=1)
    assert "no open task record" in later.edit("two")


def test_subagents_are_left_alone(session, repo):
    repo.write("app", "two")
    assert session.tool("Edit", agent="a1") == ""
    assert "no open task record" in session.tool("Agent")


def test_sessions_are_counted_apart(session, repo):
    session.edit("two")
    other = Session(repo, "s2")
    other.prompt()
    assert "no open task record" in other.edit("three")


def test_other_worktree_starts_from_its_own_files(session, repo, tmp_path):
    session.edit("two")
    session.save(title="Total", goal="Sum it")
    repo.git("worktree", "add", "-q", "-b", "side", str(tmp_path / "side"))
    session.folder = str(tmp_path / "side")
    assert session.tool("Bash") == ""


def test_without_git_only_edits_count(tmp_path):
    folder = tmp_path / "plain"
    folder.mkdir()
    session = Session(None, folder=folder)
    session.prompt()
    assert session.tool("Bash") == ""
    assert "no open task record" in session.tool("Write")


def test_codex_is_not_reminded(repo):
    event = {"hook_event_name": "UserPromptSubmit", "session_id": "s1", "cwd": str(repo.path)}
    assert hook.handle("codex", json.dumps({**event, "prompt": "Go on"})) == ""
    with Store() as store:
        assert store.db.execute("SELECT count(*) FROM progress").fetchone()[0] == 0
