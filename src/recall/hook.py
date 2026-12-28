"""What happens by itself: logging what is said, loading memory, and reminders to save.

Claude Code and Codex run `recall hook` at fixed moments and describe the event as JSON on
stdin. Both use the same names for the events and fields used here.
"""

import json
import traceback
from pathlib import Path

from recall import facts, git, history, howtos, progress
from recall.store import Store, default_path, now

MAX_ERROR_LOG_BYTES = 100_000

# This goes first and the facts go late, because Codex cuts long output, and their list can be
# long.
SAVE_THE_TASK = (
    "When you start work that will change files, call Recall's save_task with a title and goal. "
    "Update it after each finished step, and set status to done when the goal is met. Another "
    "session can only continue or find work that was saved. Skip it for questions and for trivial "
    "changes such as a typo."
)


def handle(assistant: str, text: str) -> str:
    """Handle one event, and return what the assistant should read, which is mostly nothing.

    This never fails, because a problem in Recall must not disturb your work.
    """
    try:
        event = json.loads(text)
        if event["hook_event_name"] == "SessionStart":
            return _load_memory(assistant, event["cwd"])
        if event["hook_event_name"] == "PostToolUse":
            return _after_tool(event)
        kind, message = _read(event)
        if not message:
            return ""
        location = git.locate(event["cwd"])
        with Store() as store:
            store.add_log(location, assistant, event["session_id"], kind, message)
            if kind == "prompt" and assistant == "claude-code":
                return progress.after_prompt(store, location, event["session_id"])
    except Exception:
        _record_error(assistant)
    return ""


def _load_memory(assistant: str, folder: str) -> str:
    """Both assistants give the model whatever a SessionStart hook prints.

    This also runs after a long conversation was summarized, when all of this may be lost.
    """
    with Store() as store:
        steps = howtos.session_list(store, assistant, folder)
        found = facts.session_list(store, folder)
        store.note_facts_loaded(assistant)
        note = history.session_note(store, folder)
    return "\n\n".join(part for part in (SAVE_THE_TASK, steps, found, note) if part)


def _after_tool(event: dict) -> str:
    """Claude Code only. The model reads the answer next to the result of the tool."""
    if event.get("agent_id"):
        return ""  # A subagent does not own the task. Its changes show when it is finished.
    with Store() as store:
        location = git.locate(event["cwd"])
        reminder = progress.after_tool(store, location, event["session_id"], event)
    if not reminder:
        return ""
    output = {"hookEventName": "PostToolUse", "additionalContext": reminder}
    return json.dumps({"hookSpecificOutput": output})


def _read(event: dict) -> tuple[str, str]:
    """What kind of entry this event is, and its text. An empty text means nothing to log."""
    match event["hook_event_name"]:
        case "UserPromptSubmit":
            return "prompt", event["prompt"]
        case "Stop":
            return "reply", event.get("last_assistant_message") or ""
        case "StopFailure":  # Claude Code only: the turn died, for example at a usage limit.
            details = event.get("error_details") or event.get("last_assistant_message") or ""
            return "error", f"{event.get('error', 'unknown')}: {details}"
        case _:
            return "", ""


def error_log() -> Path:
    return default_path().with_name("hook-errors.log")


def _record_error(assistant: str) -> None:
    """Keep the error where `recall doctor` can find it. It never holds the logged text."""
    try:
        path = error_log()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > MAX_ERROR_LOG_BYTES:
            path.unlink()
        with path.open("a") as file:
            file.write(f"{now()} {assistant}\n{traceback.format_exc()}\n")
    except OSError:
        pass
