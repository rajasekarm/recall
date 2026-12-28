"""Reminding Claude Code to save its task while it works.

The rule to save is given once, when a session starts, and is easily forgotten by the time there
is something to save. So Recall watches the files, and speaks up at the moment work happens.
Only Claude Code needs this. Codex saves without it.

The same hook also notes which task a session works on, because Claude Code does not tell the tools
which session called them. Codex does.
"""

import json
import re

from recall import git
from recall.store import Location, Progress, Store, TaskNotFound

SAVE_TOOL = "mcp__recall__save_task"
RESUME_TOOL = "mcp__recall__resume_task"
EDIT_TOOLS = ("Edit", "Write", "NotebookEdit")
# The tools after which the files may be different. Agent stands for all that a subagent did.
WATCHED_TOOLS = (*EDIT_TOOLS, "Bash", "Agent", SAVE_TOOL, RESUME_TOOL)

# How many steps that changed files may go unsaved before the next reminder.
STEPS_BETWEEN_REMINDERS = 5

_CREATED = re.compile(r"Created task (\d+), version ")
_RESUMED = re.compile(r"Task (\d+), version \d+, (?:active|paused)\b")


def after_prompt(store: Store, location: Location, session: str) -> str:
    """Start from the files as they are now, so that your own edits in between do not count."""
    state = _state(location)
    with store.progress(session, location) as progress:
        progress.snapshot = state.to_json() if state else None
        if progress.steps == progress.reminded:
            return ""
        return _remind(store, progress)


def after_tool(store: Store, location: Location, session: str, event: dict) -> str:
    """Take note of what a tool did, and return a reminder if it is time for one."""
    tool = event["tool_name"]
    if tool in (SAVE_TOOL, RESUME_TOOL):
        _note_record(store, session, event)
        return ""
    state = _state(location)
    with store.progress(session, location) as progress:
        before = git.Snapshot.from_json(progress.snapshot) if progress.snapshot else None
        progress.snapshot = state.to_json() if state else None
        committed = False
        if before and state:
            changed = before.commit == state.commit and before.files != state.files
            if before.commit != state.commit and git.last_move_was_commit(location.folder):
                committed = True
                # A command can edit and commit in one go. What was uncommitted before is not new.
                paths = git.paths_between(location.folder, before.commit, state.commit)
                changed = not paths <= before.files.keys()
        else:
            changed = tool in EDIT_TOOLS
        progress.steps += changed
        waiting = progress.steps - progress.reminded
        first = progress.reminded == 0 and not _has_open_record(store, progress)
        if not waiting or not (committed or first or waiting >= STEPS_BETWEEN_REMINDERS):
            return ""
        return _remind(store, progress)


def _note_record(store: Store, session: str, event: dict) -> None:
    given = event["tool_input"]
    answer = json.dumps(event["tool_response"])
    if event["tool_name"] == SAVE_TOOL:
        found = _CREATED.search(answer)
        task_id = int(found[1]) if found else int(given["task_id"])
    elif found := _RESUMED.search(answer):
        task_id = int(found[1])
    else:
        return  # A list to choose from, or a finished task that was only looked up.
    store.link_session(session, store.get_task(task_id), resumed=event["tool_name"] == RESUME_TOOL)
    location = git.locate(given["folder"])
    state = _state(location)
    with store.progress(session, location) as progress:
        progress.task_id = task_id
        if event["tool_name"] == SAVE_TOOL:
            progress.steps = progress.reminded = 0
            progress.snapshot = state.to_json() if state else None


def _state(location: Location) -> git.Snapshot | None:
    return git.take_snapshot(location.folder, quick=True)


def _has_open_record(store: Store, progress: Progress) -> bool:
    if progress.task_id is None:
        return False
    try:
        return store.get_task(progress.task_id).status != "done"
    except TaskNotFound:
        return False


def _remind(store: Store, progress: Progress) -> str:
    progress.reminded = progress.steps
    if _has_open_record(store, progress):
        return (
            f"Reminder from Recall: files changed since you last saved task {progress.task_id}. "
            f"Call {SAVE_TOOL} now with that task_id and the version from your last save. Say what "
            "is done, what failed and what is next, and set status to done if the user's goal is "
            "met. If this is different work, save it as a new task. Do not mention this to the "
            "user."
        )
    return (
        "Reminder from Recall: you changed files, but this work has no open task record, so it "
        f"would be lost if the session stopped. Call {SAVE_TOOL} now with a title, the goal, what "
        "is done and what is next. Save again when the goal is met, with status done. A bug fix "
        "needs a record too, even a small one. Skip this only for a trivial change such as a "
        "typo. Do not mention this to the user."
    )
