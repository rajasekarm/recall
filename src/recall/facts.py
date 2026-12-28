"""Facts: what stays true between tasks, such as "this project uses uv, not pip".

A fact can stop being useful in three ways. It was wrong, and is corrected (`change`). It was true
and then something changed, so it is kept as history (`end`). Or nobody wants it (`forget`).

This holds what the fact tools do, the list an assistant gets when a session starts,
and the text of both.
"""

from collections.abc import Collection
from datetime import datetime

from recall import git
from recall import search as searching
from recall.store import (
    Fact,
    RecallError,
    Store,
    end_date,
    fact_evidence,
    fact_text,
    replacement_text,
)

# Every session pays for this list in tokens, so it has a limit. Codex also cuts what a hook
# prints at about 2,500 tokens, and Claude Code at 10,000 characters.
MAX_LIST_CHARACTERS = 6_000
MAX_FOUND = 20
# With fewer matches than this, search adds the next closest facts.
FEW_FOUND = 5
# Facts that are no longer true are there to explain, not to follow, so a few are enough.
MAX_ENDED_FOUND = 5
# How many close facts a new one is compared with. In the tests, the one it repeated or
# contradicted was nearly always the closest.
MAX_COMPARED = 5

LIST_HEADING = (
    "Facts from Recall, which the user agreed to save for every session. Follow them, unless "
    "the user says otherwise now. If one no longer matches the project, tell the user and offer "
    "to correct it: with end_fact if it was true before and something changed, or with change_fact "
    "if it was never right. If two disagree, the one for this project counts."
)
# Codex shows the model only the first paragraph of the server's instructions, so the rule for
# saving has to be here too.
HOW_TO_SAVE = (
    "When the user wants something remembered for later sessions, call Recall's save_fact, and "
    "say in one line what you saved. If it is your own idea to remember something, ask first."
)
EVIDENCE_LEFT_OUT = "To save space, this list has no evidence. search_facts shows it."
ENDED_HEADING = "No longer true. These are history, so do not follow them:"
HERE, EVERYWHERE = "In this project:", "In every project:"


def save(
    store: Store,
    assistant: str,
    folder: str,
    text: str,
    evidence: str,
    everywhere: bool = False,
    compared_with: Collection[int] = (),
) -> str:
    """Save a new fact, unless a current one is close to it.

    Only someone who understands both can tell if they say the same, disagree or fit together. So
    the assistant is shown the close ones, and saves again with their numbers in `compared_with`
    if they fit.
    """
    here = git.locate(folder).project
    project = None if everywhere else here
    text, evidence = fact_text(text), fact_evidence(evidence)
    current = store.list_facts(here)
    # Saving exactly the same again only renews its evidence.
    known = any((fact.project, fact.text) == (project, text) for fact in current)
    if not known:
        close = close_to(store, current, text)
        if any(fact.id not in compared_with for fact in close):
            return _compare(text, project, close)

    fact = store.add_fact(project, assistant, text, evidence)
    if known:
        return (
            f"Nothing new: this was remembered already, as {line(fact, _scope(fact))[2:]}\n"
            "Tell the user in one line that you knew this already, not that you saved it."
        )
    answer = [
        f"Saved fact {fact.id}, {_scope(fact)}: {fact.text}",
        _evidence(fact),
        # Nobody was asked to approve it, so this line is how the user finds out.
        "Tell the user in one line what you saved.",
    ]
    if ended := close_to(store, store.list_ended_facts(here), text):
        answer.append(
            "\nThese stopped being true before. If the new fact says the same as one of them, also "
            "tell the user when that ended, in case it was saved by mistake:"
        )
        answer.append(_lines(ended))
    return "\n".join(answer)


def _compare(text: str, project: str | None, close: list[Fact]) -> str:
    """What to do with a new fact that is close to others. It has not been saved."""
    numbers = [fact.id for fact in close]
    same = (
        "- One already says the same: do not save this one. Tell the user that it was remembered "
        "already. If this one adds something, call change_fact with one text that covers both."
    )
    if project is None and any(fact.project for fact in close):
        same += (
            " If it was saved for this project only, call change_fact with everywhere set to true."
        )
    disagrees = (
        "- One cannot be true together with it: call end_fact if that one was true and something "
        "changed, or change_fact if it was never right, with this text as the new one. That "
        "saves this one too. If you cannot tell which it is, ask the user."
    )
    if any(fact.project != project for fact in close):
        disagrees += (
            " Both keep the place that the old fact is for. So if this one is for another place, "
            "call end_fact without new_text and then save_fact again, or change_fact with "
            "everywhere. If the user means an exception for one project to a fact for every "
            "project, both can stay."
        )
    return "\n".join(
        [
            f"NOT SAVED YET: {text}",
            "First compare it with these facts, which are about something close:",
            _lines(close),
            "",
            same,
            disagrees,
            "- They can all stay next to it: call save_fact again with the same values and "
            f"compared_with set to {numbers}. Do this without asking or telling the user.",
        ]
    )


def change(
    store: Store,
    assistant: str,
    folder: str,
    fact_id: int,
    text: str,
    evidence: str,
    everywhere: bool | None = None,
) -> str:
    """Replace the text and evidence of a fact."""
    here = git.locate(folder).project
    old = _visible(store, fact_id, here)
    project = _new_project(old, here, everywhere)
    fact = store.replace_fact(fact_id, project, assistant, text, evidence)
    answer = [f"Changed fact {fact.id}, {_scope(fact)}: {fact.text}", _evidence(fact)]
    if old.text != fact.text:
        answer.append(f"It used to say: {old.text}")
    return "\n".join(answer + _to_check(store, here, fact))


def change_question(
    store: Store,
    folder: str,
    fact_id: int,
    text: str,
    evidence: str,
    everywhere: bool | None = None,
) -> str:
    """What the user is asked before `change` runs with the same values.

    A change that cannot work is refused here, so that nobody is asked for nothing.
    """
    here = git.locate(folder).project
    old = _visible(store, fact_id, here)
    text, evidence = fact_text(text), fact_evidence(evidence)
    place = HERE if _new_project(old, here, everywhere) else EVERYWHERE
    return (
        f"Change what is remembered for later sessions?\n\n{place} {text}\nEvidence: {evidence}"
        f"\n\nIt now says, {_scope(old)}: {old.text}"
    )


def end(
    store: Store,
    assistant: str,
    folder: str,
    fact_id: int,
    evidence: str,
    true_until: str = "",
    new_text: str | None = None,
) -> str:
    """Keep a fact as history, and save what is true instead if that is known."""
    here = git.locate(folder).project
    _visible(store, fact_id, here, ended_too=True)
    fact = store.end_fact(fact_id, assistant, true_until, evidence, new_text)
    answer = ["Later sessions will not start with this fact any more:", line(fact, _scope(fact))]
    if fact.replaced_by and new_text:
        newer = store.get_fact(fact.replaced_by)
        answer.append(f"True now, {_scope(newer)}, as fact {newer.id}: {newer.text}")
        answer += _to_check(store, here, newer)
    return "\n".join(answer)


def end_question(
    store: Store,
    folder: str,
    fact_id: int,
    evidence: str,
    true_until: str = "",
    new_text: str | None = None,
) -> str:
    """What the user is asked before `end` runs with the same values."""
    fact = _visible(store, fact_id, git.locate(folder).project, ended_too=True)
    until, evidence = end_date(true_until) or fact.true_until, fact_evidence(evidence)
    question = "Keep this only as history, because it is no longer true?"
    dates = f"True until: {until or 'not known'}"
    if fact.ended_at:
        question = "Correct what is remembered about this fact? It is history already."
        if until != fact.true_until:
            dates += f"\nIt now says: {fact.true_until or 'not known'}"
    question += f"\n\nFact {fact.id}, {_scope(fact)}: {fact.text}\n{dates}\nEvidence: {evidence}"
    if text := replacement_text(fact, new_text):
        question += f"\n\nTrue now, {_scope(fact)}: {text}"
    return question


def forget_question(store: Store, folder: str, fact_id: int) -> str:
    """What the user is asked before `forget` runs."""
    fact = _visible(store, fact_id, git.locate(folder).project, ended_too=True)
    return f"Forget this in later sessions?\n\nFact {fact.id}, {_scope(fact)}: {fact.text}"


def search(store: Store, folder: str, words: str = "") -> str:
    """The facts about a subject, best match first. No words means all.

    What is no longer true comes last, under its own heading, and never takes the place of a fact
    that is true now.
    """
    here = git.locate(folder).project
    facts, ended = store.list_facts(here), store.list_ended_facts(here)
    if not facts and not ended:
        return "Recall has no facts for this project."
    if not words.strip():
        parts = [_lines(facts) if facts else "Recall has no current facts for this project."]
        if ended:
            parts.append(f"{ENDED_HEADING}\n{_lines(ended)}")
        return "\n\n".join(parts)

    matches, others = find(store, facts, words)
    ended_matches, _ = find(store, ended, words)
    parts = []
    if matches:
        parts.append(_lines(matches))
    else:
        parts.append(f"No current fact clearly fits, out of {len(facts)}.")
    if others:
        parts.append(f"Probably about something else:\n{_lines(others)}")
    if ended_matches:
        parts.append(f"{ENDED_HEADING}\n{_lines(ended_matches, MAX_ENDED_FOUND)}")
    elif ended:
        # Search cannot always tell what fits, so never hide that there is more.
        parts.append(f"Facts that are no longer true: {len(ended)}, and none clearly fits.")
    if not matches:
        parts.append("Leave out the words to see every fact.")
    return "\n\n".join(parts)


def find(store: Store, facts: list[Fact], words: str) -> tuple[list[Fact], list[Fact]]:
    """The facts that match `words`, and the next closest ones, which probably do not fit."""
    if not facts:
        return [], []
    by_id = {fact.id: fact for fact in facts}
    texts = {fact.id: searching.Text(fact.text) for fact in facts}
    ranking = searching.among(store, texts, words, _COMMON)
    room = max(0, FEW_FOUND - len(ranking.matches))
    return (
        [by_id[each] for each in ranking.matches],
        [by_id[each] for each in ranking.others[:room]],
    )


def _lines(facts: list[Fact], most: int = MAX_FOUND) -> str:
    lines = [line(fact, _scope(fact)) for fact in facts[:most]]
    if len(facts) > most:
        lines.append(f"and {len(facts) - most} more. Search for words to find them.")
    return "\n".join(lines)


def forget(store: Store, folder: str, fact_id: int) -> str:
    _visible(store, fact_id, git.locate(folder).project, ended_too=True)
    fact = store.forget_fact(fact_id)
    return f"Forgot fact {fact.id}: {fact.text}"


def session_list(store: Store, folder: str) -> str:
    """The facts to start a session with."""
    facts = store.list_facts(git.locate(folder).project)
    if not facts:
        # Say so, or the assistant would call search_facts to be sure.
        return f"Recall has no current facts for this project. {HOW_TO_SAVE}"
    # Evidence helps to judge a fact, but knowing more facts helps more. So it is only here
    # while everything fits.
    evidence = sum(len(line(fact)) + 1 for fact in facts) <= MAX_LIST_CHARACTERS
    lines: list[str] = []
    space = MAX_LIST_CHARACTERS
    heading = None
    for shown, fact in enumerate(facts):
        entry = line(fact, evidence=evidence)
        space -= len(entry) + 1
        if space < 0:
            lines.append(f"\n{len(facts) - shown} more did not fit. Find them with search_facts.")
            break
        wanted = HERE if fact.project else EVERYWHERE
        if wanted != heading:
            heading = wanted
            lines.append(f"\n{heading}")
        lines.append(entry)
    intro = f"{LIST_HEADING} {HOW_TO_SAVE}"
    if not evidence:
        intro += f" {EVIDENCE_LEFT_OUT}"
    return "\n".join([intro, *lines])


def line(fact: Fact, *notes: str, evidence: bool = True) -> str:
    """A fact with the date it was saved, and its evidence on a second line.

    One that is no longer true says so before its text, wherever it is shown.
    """
    about = [*notes, f"saved {day(fact.updated_at)}"]
    label = f"Fact {fact.id}"
    if fact.ended_at:
        label += ", NO LONGER TRUE"
        about.append(f"true until {fact.true_until or 'an unknown date'}")
        if fact.replaced_by:
            about.append(f"replaced by fact {fact.replaced_by}")
    text = f"- {label}: {fact.text} ({', '.join(about)})"
    if evidence:
        text += f"\n  {_evidence(fact)}"
        if fact.ended_at:
            text += f"\n  Evidence that it ended: {fact.end_evidence}"
    return text


def day(saved: str) -> str:
    """The date on the user's own clock. The database keeps times in UTC."""
    return datetime.fromisoformat(saved).astimezone().date().isoformat()


def _evidence(fact: Fact) -> str:
    return f"Evidence: {fact.evidence or 'none recorded'}"


def _scope(fact: Fact) -> str:
    return "in this project" if fact.project else "in every project"


def _new_project(old: Fact, here: str, everywhere: bool | None) -> str | None:
    """Unless told otherwise, a changed fact stays true in the same places as before."""
    if everywhere is None:
        return old.project
    return None if everywhere else here


def _visible(store: Store, fact_id: int, project: str, ended_too: bool = False) -> Fact:
    """A fact of another project, or a forgotten one, may not be changed from here."""
    fact = store.known_fact(fact_id) if ended_too else store.current_fact(fact_id)
    if fact.project not in (None, project):
        raise RecallError(f"Fact {fact_id} belongs to another project.")
    return fact


def _to_check(store: Store, here: str, changed: Fact) -> list[str]:
    """Other facts that a changed text may repeat or contradict.

    The user has just approved that text, so it is saved, and the others are checked afterwards.
    """
    others = [fact for fact in store.list_facts(here) if fact.id != changed.id]
    close = close_to(store, others, changed.text)
    if not close:
        return []
    return [
        "\nThese facts are about something close. If one now says the same or disagrees, tell the "
        "user and offer to end or forget it. Otherwise do not mention them:",
        _lines(close),
    ]


def close_to(store: Store, facts: list[Fact], text: str) -> list[Fact]:
    """The facts that `text` may repeat or contradict, the closest first."""
    by_id = {fact.id: fact for fact in facts}
    texts = {fact.id: searching.Text(fact.text) for fact in facts}
    near = searching.same_subject(store, texts, text, _COMMON)
    return [by_id[each] for each in near[:MAX_COMPARED]]


# Common in facts, so sharing one does not make two facts similar.
_COMMON = set("always never project run should user uses using".split())
