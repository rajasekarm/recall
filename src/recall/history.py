"""Searching earlier tasks: "how did we fix this before?" and "what did we already try?".

Task records are the history. There is no second copy to fill in: a record that was saved
during the work stays after it, and this finds it again.
"""

from recall import embedding, git, handoff
from recall import search as searching
from recall.store import Store, Task

MAX_FOUND = 5
MAX_FIELD_CHARACTERS = 500

# Turning a long record into a vector takes about 0.1 seconds. After an update there may be
# many to do, so one search does the newest and leaves the rest for the next.
MAX_EMBEDDED_AT_ONCE = 100


def search(store: Store, folder: str, query: str, everywhere: bool = False) -> str:
    """What the search_history tool answers."""
    project = None if everywhere else git.locate(folder).project
    matches, others = find(store, project, query)
    place = "any project" if everywhere else "this project"
    if not matches and not others:
        return f"Recall has no earlier tasks like this in {place}."
    parts = [handoff.NOTES_LABEL]
    if matches:
        parts.append(f"The closest earlier tasks in {place}, best first. Check that they fit.")
        parts += [_result(task, everywhere) for task in matches]
    else:
        parts.append(f"No earlier task in {place} clearly fits.")
    if others:
        parts.append(
            "Probably about something else, so ignore these unless a title fits:\n"
            + "\n".join(_title(task, everywhere) for task in others)
        )
    parts.append("To read one in full, call resume_task with its task_id.")
    return "\n\n".join(parts)


def find(store: Store, project: str | None, query: str) -> tuple[list[Task], list[Task]]:
    """The tasks that match `query`, and the next closest ones, which probably do not fit."""
    model = searching.model(store)
    _update_index(store, project, model)
    distances = {}
    if model and query.strip():
        distances = store.task_distances(project, model.name, model.embed(query))
    ranking = searching.rank(
        query,
        lambda words, every_word: store.match_tasks(project, words, every_word),
        distances,
        MAX_FOUND,
    )
    return (
        [store.get_task(task_id) for task_id in ranking.matches],
        [store.get_task(task_id) for task_id in ranking.others],
    )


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


def _title(task: Task, everywhere: bool) -> str:
    return handoff.summary(task) + (f" in {task.project}" if everywhere else "")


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
