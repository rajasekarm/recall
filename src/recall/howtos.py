"""How-tos: the steps that worked, so that either assistant can repeat them.

This is procedural memory. A fact says what is true, a task record says what happened, and a
how-to says how to do something again, such as making a release. This holds what the four how-to
tools do, the list an assistant gets when a session starts, and the text of both.
"""

import difflib

from recall import git
from recall import search as searching
from recall.facts import EVERYWHERE, HERE, day
from recall.store import HOWTO_FIELDS, Howto, OldHowto, RecallError, Store, howto_values

# Every session pays for the list in tokens, so it only has names and when to use them.
MAX_LIST_CHARACTERS = 1_500
MAX_FOUND = 20
# How many are given in full when a search finds several.
MAX_IN_FULL = 2
# With fewer matches than this, search names the next closest ones.
FEW_FOUND = 5

LIST_HEADING = (
    "How-tos from Recall: steps that worked before, approved by the user. When the work fits one, "
    "read it with Recall's find_howtos and its howto_id before you start, and follow it."
)
# When to ask about steps that the assistant wants to save by itself. Claude Code writes its result
# after its last tool call. If that call is a question, you are asked before you know how the work
# went, and what it writes afterwards is mostly about your answer. So it offers in its result, and
# only asks once you want it. Codex writes the result first, so it can ask in the same turn.
WHEN_TO_ASK = {
    "claude-code": (
        "do not call it in the turn that did the work. End your full result with one line that "
        "offers it, and call it when the user says yes."
    ),
    "codex": (
        "do it last: save the task as done and write your result to the user first, then call it "
        "in the same turn. That asks the user to approve it, so do not ask before."
    ),
}


def how_to_save(assistant: str) -> str:
    return (
        "When the user asks you to remember how something is done, call Recall's save_howto with "
        "the steps that worked. It is also worth it after work that comes back, such as "
        f"a release. Then {WHEN_TO_ASK[assistant]} Skip it for one-off work, which "
        "most tasks are."
    )


# Given with the steps. A how-to is carried out, so an old one can do more harm than an old fact.
BEFORE_USE = (
    "The user approved these steps to be remembered, not to be run without asking. Before a step "
    "that cannot be undone or that other people will see, ask as you would without a how-to. "
    "The project may have changed since, so check that each step still fits. If one failed or was "
    "missing, finish the work with what does work. The how-to can be corrected after that."
)


def offer(assistant: str) -> str:
    """Given when a task is marked as done, because that is when the steps are known to work."""
    return (
        "Did this work follow steps that the user will repeat, such as a release or adding one "
        "more of something? Then they are worth a how-to: save_howto with the steps that worked, "
        "and what failed as pitfalls. If you followed a how-to and it was not quite right, use "
        f"change_howto. For either one, {WHEN_TO_ASK[assistant]} Skip this if a saved how-to, a "
        "script or a document already covers it, and for one-off work, which most tasks are."
    )


_LABELS = {
    "name": "Name",
    "when_to_use": "Use when",
    "steps": "Steps",
    "how_to_check": "How to check it worked",
    "pitfalls": "Pitfalls",
    "evidence": "Evidence",
}
# Common in how-tos, so sharing one does not make two of them similar.
_COMMON = set("add make new project run steps user uses using".split())


def save(store: Store, assistant: str, folder: str, everywhere: bool, **values: str) -> str:
    """Save a new how-to."""
    here = git.locate(folder).project
    known = store.list_howtos(here)
    howto = store.add_howto(None if everywhere else here, assistant, **values)
    answer = [f"Saved how-to {howto.id}, {_scope(howto)}: {howto.name}"]
    if assistant == "claude-code":
        # For when the user had already asked for it along with the work. See WHEN_TO_ASK.
        answer.append(
            "If you have not written your full result to the user yet, do that now, with the files "
            "you changed and the choices you made. They have only seen the short one."
        )
    texts = {each.id: searching.Text(_subject(each)) for each in known}
    similar = searching.sharing_a_word(texts, _subject(howto), _COMMON)[:3]
    if similar:
        answer.append(
            "\nThese how-tos are about similar things. If the new one replaces one of them, tell "
            "the user and offer to forget it:"
        )
        answer += [line(each) for each in known if each.id in similar]
    return "\n".join(answer)


def save_question(store: Store, folder: str, result: str, everywhere: bool, **values: str) -> str:
    """What the user is asked before `save` runs with the same values.

    A how-to that cannot be saved is refused here, so that nobody is asked for nothing.
    """
    values = howto_values(values)
    store.require_free_name(values["name"], None if everywhere else git.locate(folder).project)
    place = EVERYWHERE if everywhere else HERE
    return (
        f"Finished: {' '.join(result.split())}\n\n"
        f"Remember how to do this in later sessions?\n\n{place} {_body(values)}"
    )


def change(
    store: Store,
    assistant: str,
    folder: str,
    howto_id: int,
    everywhere: bool | None = None,
    **values: str | None,
) -> str:
    """Replace the given fields of a how-to."""
    old, project, changed = _planned(store, folder, howto_id, everywhere, values)
    howto = store.replace_howto(howto_id, project, assistant, **changed)
    return (
        f"Changed how-to {howto.id}, {_scope(howto)}, now version {howto.version}: {howto.name}\n"
        f"Changed: {_changed_labels(old, howto)}. The earlier text is kept."
    )


def change_question(
    store: Store,
    folder: str,
    howto_id: int,
    everywhere: bool | None = None,
    **values: str | None,
) -> str:
    """What the user is asked before `change` runs: only what will be different."""
    old, project, changed = _planned(store, folder, howto_id, everywhere, values)
    if "name" in changed or project != old.project:
        store.require_free_name(changed.get("name", old.name), project, except_id=howto_id)
    parts = [f"Change how-to {old.id}, {_scope(old)}: {old.name}?"]
    if project != old.project:
        parts.append(f"It will be used {'in this project only' if project else 'in every project'}")
    for name, text in changed.items():
        before = getattr(old, name)
        if text != before:
            parts.append(f"{_LABELS[name]}:\n{difference(before, text)}")
    return "\n\n".join(parts)


def forget(store: Store, folder: str, howto_id: int) -> str:
    _visible(store, howto_id, git.locate(folder).project)
    howto = store.forget_howto(howto_id)
    return f"Forgot how-to {howto.id}: {howto.name}"


def forget_question(store: Store, folder: str, howto_id: int) -> str:
    howto = _visible(store, howto_id, git.locate(folder).project)
    return f"Forget this in later sessions?\n\n{line(howto)}"


def find(store: Store, folder: str, howto_id: int | None = None, words: str = "") -> str:
    """One how-to in full, the ones about a subject, or the names of all of them."""
    here = git.locate(folder).project
    if howto_id is not None:
        howto = _visible(store, howto_id, here)
        return f"{BEFORE_USE}\n\n{record(howto)}"
    known = store.list_howtos(here)
    if not known:
        return "Recall has no how-tos for this project."
    if not words.strip():
        return "To read one, call find_howtos with its howto_id.\n" + _lines(known)
    matches, others = search(store, known, words)
    parts = []
    if matches:
        parts += [BEFORE_USE, *map(record, matches[:MAX_IN_FULL])]
        if more := matches[MAX_IN_FULL:]:
            parts.append(f"These fit too. Read one with its howto_id:\n{_lines(more)}")
    else:
        parts.append(f"No saved how-to clearly fits, out of {len(known)}.")
    if others:
        parts.append(
            "Probably about something else. If one fits after all, read it with its howto_id:\n"
            + _lines(others)
        )
    return "\n\n".join(parts)


def search(store: Store, howtos: list[Howto], words: str) -> tuple[list[Howto], list[Howto]]:
    """The how-tos that match `words`, and the next closest ones, which probably do not fit."""
    by_id = {howto.id: howto for howto in howtos}
    texts = {
        howto.id: searching.Text(_subject(howto), f"{howto.steps}\n{howto.pitfalls}")
        for howto in howtos
    }
    ranking = searching.among(store, texts, words, _COMMON)
    room = max(0, FEW_FOUND - len(ranking.matches))
    return (
        [by_id[each] for each in ranking.matches],
        [by_id[each] for each in ranking.others[:room]],
    )


def session_list(store: Store, assistant: str, folder: str) -> str:
    """The names to start a session with."""
    howtos = store.list_howtos(git.locate(folder).project)
    if not howtos:
        return how_to_save(assistant)
    # Knowing that a how-to exists matters more than knowing exactly when to use it.
    full = sum(len(line(howto)) + 1 for howto in howtos) <= MAX_LIST_CHARACTERS
    lines = [f"{LIST_HEADING} {how_to_save(assistant)}"]
    space = MAX_LIST_CHARACTERS
    for shown, howto in enumerate(howtos):
        entry = line(howto, full=full)
        space -= len(entry) + 1
        if space < 0:
            lines.append(f"{len(howtos) - shown} more did not fit. find_howtos lists them.")
            break
        lines.append(entry)
    return "\n".join(lines)


def line(howto: Howto, *notes: str, full: bool = True) -> str:
    text = f"- How-to {howto.id}: {howto.name}"
    if full:
        text += f". Use when: {howto.when_to_use}"
    return text + (f" ({', '.join(notes)})" if notes else "")


def record(howto: Howto | OldHowto) -> str:
    """Everything that a how-to says."""
    values = {name: getattr(howto, name) for name in HOWTO_FIELDS}
    if isinstance(howto, OldHowto):
        return _body(values)
    about = f"{_scope(howto)}, saved {day(howto.updated_at)}, version {howto.version}"
    return f"How-to {howto.id} ({about}): {_body(values)}"


def _body(values: dict[str, str]) -> str:
    """The name, then each other field under its label."""
    parts = [values["name"], f"{_LABELS['when_to_use']}: {values['when_to_use']}"]
    for name in ("steps", "how_to_check", "pitfalls"):
        if values.get(name):
            parts.append(f"\n{_LABELS[name]}:\n{values[name]}")
    parts.append(f"\n{_LABELS['evidence']}: {values['evidence']}")
    return "\n".join(parts)


def difference(before: str, after: str) -> str:
    """Both texts as one, with - before a line that goes and + before one that comes."""
    lines = difflib.ndiff(before.splitlines(), after.splitlines())
    return "\n".join(each for each in lines if not each.startswith("?"))


def _planned(
    store: Store,
    folder: str,
    howto_id: int,
    everywhere: bool | None,
    values: dict[str, str | None],
) -> tuple[Howto, str | None, dict[str, str]]:
    """The how-to as it is, and the place and the fields that it will get."""
    here = git.locate(folder).project
    old = _visible(store, howto_id, here)
    project = old.project
    if everywhere is not None:
        project = None if everywhere else here
    changed = howto_values({name: text for name, text in values.items() if text is not None})
    if project == old.project and all(
        text == getattr(old, name) for name, text in changed.items() if name != "evidence"
    ):
        raise RecallError(f"How-to {howto_id} already says this, so there is nothing to change.")
    return old, project, changed


def _changed_labels(old: Howto, new: Howto) -> str:
    labels = [
        label.lower() for name, label in _LABELS.items() if getattr(old, name) != getattr(new, name)
    ]
    if old.project != new.project:
        labels.append("where it is used")
    return ", ".join(labels)


def _subject(howto: Howto) -> str:
    return f"{howto.name}\n{howto.when_to_use}"


def _lines(howtos: list[Howto]) -> str:
    lines = [line(howto) for howto in howtos[:MAX_FOUND]]
    if len(howtos) > MAX_FOUND:
        lines.append(f"and {len(howtos) - MAX_FOUND} more. Search for words to find them.")
    return "\n".join(lines)


def _scope(howto: Howto) -> str:
    return "in this project" if howto.project else "in every project"


def _visible(store: Store, howto_id: int, project: str) -> Howto:
    """A how-to of another project, or a forgotten one, may not be used from here."""
    howto = store.current_howto(howto_id)
    if howto.project not in (None, project):
        raise RecallError(f"How-to {howto_id} belongs to another project.")
    return howto
