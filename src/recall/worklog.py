"""Which part of the work log belongs to which task.

The log only knows who said something, when, and on which branch. Several sessions can use one
branch, so Recall also notes when a session saved or resumed a task, and works out the rest here.
"""

from collections import defaultdict
from dataclasses import dataclass

from recall.store import LogEntry, SessionLink, Store, Task


@dataclass(frozen=True)
class TaskLog:
    """The log of a branch as seen from one task.

    `own` is about the task. `perhaps` was said after its last save by a session that worked on
    it, but had moved on to another task, and never said so if it came back. `other` was said after
    the last save by sessions without any task, so it could be work that stopped before a save.
    """

    own: list[LogEntry]
    perhaps: list[LogEntry]
    other: list[LogEntry]


@dataclass(frozen=True)
class _Subject:
    """The ids of the tasks that a turn is about, and of those it could be about instead."""

    tasks: set[int]
    perhaps: set[int]


def about_task(store: Store, assistant: str, task: Task, since: str) -> TaskLog:
    """`since` only limits what is about the task. The rest is always from after its last save."""
    log = store.list_log(task.project)
    links = store.session_links(task.project)
    if not _last_save_is_linked(task, links) and (missing := _missing_link(task, links, log)):
        links.append(missing)
    subjects = _subjects(log, links)
    entries = _on_branch(log, assistant, task.branch)
    own = [entry for entry in entries if task.id in subjects[entry.id].tasks]
    perhaps = [entry for entry in entries if task.id in subjects[entry.id].perhaps]
    other = [entry for entry in entries if not subjects[entry.id].tasks]
    if not _last_save_is_linked(task, links):
        # The save came from an older Recall, or from a session that could not be told. What
        # that session said is among the other chat, and losing it would be worse than noise.
        own = sorted(own + other, key=lambda entry: entry.id)
        other = []
    return TaskLog(
        _after(own, since), _after(perhaps, task.updated_at), _after(other, task.updated_at)
    )


def without_open_task(
    store: Store, assistant: str, project: str, branch: str | None, since: str
) -> list[LogEntry]:
    """What was said on a branch after `since`, except about tasks that are finished."""
    log = store.list_log(project)
    subjects = _subjects(log, store.session_links(project))
    unfinished = {task.id for task in store.list_tasks(project)}
    entries = _on_branch(log, assistant, branch)
    kept = []
    for entry in entries:
        tasks = subjects[entry.id].tasks
        if not tasks or tasks & unfinished:
            kept.append(entry)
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


def _missing_link(task: Task, links: list[SessionLink], log: list[LogEntry]) -> SessionLink | None:
    """The link of the last save, if it is clear which session made it.

    In Claude Code a hook adds the link just after the save, so a session that is killed in
    between leaves none. Saving again takes the version from an earlier save or a resume, so it was
    the last session that did either, unless that was in the other assistant.
    """
    before = [
        link.session
        for link in links
        if link.task_id == task.id and link.created_at <= task.updated_at
    ]
    assistants = {entry.session: entry.assistant for entry in log}
    if not before or assistants.get(before[-1]) != task.assistant:
        return None
    return SessionLink(before[-1], task.id, "saved", task.updated_at)


def _subjects(log: list[LogEntry], links: list[SessionLink]) -> dict[int, _Subject]:
    """What each log entry of a project is about, by the id of the entry.

    A turn is a prompt and what follows until the next one. It is about every task that was saved
    or resumed in it. If there was none, it probably goes on with the latest unfinished task of
    its session.
    """
    sessions: dict[str, list[LogEntry | SessionLink]] = defaultdict(list)
    for event in sorted([*log, *links], key=lambda event: event.created_at):
        sessions[event.session].append(event)

    found: dict[int, _Subject] = {}
    for events in sessions.values():
        unfinished: list[int] = []  # The latest one is last.
        for turn in _turns(events):
            touched = {event.task_id for event in turn if isinstance(event, SessionLink)}
            if touched:
                subject = _Subject(touched, set())
            else:
                subject = _Subject(set(unfinished[-1:]), set(unfinished[:-1]))
            for event in turn:
                if isinstance(event, LogEntry):
                    found[event.id] = subject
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
