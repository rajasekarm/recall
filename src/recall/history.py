"""Searching earlier tasks: "how did we fix this before?" and "what did we already try?".

Task records are the history. There is no second copy to fill in: a record that was saved
during the work stays after it, and this finds it again.
"""

import re

from recall import embedding, git, handoff
from recall.store import RecallError, Store, Task

MAX_FOUND = 5
MAX_FIELD_CHARACTERS = 500

# Turning a long record into a vector takes about 0.1 seconds. After an update there may be
# many to do, so one search does the newest and leaves the rest for the next.
MAX_EMBEDDED_AT_ONCE = 100

# A word that looks like a name from code: SQLITE_BUSY, store.py, ERR-42, useEffect, S3.
_NAME = re.compile(r"[\w./:-]*(?:\w[_./:-]\w|\d|[a-z][A-Z]|[A-Z]{2})[\w./:-]*")

# Words that say nothing about the subject.
_COMMON = set(
    "a about all an and any are as at be before by can did do does for from get had has have "
    "how i if in into is it its me my no not of off on only or our out so that the their them "
    "then there this to too up us use used was we were what when where which who why will "
    "with without you your".split()
)


def search(store: Store, folder: str, query: str, everywhere: bool = False) -> str:
    """What the search_history tool answers."""
    project = None if everywhere else git.locate(folder).project
    found = find(store, project, query)
    place = "any project" if everywhere else "this project"
    if not found:
        return f"Recall has no earlier tasks like this in {place}."
    heading = (
        f"The closest earlier tasks in {place}, best first. The last ones may have nothing to do "
        "with it. To read one in full, call resume_task with its task_id."
    )
    parts = [handoff.NOTES_LABEL, heading, *(_result(task, everywhere) for task in found)]
    return "\n\n".join(parts)


def find(store: Store, project: str | None, query: str) -> list[Task]:
    """The tasks closest to `query`: exact matches first, then the closest in meaning.

    Vectors are good at meaning and bad at names: to them, ERR_4012 and ERR_4021 are nearly
    the same. So a task with the exact name you asked for always goes first.
    """
    if not query.strip():
        raise RecallError("Say what to search for.")
    model = _model(store)
    _update_index(store, project, model)

    words = [word for word in re.findall(r"\w+", query) if word.casefold() not in _COMMON]
    some = store.match_tasks(project, words, every_word=False)
    exact = set(store.match_tasks(project, words, every_word=True))
    for name in _NAME.findall(query):
        exact |= set(store.match_tasks(project, [name], every_word=True))
    distances = store.task_distances(project, model.name, model.embed(query)) if model else {}

    place = {task_id: number for number, task_id in enumerate(some)}
    far = float("inf")
    ranked = sorted(
        distances.keys() | exact | place.keys(),
        # A task without a vector comes after the others, in the order of the word search.
        key=lambda each: (each not in exact, distances.get(each, far), place.get(each, far)),
    )
    return [store.get_task(task_id) for task_id in ranked[:MAX_FOUND]]


def session_note(store: Store, folder: str) -> str:
    """Tell a new session that there is something to search, or nothing if there is not."""
    tasks = store.list_tasks(project=git.locate(folder).project, include_done=True)
    finished = sum(task.status == "done" for task in tasks)
    if not finished:
        return ""
    return (
        f"Recall also has a history of this project, with {finished} finished "
        f"{'task' if finished == 1 else 'tasks'}. Before you start on a task or look for the "
        "cause of a problem, call search_history to see what was done or tried before."
    )


def _model(store: Store) -> embedding.Embedder | None:
    """The model, or None if this machine can only search by words. `recall doctor` says why."""
    try:
        store.load_vector_functions()
        return embedding.load()
    except Exception:
        return None


def _update_index(store: Store, project: str | None, model: embedding.Embedder | None) -> None:
    """Index what was saved since the last search.

    Doing this here and not when a task is saved keeps saving fast, and no problem with the
    model can stop a save. It also makes new vectors by itself when the model changes.
    """
    left = MAX_EMBEDDED_AT_ONCE
    for task in store.tasks_to_index(project, model.name if model else None):
        fields = (task.title, task.goal, task.failed, task.done)
        meaning = "\n".join(text for text in fields if text.strip())
        words = "\n".join([meaning, task.next, task.how_to_test, task.branch or ""])
        if model and left:
            store.index_task(task, words, model.name, model.embed(meaning))
            left -= 1
        else:
            store.index_task(task, words)


def _result(task: Task, everywhere: bool) -> str:
    lines = [handoff.summary(task).removeprefix("- ")]
    if everywhere:
        lines.append(f"Project: {task.project}")
    for label, text in [
        ("Goal", task.goal),
        ("Done", task.done),
        ("Tried and failed", task.failed),
    ]:
        text = text.strip()
        if len(text) > MAX_FIELD_CHARACTERS:
            text = text[:MAX_FIELD_CHARACTERS].rstrip() + " [...]"
        if text:
            lines.append(f"{label}: {text}")
    return "\n".join(lines)
