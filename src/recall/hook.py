"""The work log: saving prompts and replies without the assistant having to remember.

Claude Code and Codex run `recall hook` at fixed moments and describe the event as JSON on
stdin. Both use the same names for the events and fields used here.
"""

import json
import traceback
from pathlib import Path

from recall import git
from recall.store import Store, default_path, now

MAX_ERROR_LOG_BYTES = 100_000


def handle(assistant: str, text: str) -> None:
    """Log one event. This never fails, because a broken log must not disturb your work."""
    try:
        event = json.loads(text)
        kind, message = _read(event)
        if not message:
            return
        location = git.locate(event["cwd"])
        with Store() as store:
            store.add_log(location, assistant, event["session_id"], kind, message)
    except Exception:
        _record_error(assistant)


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
