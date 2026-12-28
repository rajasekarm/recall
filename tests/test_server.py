"""Tests that call the tools the way an assistant does, through an MCP client."""

import sys
from datetime import date
from pathlib import Path

import pytest
from mcp import Client, StdioServerParameters
from mcp.shared.exceptions import MCPError
from mcp.types import ElicitResult

from recall import howtos
from recall.server import INSTRUCTIONS, build_server, instructions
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


class User:
    """Stands in for the user in front of Codex, who is shown Recall's questions."""

    def __init__(self):
        self.reply = ElicitResult(action="accept", content={"answer": "Yes"})
        self.questions = []

    async def answer(self, context, question):
        self.questions.append(question)
        return self.reply


@pytest.fixture
def user():
    return User()


@pytest.fixture
async def codex(repo, user):
    async with Client(build_server("codex"), elicitation_callback=user.answer) as client:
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


async def test_codex_tells_which_session_works_on_a_task(codex, store):
    """The real Codex sends this with every call, and its hooks get the same id."""
    arguments = {"folder": codex.folder, **LOGIN}
    await codex.client.call_tool("save_task", arguments, meta={"sessionId": "s1"})
    await codex.client.call_tool("resume_task", {"folder": codex.folder}, meta={"sessionId": "s2"})
    links = store.session_links(store.get_task(1).project)
    assert [(link.session, link.kind) for link in links] == [("s1", "saved"), ("s2", "resumed")]


async def test_failed_attempts_of_both_assistants_are_kept(claude, codex):
    await claude.call("save_task", **LOGIN, failed="Library X, because it is not async")
    await codex.call("save_task", task_id=1, version=1, failed="Library Y, because it is slow")
    await claude.call("save_task", task_id=1, version=2, done="Used library Z", status="done")

    notes = await codex.call("resume_task", task_id=1)
    assert "Library X, because it is not async\nLibrary Y, because it is slow" in notes
    found = await codex.call("search_history", query="Library X")
    assert "Library X, because it is not async" in found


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


async def test_a_session_that_is_too_old_is_told_to_restart(claude):
    await claude.call("save_task", **LOGIN)
    with Store() as store:
        store.db.execute("PRAGMA user_version = 999")
        store.db.execute("PRAGMA application_id = 999")
    for tool, arguments in [("save_task", LOGIN), ("resume_task", {}), ("search_facts", {})]:
        answer = await claude.call(tool, fails=True, **arguments)
        assert "restart this session" in answer
        assert "Install the latest" not in answer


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
    assert claude.client.instructions == instructions("claude-code")
    tools = {tool.name: tool for tool in (await claude.client.list_tools()).tools}
    assert set(tools) == {
        "save_task",
        "resume_task",
        "task_versions",
        "undo_task",
        "search_history",
        "save_fact",
        "change_fact",
        "end_fact",
        "search_facts",
        "forget_fact",
        "save_howto",
        "change_howto",
        "find_howtos",
        "forget_howto",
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
    assert "No current fact clearly fits, out of 2." in await codex.call(
        "search_facts", words="database"
    )

    changed = await codex.call(
        "change_fact", fact_id=2, text="Commit without asking", evidence=SAID
    )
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


async def test_a_close_fact_is_compared_before_saving(claude, codex, user):
    await claude.call("save_fact", text="Install packages with pip", evidence=SAID)
    await claude.call("save_fact", text="Never use tabs", evidence=SAID)
    new = {"text": "Never install packages globally", "evidence": SAID}

    answer = await codex.call("save_fact", **new)
    assert answer.startswith("NOT SAVED YET: Never install packages globally")
    assert "Fact 1: Install packages with pip (in this project," in answer
    assert "compared_with set to [1]" in answer
    assert "tabs" not in answer
    assert "globally" not in await codex.call("search_facts")

    assert "Saved fact 3" in await codex.call("save_fact", **new, compared_with=[1])
    assert user.questions == [], "comparing is the assistant's work, not the user's"


async def test_one_answer_settles_a_conflict(claude):
    await claude.call("save_fact", text="Install packages with pip", evidence=SAID)
    uv = "Install packages with uv"
    assert "NOT SAVED YET" in await claude.call("save_fact", text=uv, evidence=SAID)
    await claude.call("end_fact", fact_id=1, evidence=SAID, new_text=uv)
    # What ended does not stand in the way, but going back to it is worth a word.
    assert "true until" not in await claude.call("save_fact", text="Ask first", evidence=SAID)
    again = await claude.call(
        "save_fact", text="Install packages with pip!", evidence=SAID, compared_with=[2]
    )
    assert "Saved fact 4" in again
    assert "These stopped being true before." in again
    assert "Fact 1, NO LONGER TRUE: Install packages with pip (" in again


async def test_facts_of_another_project_are_out_of_reach(claude, tmp_path):
    await claude.call("save_fact", text="Uses uv", evidence=SAID)
    claude.folder = str(tmp_path)
    assert "no facts" in await claude.call("search_facts")
    for tool, extra in (
        ("change_fact", {"text": "Uses pip", "evidence": SAID}),
        ("end_fact", {"evidence": SAID}),
        ("forget_fact", {}),
    ):
        refusal = await claude.call(tool, fails=True, fact_id=1, **extra)
        assert refusal.endswith("Fact 1 belongs to another project.")


async def test_a_new_fact_is_saved_without_a_question(codex, user):
    saved = await codex.call("save_fact", text="Use tabs", evidence=SAID)
    assert "Tell the user in one line what you saved." in saved
    assert user.questions == []


async def test_codex_users_see_what_they_agree_to(codex, user):
    await codex.call("save_fact", text="Use tabs", evidence=SAID)
    await codex.call("change_fact", fact_id=1, text="Use spaces", evidence="setup.cfg:3")
    await codex.call("forget_fact", fact_id=1)

    changed, forgotten = (each.message for each in user.questions)
    assert "In this project: Use spaces\nEvidence: setup.cfg:3" in changed
    assert "It now says, in this project: Use tabs" in changed
    assert "Forget this" in forgotten
    assert "Fact 1, in this project: Use spaces" in forgotten


@pytest.mark.parametrize(
    "reply",
    [
        ElicitResult(action="accept", content={"answer": "No"}),
        ElicitResult(action="accept", content={}),  # how Codex approves an empty form by itself
        ElicitResult(action="decline"),
        ElicitResult(action="cancel"),
    ],
    ids=["no", "empty", "decline", "cancel"],
)
async def test_codex_changes_no_fact_without_a_yes(codex, user, reply):
    await codex.call("save_fact", text="Use tabs", evidence=SAID)
    user.reply = reply
    await codex.call("change_fact", fails=True, fact_id=1, text="Use spaces", evidence=SAID)
    await codex.call("end_fact", fails=True, fact_id=1, evidence=SAID, new_text="Use spaces")
    await codex.call("forget_fact", fails=True, fact_id=1)

    assert len(user.questions) == 3
    with Store() as store:
        assert store.get_fact(1).text == "Use tabs"
        assert not store.get_fact(1).forgotten_at


async def test_codex_changes_no_fact_if_it_cannot_show_a_question(repo):
    async with Client(build_server("codex")) as client:
        await Assistant(client, repo.path).call("save_fact", text="Use tabs", evidence=SAID)
        with pytest.raises(MCPError, match="elicitation"):
            await client.call_tool("forget_fact", {"folder": str(repo.path), "fact_id": 1})
    with Store() as store:
        assert not store.get_fact(1).forgotten_at


async def test_nobody_is_asked_about_a_change_that_cannot_work(codex, user):
    await codex.call("save_fact", text="Use tabs", evidence=SAID)
    change = {"fact_id": 1, "text": "Use spaces", "evidence": " "}
    assert "needs evidence" in await codex.call("change_fact", fails=True, **change)
    assert "no fact 9" in await codex.call("forget_fact", fails=True, fact_id=9)
    await codex.call("forget_fact", fact_id=1)
    assert "was forgotten" in await codex.call("forget_fact", fails=True, fact_id=1)
    assert len(user.questions) == 1


async def test_a_fact_that_stopped_being_true_becomes_history(claude, codex, user):
    await claude.call("save_fact", text="Install packages with pip", evidence=SAID)
    move = {"evidence": "The user said: we moved in 2025", "new_text": "Install packages with uv"}
    ended = await codex.call("end_fact", fact_id=1, true_until="2025", **move)
    assert "True now, in this project, as fact 2: Install packages with uv" in ended

    [question] = user.questions
    assert question.message == (
        "Keep this only as history, because it is no longer true?\n\n"
        "Fact 1, in this project: Install packages with pip\n"
        "True until: 2025\nEvidence: The user said: we moved in 2025\n\n"
        "True now, in this project: Install packages with uv"
    )
    history = (
        "No longer true. These are history, so do not follow them:\n"
        "- Fact 1, NO LONGER TRUE: Install packages with pip (in this project, "
        f"saved {TODAY}, true until 2025, replaced by fact 2)\n"
        "  Evidence: The user said so\n"
        "  Evidence that it ended: The user said: we moved in 2025"
    )
    for words in ("", "packages"):
        found = await claude.call("search_facts", words=words)
        assert found.startswith("- Fact 2: Install packages with uv")
        assert found.endswith(history)
    old_name = await claude.call("search_facts", words="pip")
    assert old_name.startswith("No current fact clearly fits, out of 1.")
    assert history in old_name
    other = await claude.call("search_facts", words="penguins")
    assert "Facts that are no longer true: 1, and none clearly fits." in other

    refusal = await claude.call("change_fact", fails=True, fact_id=1, text="Use npm", evidence=SAID)
    assert "is history, because it stopped being true" in refusal


async def test_correcting_an_end_date_shows_both_dates(codex, user):
    await codex.call("save_fact", text="Use tabs", evidence=SAID)
    await codex.call("end_fact", fact_id=1, evidence=SAID)
    await codex.call("end_fact", fact_id=1, true_until="2025", evidence=SAID)
    await codex.call("end_fact", fact_id=1, true_until="2025-06", evidence="The commit")
    await codex.call("end_fact", fact_id=1, new_text="Use spaces", evidence=SAID)
    first, unknown, dated, replaced = (question.message for question in user.questions)
    assert first.startswith("Keep this only as history")
    assert "True until: 2025\nIt now says: not known\n" in unknown
    assert dated == (
        "Correct what is remembered about this fact? It is history already.\n\n"
        "Fact 1, in this project: Use tabs\n"
        "True until: 2025-06\nIt now says: 2025\nEvidence: The commit"
    )
    assert "It now says" not in replaced
    assert "True now, in this project: Use spaces" in replaced


async def test_nobody_is_asked_about_an_end_that_cannot_work(codex, user):
    await codex.call("save_fact", text="Use tabs", evidence=SAID)
    for wrong, reason in (
        ({"true_until": "last month"}, "is not a date"),
        ({"true_until": "9999-01"}, "is still to come"),
        ({"new_text": " Use  tabs"}, "says the same"),
    ):
        call = {"fact_id": 1, "evidence": SAID, **wrong}
        assert reason in await codex.call("end_fact", fails=True, **call)
    assert user.questions == []


async def test_each_user_is_asked_once(claude, codex):
    """Claude Code asks because of its own rule, and Codex because Recall sends a question. The
    destructive mark would make Codex ask a second time."""
    for assistant, marked in ((claude, True), (codex, False)):
        tools = {tool.name: tool for tool in (await assistant.client.list_tools()).tools}
        assert not tools["save_fact"].annotations.destructive_hint
        for name in (
            "change_fact",
            "end_fact",
            "forget_fact",
            "save_howto",
            "change_howto",
            "forget_howto",
        ):
            assert tools[name].annotations.destructive_hint == marked
            assert "consent" not in tools[name].input_schema["properties"]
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
    for assistant in ("claude-code", "codex"):
        assert len(instructions(assistant)) < 4096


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


RELEASE = {
    "name": "Release a new version",
    "when_to_use": "The user wants to publish the shop",
    "steps": "1. Run `make test`\n2. Tag v<version>\n3. Push the tag",
    "how_to_check": "`make status` shows the new version",
    "pitfalls": "Pushing before the tests pass breaks the site",
    "evidence": "Released 1.2 this way in task 4",
}
NEW = {"result": "Released 1.2, and `make status` shows it", **RELEASE}


async def test_a_howto_saved_in_one_assistant_is_used_in_the_other(claude, codex, user):
    saved = await claude.call("save_howto", **NEW)
    assert saved.startswith("Saved how-to 1, in this project: Release a new version\n")

    found = await codex.call("find_howtos", howto_id=1)
    assert "not to be run without asking" in found
    assert f"How-to 1 (in this project, saved {TODAY}, version 1): Release a new version" in found
    for text in RELEASE.values():
        assert text in found
    assert found == await codex.call("find_howtos", words="publish the shop")

    changed = await codex.call(
        "change_howto",
        howto_id=1,
        steps="1. Run `make test`\n2. Update the changelog\n3. Tag v<version>",
        evidence="Released 1.3 this way",
    )
    assert "now version 2" in changed
    assert "Changed: steps, evidence." in changed
    [question] = user.questions
    assert "Change how-to 1, in this project: Release a new version?" in question.message
    assert "Steps:\n  1. Run `make test`\n+ 2. Update the changelog" in question.message
    assert "- 3. Push the tag" in question.message
    assert "Pitfalls" not in question.message, "only what changes is asked about"
    assert "Update the changelog" in await claude.call("find_howtos", howto_id=1)

    await claude.call("forget_howto", howto_id=1)
    assert "no how-tos" in await codex.call("find_howtos")
    assert "was forgotten" in await codex.call("find_howtos", fails=True, howto_id=1)


async def test_codex_users_see_the_whole_howto_before_it_is_saved(codex, user):
    await codex.call("save_howto", **NEW)
    [question] = user.questions
    # Codex shows only the start of a question that is taller than the window.
    assert question.message.startswith('If you cannot see the last line, "End of the question."')
    assert question.message.endswith("\n\nEnd of the question.")
    assert "In this project: Release a new version" in question.message
    for text in RELEASE.values():
        assert text in question.message


async def test_pressing_enter_changes_nothing(codex, user):
    """Codex selects the first answer, and may not show all of the question."""
    await codex.call("save_howto", **NEW)
    await codex.call("save_fact", text="Use tabs", evidence=SAID)
    long = {"text": "x " * 200, "evidence": SAID}
    await codex.call("change_fact", fact_id=1, **long)
    await codex.call("forget_fact", fact_id=1)
    for question in user.questions:
        assert question.requested_schema["properties"]["answer"]["enum"] == ["No", "Yes"]
    assert user.questions[1].message.endswith("\n\nEnd of the question.")


async def test_the_result_comes_before_the_question(claude, codex):
    """The rule is in every text that may be the only one a model has read so far."""
    for assistant, each in (("claude-code", claude), ("codex", codex)):
        tools = {tool.name: tool for tool in (await each.client.list_tools()).tools}
        for text in (
            tools["save_howto"].description,
            each.client.instructions,
            howtos.how_to_save(assistant),
            howtos.offer(assistant),
        ):
            # Claude Code offers in its result. Codex asks after it, in the same turn.
            assert ("End your full result with one line" in text) == (each is claude)
            assert ("in the same turn" in text) == (each is codex)


async def test_claude_code_is_told_to_finish_its_result(claude, codex):
    """When the user asked for the how-to along with the work, the question comes first."""
    assert "not written your full result" in await claude.call("save_howto", **NEW)
    assert "full result" not in await codex.call("save_howto", **{**NEW, "name": "Other"})


async def test_the_result_is_part_of_the_question(claude, codex, user):
    """Claude Code asks before it writes its result, and shows what the tool was given."""
    tools = {tool.name: tool for tool in (await claude.client.list_tools()).tools}
    schema = tools["save_howto"].input_schema
    assert list(schema["properties"])[:2] == ["folder", "result"]
    assert "result" in schema["required"]
    await claude.call("save_howto", fails=True, **{**NEW, "result": ""})

    await codex.call("save_howto", **NEW)
    assert "Finished: Released 1.2, and `make status` shows it" in user.questions[0].message
    assert "Finished" not in await codex.call("find_howtos", howto_id=1), "it is not saved"


async def test_a_short_question_is_only_the_question(codex, user):
    await codex.call("save_howto", **NEW)
    await codex.call("forget_howto", howto_id=1)
    assert user.questions[-1].message.startswith("Forget this")
    assert "End of the question" not in user.questions[-1].message


async def test_codex_saves_no_howto_without_a_yes(codex, user):
    user.reply = ElicitResult(action="accept", content={"answer": "No"})
    assert "Nothing was changed" in await codex.call("save_howto", fails=True, **NEW)
    assert "no how-tos" in await codex.call("find_howtos")

    user.reply = ElicitResult(action="accept", content={"answer": "Yes"})
    await codex.call("save_howto", **NEW)
    user.reply = ElicitResult(action="decline")
    await codex.call("change_howto", fails=True, howto_id=1, steps="1. Push", evidence=SAID)
    await codex.call("forget_howto", fails=True, howto_id=1)
    with Store() as store:
        assert store.get_howto(1).version == 1
        assert not store.get_howto(1).forgotten_at


async def test_nobody_is_asked_about_a_howto_that_cannot_be_saved(codex, claude, user):
    await claude.call("save_howto", **NEW)
    same_name = await codex.call(
        "save_howto", fails=True, **{**NEW, "name": "release a NEW version"}
    )
    assert "How-to 1 is already called 'Release a new version'" in same_name
    long = {**NEW, "name": "Other", "steps": "x" * 4001}
    assert "the limit is 4000" in await codex.call("save_howto", fails=True, **long)
    empty = {**NEW, "name": "Other", "how_to_check": " "}
    assert "needs text for: how to check" in await codex.call("save_howto", fails=True, **empty)
    same = {"howto_id": 1, "steps": RELEASE["steps"], "evidence": "It worked again"}
    assert "nothing to change" in await codex.call("change_howto", fails=True, **same)
    assert user.questions == []


async def test_howtos_of_another_project_are_out_of_reach(claude, tmp_path):
    await claude.call("save_howto", **NEW)
    await claude.call("save_howto", **{**NEW, "name": "Tidy branches"}, everywhere=True)
    claude.folder = str(tmp_path)
    listed = await claude.call("find_howtos")
    assert "Tidy branches" in listed
    assert "Release" not in listed
    for tool, extra in (
        ("find_howtos", {}),
        ("change_howto", {"steps": "1. Push", "evidence": SAID}),
        ("forget_howto", {}),
    ):
        refusal = await claude.call(tool, fails=True, howto_id=1, **extra)
        assert refusal.endswith("How-to 1 belongs to another project.")


async def test_a_finished_task_is_the_moment_to_offer_a_howto(claude):
    created = await claude.call("save_task", **LOGIN)
    updated = await claude.call("save_task", task_id=1, version=1, done="Half")
    finished = await claude.call("save_task", task_id=1, version=2, status="done")
    assert "save_howto" not in created + updated
    assert "save_howto with the steps that worked" in finished


async def test_a_task_goes_back_without_a_question(claude, codex, user, tmp_path):
    await claude.call("save_task", **LOGIN, failed="Library X: not async")
    await codex.call("save_task", task_id=1, version=1, goal="Wrong", failed="Port 80 is taken")

    assert "Goal: Wrong" in await codex.call("task_versions", task_id=1)
    assert LOGIN["goal"] in await codex.call("task_versions", task_id=1, version=1)
    refused = await codex.call("undo_task", fails=True, task_id=1, version=1, back_to=1)
    assert "Nothing was changed" in refused
    elsewhere = str(tmp_path)
    await codex.call("undo_task", fails=True, folder=elsewhere, task_id=1, version=2, back_to=1)

    answer = await codex.call("undo_task", task_id=1, version=2, back_to=1)
    assert "not the code" in answer
    assert "out of the record:\nPort 80 is taken\nAsk if they are still true" in answer
    assert "version 3 for the next update" in answer
    assert user.questions == []
    notes = await claude.call("resume_task")
    assert LOGIN["goal"] in notes
    assert "before you try the same again:\nPort 80 is taken\n\n" in notes
    tools = {tool.name: tool for tool in (await codex.client.list_tools()).tools}
    assert tools["task_versions"].annotations.read_only_hint
    assert not tools["undo_task"].annotations.destructive_hint
