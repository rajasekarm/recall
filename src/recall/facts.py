"""Facts: what stays true between tasks, such as "this project uses uv, not pip".

This holds what the three fact tools do, the list an assistant gets when a session starts,
and the text of both.
"""

from datetime import datetime

from recall import git
from recall import search as searching
from recall.store import Fact, RecallError, Store, fact_evidence, fact_text

# Every session pays for this list in tokens, so it has a limit. Codex also cuts what a hook
# prints at about 2,500 tokens, and Claude Code at 10,000 characters.
MAX_LIST_CHARACTERS = 6_000
MAX_FOUND = 20
# With fewer matches than this, search adds the next closest facts.
FEW_FOUND = 5

LIST_HEADING = (
    "Facts from Recall, which the user agreed to save for every session. Follow them, unless "
    "the user says otherwise now. If one no longer matches the project, tell the user and offer "
    "to correct it with change_fact."
)
# Codex shows the model only the first paragraph of the server's instructions, so the rule for
# saving has to be here too.
HOW_TO_SAVE = (
    "When the user wants something remembered for later sessions, call Recall's save_fact, and "
    "say in one line what you saved. If it is your own idea to remember something, ask first."
)
EVIDENCE_LEFT_OUT = "To save space, this list has no evidence. search_facts shows it."
HERE, EVERYWHERE = "In this project:", "In every project:"


def save(
    store: Store, assistant: str, folder: str, text: str, evidence: str, everywhere: bool = False
) -> str:
    """Save a new fact."""
    here = git.locate(folder).project
    related = _similar(store.list_facts(here), text)
    fact = store.add_fact(None if everywhere else here, assistant, text, evidence)
    answer = [
        f"Saved fact {fact.id}, {_scope(fact)}: {fact.text}",
        _evidence(fact),
        # Nobody was asked to approve it, so this line is how the user finds out.
        "Tell the user in one line what you saved.",
    ]
    related = [other for other in related if other.id != fact.id][:3]
    if related:
        answer.append(
            "\nThese facts are about similar things. If one of them is no longer true, tell "
            "the user and offer to forget it:"
        )
        answer += map(line, related)
    return "\n".join(answer)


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
    return "\n".join(answer)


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


def forget_question(store: Store, folder: str, fact_id: int) -> str:
    """What the user is asked before `forget` runs."""
    fact = _visible(store, fact_id, git.locate(folder).project)
    return f"Forget this in later sessions?\n\nFact {fact.id}, {_scope(fact)}: {fact.text}"


def search(store: Store, folder: str, words: str = "") -> str:
    """The facts about a subject, best match first. No words means all."""
    facts = store.list_facts(git.locate(folder).project)
    if not facts:
        return "Recall has no facts for this project."
    if not words.strip():
        return _lines(facts)
    matches, others = find(store, facts, words)
    parts = []
    if matches:
        parts.append(_lines(matches))
    else:
        parts.append(f"No saved fact clearly fits, out of {len(facts)}.")
    if others:
        parts.append(f"Probably about something else:\n{_lines(others)}")
    if not matches:
        parts.append("Leave out the words to see every fact.")
    return "\n\n".join(parts)


def find(store: Store, facts: list[Fact], words: str) -> tuple[list[Fact], list[Fact]]:
    """The facts that match `words`, and the next closest ones, which probably do not fit."""
    by_id = {fact.id: fact for fact in facts}
    texts = {fact.id: searching.Text(fact.text) for fact in facts}
    ranking = searching.among(store, texts, words, _COMMON)
    room = max(0, FEW_FOUND - len(ranking.matches))
    return (
        [by_id[each] for each in ranking.matches],
        [by_id[each] for each in ranking.others[:room]],
    )


def _lines(facts: list[Fact]) -> str:
    lines = [line(fact, _scope(fact)) for fact in facts[:MAX_FOUND]]
    if len(facts) > MAX_FOUND:
        lines.append(f"and {len(facts) - MAX_FOUND} more. Search for words to find them.")
    return "\n".join(lines)


def forget(store: Store, folder: str, fact_id: int) -> str:
    _visible(store, fact_id, git.locate(folder).project)
    fact = store.forget_fact(fact_id)
    return f"Forgot fact {fact.id}: {fact.text}"


def session_list(store: Store, folder: str) -> str:
    """The facts to start a session with."""
    facts = store.list_facts(git.locate(folder).project)
    if not facts:
        # Say so, or the assistant would call search_facts to be sure.
        return f"Recall has no facts for this project yet. {HOW_TO_SAVE}"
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
    """A fact with the date it was saved, and its evidence on a second line."""
    about = ", ".join([*notes, f"saved {day(fact.updated_at)}"])
    text = f"- Fact {fact.id}: {fact.text} ({about})"
    return f"{text}\n  {_evidence(fact)}" if evidence else text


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


def _visible(store: Store, fact_id: int, project: str) -> Fact:
    """A fact of another project, or a forgotten one, may not be changed from here."""
    fact = store.current_fact(fact_id)
    if fact.project not in (None, project):
        raise RecallError(f"Fact {fact_id} belongs to another project.")
    return fact


def _similar(facts: list[Fact], text: str) -> list[Fact]:
    """Facts that share a word with `text`, the best first. Saving never waits for the model."""
    by_id = {fact.id: fact for fact in facts}
    texts = {fact.id: searching.Text(fact.text) for fact in facts}
    return [by_id[each] for each in searching.sharing_a_word(texts, text, _COMMON)]


# Common in facts, so sharing one does not make two facts similar.
_COMMON = set("always never project run should user uses using".split())
