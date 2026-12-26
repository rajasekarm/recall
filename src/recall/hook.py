"""What happens by itself: logging prompts and replies, and loading facts into new sessions.

Claude Code and Codex run `recall hook` at fixed moments and describe the event as JSON on
stdin. Both use the same names for the events and fields used here.
"""

import json
import traceback
from pathlib import Path

from recall import facts, git, history
from recall.store import Store, default_path, now

MAX_ERROR_LOG_BYTES = 100_000


def handle(assistant: str, text: str) -> str:
    """Handle one event, and return what the assistant should read, which is mostly nothing.

    This never fails, because a problem in Recall must not disturb your work.
    """
    try:
        event = json.loads(text)
        if event["hook_event_name"] == "SessionStart":
            return _load_facts(assistant, event["cwd"])
        kind, message = _read(event)
        if not message:
            return ""
        location = git.locate(event["cwd"])
        with Store() as store:
            store.add_log(location, assistant, event["session_id"], kind, message)
    except Exception:
        _record_error(assistant)
    return ""


def _load_facts(assistant: str, folder: str) -> str:
    """Both assistants give the model whatever a SessionStart hook prints.

    This also runs after a long conversation was summarized, when the facts may be lost.
    """
    with Store() as store:
        found = facts.session_list(store, folder)
        store.note_facts_loaded(assistant)
        note = history.session_note(store, folder)
    return f"{found}\n\n{note}" if note else found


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
