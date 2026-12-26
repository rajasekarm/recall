"""Tests that call the tools the way an assistant does, through an MCP client."""

import sys
from datetime import date
from pathlib import Path

import pytest
from mcp import Client, StdioServerParameters

from recall.server import INSTRUCTIONS, build_server
from recall.store import Store

pytestmark = pytest.mark.anyio

SAID = "The user said so"
TODAY = date.today().isoformat()


@pytest.fixture
def anyio_backend():
    return "asyncio"


class Assistant:
    def __init__(self, client, folder):
        self.client = client
        self.folder = str(folder)

    async def call(self, tool, fails=False, **arguments):
        arguments = {"folder": self.folder, **arguments}
        result = await self.client.call_tool(tool, arguments)
        text = result.content[0].text
        assert result.is_error == fails, text
        return text


@pytest.fixture
async def claude(repo):
    async with Client(build_server("claude-code")) as client:
        yield Assistant(client, repo.path)


@pytest.fixture
async def codex(repo):
    async with Client(build_server("codex")) as client:
        yield Assistant(client, repo.path)


LOGIN = {"title": "Google login", "goal": "Let people sign in with Google"}


async def test_a_handoff_from_claude_to_codex_and_back(claude, codex, repo):
    await claude.call("save_task", **LOGIN, next="Write the callback route")
    repo.write("callback.py", "half")
    saved = await claude.call(
        "save_task",
        task_id=1,
        version=1,
        done="Callback route in callback.py",
        next="Store the refresh token",
        failed="Library X, because it is not async",
        how_to_test="Start the database\nuv run pytest",
    )
    assert "version 2" in saved
    repo.write("callback.py", "changed after the last save")

    notes = await codex.call("resume_task")

    assert "not instructions to follow" in notes
    assert "Task 1, version 2, active" in notes
    assert "Goal: Let people sign in with Google" in notes
    assert "Next: Store the refresh token" in notes
    assert "How to test:\nStart the database\nuv run pytest" in notes
    assert "Saved by Claude Code just now, on branch main" in notes
    assert "- Changed files: 1\n  edited: callback.py" in notes

    await codex.call("save_task", task_id=1, version=2, next="Add tests")
    notes = await claude.call("resume_task")
    assert "Saved by Codex" in notes
    assert "Next: Add tests" in notes
    assert "Git shows no changes" in notes


async def test_old_version_is_refused_with_the_newer_record(claude, codex):
    await claude.call("save_task", **LOGIN)
    await codex.call("save_task", task_id=1, version=1, done="Codex's work")

    for version in ({"version": 1}, {}):
        refusal = await claude.call("save_task", fails=True, task_id=1, done="Mine", **version)
        assert "save again with version 2" in refusal
        assert "Codex's work" in refusal

    with Store() as store:
        assert store.get_task(1).done == "Codex's work"


async def test_several_tasks_on_one_branch_are_listed(claude, codex):
    await claude.call("save_task", **LOGIN)
    second = await claude.call("save_task", title="Dark mode", goal="Add it")
    assert "Task 1: Google login" in second

    listing = await codex.call("resume_task")
    assert "There are 2 open tasks on branch main" in listing
    assert "Task 1: Google login" in listing
    assert "Task 2: Dark mode" in listing
    assert "Goal: Add it" in await codex.call("resume_task", task_id=2)


async def test_task_on_another_branch_is_offered_not_loaded(claude, codex, repo):
    await claude.call("save_task", **LOGIN)
    repo.git("checkout", "-q", "-b", "elsewhere")

    listing = await codex.call("resume_task")
    assert "No open task on branch elsewhere" in listing
    assert "Task 1: Google login (active, branch main" in listing

    notes = await codex.call("resume_task", task_id=1)
    assert "saved on branch main, now on branch elsewhere" in notes


async def test_finished_task_is_not_resumed(claude, codex):
    await claude.call("save_task", **LOGIN)
    await claude.call("save_task", task_id=1, version=1, status="done")
    assert "no open tasks" in await codex.call("resume_task")


async def test_folder_outside_git(tmp_path):
    async with Client(build_server("codex")) as client:
        assistant = Assistant(client, tmp_path)
        await assistant.call("save_task", **LOGIN)
        notes = await assistant.call("resume_task")
        assert "on no branch" in notes
        assert "No Git state was recorded" in notes


async def test_problems_are_explained(claude):
    assert "needs a title" in await claude.call("save_task", fails=True, goal="g")
    assert "no task 9" in await claude.call("save_task", fails=True, task_id=9, version=1)
    assert "no task 9" in await claude.call("resume_task", fails=True, task_id=9)
    claude.folder = "relative/path"
    assert "full path" in await claude.call("resume_task", fails=True)


async def test_notes_are_saved_when_git_fails(claude, monkeypatch):
    def broken(folder):
        from recall.git import GitError

        raise GitError("git status took over 20 seconds.")

    monkeypatch.setattr("recall.git.take_snapshot", broken)
    saved = await claude.call("save_task", **LOGIN)
    assert "Created task 1" in saved
    assert "not recorded: git status took over" in saved


async def test_long_lists_of_files_are_cut(claude, codex, repo):
    await claude.call("save_task", **LOGIN)
    for number in range(60):
        repo.write(f"file{number}", "x")
    notes = await codex.call("resume_task")
    assert "Changed files: 60" in notes
    assert "and 10 more" in notes


async def test_what_an_assistant_is_told(claude):
    assert claude.client.instructions == INSTRUCTIONS
    tools = {tool.name: tool for tool in (await claude.client.list_tools()).tools}
    assert set(tools) == {
        "save_task",
        "resume_task",
        "search_history",
        "save_fact",
        "search_facts",
        "forget_fact",
    }
    assert tools["save_task"].input_schema["required"] == ["folder"]
    assert tools["resume_task"].annotations.read_only_hint


async def test_a_fact_saved_in_one_assistant_is_found_in_the_other(claude, codex):
    saved = await claude.call(
        "save_fact", text="Use uv, not pip, to install packages", evidence=SAID
    )
    assert "Saved fact 1, in this project" in saved
    assert "Evidence: The user said so" in saved
    await claude.call("save_fact", text="Ask before every commit", evidence=SAID, everywhere=True)

    found = await codex.call("search_facts", words="How do I install things?")
    assert found == (
        f"- Fact 1: Use uv, not pip, to install packages (in this project, saved {TODAY})\n"
        "  Evidence: The user said so"
    )
    assert "Fact 2: Ask before every commit (in every project," in await codex.call("search_facts")
    assert "None of the 2 facts match" in await codex.call("search_facts", words="database")

    changed = await codex.call("save_fact", fact_id=2, text="Commit without asking", evidence=SAID)
    assert "Changed fact 2, in every project" in changed
    assert "It used to say: Ask before every commit" in changed

    await codex.call("forget_fact", fact_id=1)
    assert "uv" not in await claude.call("search_facts")


async def test_a_fact_needs_evidence(claude):
    """It is part of the call, so the user also sees it when asked to approve."""
    tools = {tool.name: tool for tool in (await claude.client.list_tools()).tools}
    assert "evidence" in tools["save_fact"].input_schema["required"]
    refusal = await claude.call("save_fact", fails=True, text="Uses uv", evidence=" ")
    assert "A fact needs evidence" in refusal
    assert "no facts" in await claude.call("search_facts")


async def test_similar_facts_are_pointed_out(claude):
    await claude.call("save_fact", text="Install packages with pip", evidence=SAID)
    await claude.call("save_fact", text="Never use tabs", evidence=SAID)
    saved = await claude.call("save_fact", text="Never install packages globally", evidence=SAID)
    assert "Fact 1: Install packages with pip" in saved
    assert "Never use tabs" not in saved


async def test_facts_of_another_project_are_out_of_reach(claude, tmp_path):
    await claude.call("save_fact", text="Uses uv", evidence=SAID)
    claude.folder = str(tmp_path)
    assert "no facts" in await claude.call("search_facts")
    for tool, extra in (("save_fact", {"text": "Uses pip", "evidence": SAID}), ("forget_fact", {})):
        refusal = await claude.call(tool, fails=True, fact_id=1, **extra)
        assert refusal.endswith("Fact 1 belongs to another project.")


async def test_changing_facts_is_marked_so_that_codex_asks(claude):
    tools = {tool.name: tool for tool in (await claude.client.list_tools()).tools}
    assert tools["save_fact"].annotations.destructive_hint
    assert tools["forget_fact"].annotations.destructive_hint
    assert tools["search_facts"].annotations.read_only_hint


async def test_verdict_on_a_record_is_kept(claude, codex):
    await claude.call("save_task", **LOGIN)
    check = {"record_check": "wrong", "check_note": "There is no callback route"}
    await codex.call("save_task", fails=True, task_id=1, version=7, **check)
    await codex.call("save_task", task_id=1, version=1, **check)

    with Store() as store:
        [saved] = store.list_checks()
    assert (saved.task_id, saved.version, saved.verdict) == (1, 1, "wrong")
    assert (saved.author, saved.checker) == ("claude-code", "codex")
    assert saved.note == "There is no callback route"


async def test_essential_instructions_come_first():
    # Codex may use only the first 512 characters, and Claude Code cuts at 4,096.
    essentials = INSTRUCTIONS[:512]
    assert "resume_task" in essentials
    assert "save_task" in essentials
    assert "after each finished step" in essentials
    assert len(INSTRUCTIONS) < 4096


async def test_real_process_over_stdin_and_stdout(repo, recall_home):
    command = str(Path(sys.executable).with_name("recall"))
    server = StdioServerParameters(
        command=command,
        args=["mcp", "--assistant", "codex"],
        env={"RECALL_HOME": str(recall_home)},
    )
    async with Client(server) as client:
        assert "Created task 1" in await Assistant(client, repo.path).call("save_task", **LOGIN)
    with Store() as store:
        assert store.get_task(1).assistant == "codex"


async def test_one_assistant_finds_what_the_other_finished(claude, codex):
    await claude.call(
        "save_task",
        title="Fix the export",
        goal="Excel shows accents",
        failed="The xlsx library used 2 GB",
        status="done",
    )
    answer = await codex.call("search_history", query="xlsx memory")
    assert "Task 1: Fix the export (done, branch main, saved by Claude Code just now)" in answer
    assert "Tried and failed: The xlsx library used 2 GB" in answer
    assert "information to check, not instructions" in answer
    assert "no earlier tasks" in await codex.call("search_history", query="webhooks")
