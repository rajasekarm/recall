"""Earlier versions of a task record: what each save changed, and going back to one.

Every save makes a new version, and the store keeps the one before. Going back copies an old
version into a new one, so the list only grows and an undo can be undone.
"""

import difflib
from datetime import datetime

from recall import git
from recall.handoff import LABELS, NOTES_LABEL, assistant_name, clean, record, same_notes
from recall.howtos import difference
from recall.store import RecallError, StaleTask, Store, Task

# How many versions an assistant gets at once. In the terminal you see all of them.
MAX_LISTED = 20
MAX_CHANGE_CHARACTERS = 160

_LABELS = {**LABELS, "status": "Status", "branch": "Branch"}


def look(store: Store, task_id: int, version: int | None = None) -> str:
    """What the task_versions tool answers."""
    if version is None:
        return clean(f"{NOTES_LABEL}\n\n{overview(store, task_id, MAX_LISTED)}")
    task = get(store, task_id, version)
    newest = store.get_task(task_id)
    parts = [NOTES_LABEL, record(task)]
    if task.version != newest.version:
        parts.append(f"This is an earlier version. The newest is version {newest.version}.")
    return clean("\n\n".join(parts))


def undo(store: Store, folder: str, task_id: int, version: int, back_to: int) -> str:
    """What the undo_task tool does and answers."""
    here = git.locate(folder).project
    old = store.get_task(task_id)
    if old.project != here:
        raise RecallError(f"Task {task_id} belongs to {old.project}, not to {here}.")
    try:
        new = store.undo_task(task_id, version, back_to)
    except StaleTask as stale:
        newest = stale.current
        raise RecallError(
            f"Nothing was changed. Task {task_id} is at version {newest.version}, saved by "
            f"{assistant_name(newest.assistant)}. Call task_versions to see what that save "
            "changed, and make sure that the user still wants to go back."
        ) from stale
    answer = [what_changed(old, new, back_to)]
    answer.append(
        f"To undo this, go back to version {version}. Use task_id {task_id} and version "
        f"{new.version} for the next update."
    )
    tell = "Tell the user what came back."
    if lost := _lines_only_in(old.failed, new.failed):
        tell = (
            "Tell the user two things. First, what came back. Second, that the undo also took "
            "these notes on failed attempts out of the record:\n"
            + "\n".join(lost)
            + "\nAsk if they are "
            "still true, and if so, add them again with save_task."
        )
    answer.append(tell)
    return clean("\n\n".join(answer))


def get(store: Store, task_id: int, version: int | None = None) -> Task:
    """One version of a task, or the newest."""
    task = store.get_task(task_id)
    if version in (None, task.version):
        return task
    for old in store.old_tasks(task_id):
        if old.version == version:
            return old
    raise RecallError(f"Recall has no version {version} of task {task_id}.")


def overview(store: Store, task_id: int, limit: int | None = None) -> str:
    """What each save changed, newest first."""
    task = store.get_task(task_id)
    older = store.old_tasks(task_id)
    everything = [task, *older]
    lines = [f"Task {task.id}: {task.title}"]
    for place, each in enumerate(everything[:limit]):
        before = everything[place + 1] if place + 1 < len(everything) else None
        if original := same_notes(each, [old for old in older if old.version < each.version]):
            when = _moment(before.replaced_at)
            lines.append(f"\nVersion {each.version}, {when}: went back to {original.version}")
        else:
            who, when = assistant_name(each.assistant), _moment(each.updated_at)
            lines.append(f"\nVersion {each.version}, {when}, saved by {who}")
        if before:
            lines += _changes(before, each) or ["  No text changed"]
        elif each.version == 1:
            lines.append("  The first version")
        else:
            lines.append("  The versions before this one were not kept by the older Recall")
    if limit and len(everything) > limit:
        lines.append(
            f"\n{len(everything) - limit} earlier versions are not listed. The oldest that can be "
            f"read is version {everything[-1].version}."
        )
    return "\n".join(lines)


def what_changed(old: Task, new: Task, back_to: int) -> str:
    """Tell what going back did. Lines with - are gone, and lines with + came back."""
    parts = [
        f"Task {new.id} says again what it said in version {back_to}. This is saved as version "
        f"{new.version}. Only the record changed, not the code."
    ]
    for name, label in _LABELS.items():
        before, after = getattr(old, name) or "", getattr(new, name) or ""
        if before != after:
            parts.append(f"{label}:\n{difference(before, after)}")
    if len(parts) == 1:
        parts.append("The text is the same as before.")
    return "\n\n".join(parts)


def _changes(before: Task, after: Task) -> list[str]:
    """One short line for each part that is different: what is new in it, or else what is gone."""
    lines = []
    for name, label in _LABELS.items():
        old, new = getattr(before, name) or "", getattr(after, name) or ""
        if old == new:
            continue
        text = " ".join(_lines_only_in(new, old)) or "removed: " + " ".join(
            _lines_only_in(old, new)
        )
        text = " ".join(text.split())
        if len(text) > MAX_CHANGE_CHARACTERS:
            text = text[:MAX_CHANGE_CHARACTERS].rstrip() + " [...]"
        lines.append(f"  {label}: {text}")
    return lines


def _lines_only_in(text: str, other: str) -> list[str]:
    lines = difflib.ndiff(other.splitlines(), text.splitlines())
    return [each[2:] for each in lines if each.startswith("+ ") and each[2:].strip()]


def _moment(saved: str) -> str:
    """The date and time on the user's own clock. A task is often saved many times in a day."""
    return datetime.fromisoformat(saved).astimezone().strftime("%Y-%m-%d %H:%M")
