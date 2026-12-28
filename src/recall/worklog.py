"""Which part of the work log belongs to which task.

The log only knows who said something, when, and on which branch. Several sessions can use one
branch, so Recall also notes when a session saved or resumed a task, and works out the rest here.
"""

from collections import defaultdict

from recall.store import LogEntry, SessionLink, Store, Task


def about_task(
    store: Store, assistant: str, task: Task, since: str
) -> tuple[list[LogEntry], list[LogEntry]]:
    """What was said about a task after `since`, and what may or may not be about it.

    The second list is what sessions without any task said after the last save. It is on the
    same branch, so it could be the same work by a session that stopped before it said so.
    """
    links = store.session_links(task.project)
    log = store.list_log(task.project)
    tasks = _tasks_by_entry(log, links)
    entries = _on_branch(log, assistant, task.branch)
    own = [entry for entry in entries if task.id in tasks[entry.id]]
    unclear = [entry for entry in entries if not tasks[entry.id]]
    if not _last_save_is_linked(task, links):
        # The save came from an older Recall, or from a session that could not be told. What
        # that session said is among the unclear ones, and losing it would be worse than noise.
        own = sorted(own + unclear, key=lambda entry: entry.id)
        unclear = []
    return _after(own, since), _after(unclear, task.updated_at)


def without_open_task(
    store: Store, assistant: str, project: str, branch: str | None, since: str
) -> list[LogEntry]:
    """What was said on a branch after `since`, except about tasks that are finished."""
    log = store.list_log(project)
    tasks = _tasks_by_entry(log, store.session_links(project))
    unfinished = {task.id for task in store.list_tasks(project)}
    entries = _on_branch(log, assistant, branch)
    kept = [each for each in entries if not tasks[each.id] or tasks[each.id] & unfinished]
    return _after(kept, since)


def _on_branch(log: list[LogEntry], assistant: str, branch: str | None) -> list[LogEntry]:
    """The log without the prompt being answered right now, such as "continue the work"."""
    entries = [entry for entry in log if entry.branch == branch]
    if entries and entries[-1].kind == "prompt" and entries[-1].assistant == assistant:
        entries.pop()
    return entries


def _after(entries: list[LogEntry], since: str) -> list[LogEntry]:
    return [entry for entry in entries if entry.created_at > since]


def _last_save_is_linked(task: Task, links: list[SessionLink]) -> bool:
    return any(
        link.task_id == task.id and link.kind != "resumed" and link.created_at >= task.updated_at
        for link in links
    )


def _tasks_by_entry(log: list[LogEntry], links: list[SessionLink]) -> dict[int, set[int]]:
    """The ids of the tasks that each log entry of a project is about, by the id of the entry.

    A turn is a prompt and what follows until the next one. It is about every task that was saved
    or resumed in it. If there was none, it goes on with the latest unfinished task of its session.
    """
    sessions: dict[str, list[LogEntry | SessionLink]] = defaultdict(list)
    for event in sorted([*log, *links], key=lambda event: event.created_at):
        sessions[event.session].append(event)

    found: dict[int, set[int]] = {}
    for events in sessions.values():
        unfinished: list[int] = []  # The latest one is last.
        for turn in _turns(events):
            touched = {event.task_id for event in turn if isinstance(event, SessionLink)}
            about = touched or set(unfinished[-1:])
            for event in turn:
                if isinstance(event, LogEntry):
                    found[event.id] = about
                    continue
                if event.task_id in unfinished:
                    unfinished.remove(event.task_id)
                if event.kind != "finished":
                    unfinished.append(event.task_id)
    return found


def _turns(events: list[LogEntry | SessionLink]) -> list[list[LogEntry | SessionLink]]:
    turns: list[list[LogEntry | SessionLink]] = [[]]
    for event in events:
        if isinstance(event, LogEntry) and event.kind == "prompt":
            turns.append([])
        turns[-1].append(event)
    return turns
