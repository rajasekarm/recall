"""How a search is ranked, for all kinds of memory: exact matches first, then meaning."""

import math
import re
import sqlite3
from collections.abc import Callable, Iterable
from contextlib import closing
from dataclasses import dataclass
from functools import cache

from recall import embedding
from recall.store import RecallError, Store, word_query

# How much a shared word counts next to meaning. Something with all the words of the question, or
# all the rare ones, comes this much closer. More than this helps with chats and articles
# (evals/public.py), but puts the right task or fact first less often (evals/search.py).
SHARED_WORDS = 0.10
# Up to this distance, less what shared words take off, something is called a match. No distance
# separates right from wrong: a question in other words can be as far from its answer as from
# something unrelated. So what is further away is never left out, only shown as unlikely.
# Measured by evals/search.py, and only right for this model.
CLOSE = 0.22
# Up to this distance, two facts are about the same thing. They may say the same, disagree or fit
# together, and distance cannot tell which. Measured by evals/saves.py.
SAME_SUBJECT = 0.20

# A word that looks like a name from code: SQLITE_BUSY, store.py, ERR-42, useEffect, S3.
_NAME = re.compile(r"[\w./:-]*(?:\w[_./:-]\w|\d|[a-z][A-Z]|[A-Z]{2})[\w./:-]*")

# Words that say nothing about the subject.
_COMMON = set(
    "a about all an and any are as at be before by can did do does for from get had has have "
    "how i if in into is it its me my no not of off on only or our out so that the their them "
    "then there this to too up us use used was we were what when where which who why will "
    "with without you your".split()
)


@dataclass(frozen=True)
class Ranking:
    """Ids, the best first. `matches` seem to be about the subject, and `others` do not."""

    matches: list[int]
    others: list[int]


@dataclass(frozen=True)
class Text:
    """What to search in. `more` is only compared by its words, not by its meaning."""

    meaning: str
    more: str = ""


def model(store: Store) -> embedding.Embedder | None:
    """The model, or None if this machine can only search by words. `recall doctor` says why."""
    try:
        store.load_vector_functions()
        return embedding.load()
    except Exception:
        return None


def words(text: str, common: Iterable[str] = ()) -> list[str]:
    """The words that say something about the subject."""
    return [
        word
        for word in re.findall(r"\w+", text)
        if word.casefold() not in _COMMON and word.casefold() not in common
    ]


def rank(
    query: str,
    match: Callable[[list[str], bool], list[int]],
    distances: dict[int, float],
    limit: int,
    common: Iterable[str] = (),
) -> Ranking:
    """Order what a word search and the model found.

    `match(words, every_word)` gives the ids that contain the words, and `distances` is how far
    each id is from the query. Without the model it is empty, and then any shared word counts.

    Vectors are good at meaning and bad at names: to them, ERR_4012 and ERR_4021 are nearly
    the same. So something with the exact name you asked for always goes first. They also find
    many short texts alike, so the rest goes by meaning and shared words together.
    """
    if not query.strip():
        raise RecallError("Say what to search for.")
    subject = words(query, common)
    some = match(subject, False)
    shared = _shared(subject, match, len(distances))
    score = {each: distances[each] - SHARED_WORDS * shared.get(each, 0) for each in distances}
    exact = set(match(subject, True))
    for name in _NAME.findall(query):
        exact |= set(match([name], True))

    place = {each: number for number, each in enumerate(some)}
    far = float("inf")
    ranked = sorted(
        distances.keys() | exact | place.keys(),
        # What has no vector comes after the others, in the order of the word search.
        key=lambda each: (each not in exact, score.get(each, far), place.get(each, far)),
    )[:limit]
    # Something without a vector was found by a word, and there is no distance to doubt it.
    matches = [each for each in ranked if each in exact or score.get(each, 0) <= CLOSE]
    return Ranking(matches, [each for each in ranked if each not in matches])


def _shared(
    subject: list[str], match: Callable[[list[str], bool], list[int]], count: int
) -> dict[int, float]:
    """How much of the question each id has in its own words, from 0 to 1.

    A word that few of the `count` texts have says more than one that is everywhere. One that none
    of them has counts most, so that a question in other words is left to the model.
    """
    found: dict[int, float] = {}
    total = 0.0
    for word in {word.casefold() for word in subject}:
        ids = match([word], False)
        # The usual weight in word search, "inverse document frequency".
        weight = math.log(1 + (max(count - len(ids), 0) + 0.5) / (len(ids) + 0.5))
        total += weight
        for each in ids:
            found[each] = found.get(each, 0) + weight
    return {each: weight / total for each, weight in found.items()}


# Facts and how-tos are indexed in memory for each search. A project has tens of them, not
# thousands, so this is quick, and a deleted one leaves nothing behind in a second place.
def among(store: Store, texts: dict[int, Text], query: str, common: Iterable[str] = ()) -> Ranking:
    """Order these texts by how well they fit the query."""
    embedder = model(store)
    distances = _distances(embedder, texts, query) if embedder else {}
    with closing(_word_index(texts)) as index:
        return rank(
            query,
            lambda some, every_word: _match(index, some, every_word),
            distances,
            len(texts),
            common,
        )


def same_subject(
    store: Store, texts: dict[int, Text], text: str, common: Iterable[str] = ()
) -> list[int]:
    """Ids of the texts about the same thing as `text`, the closest first.

    Without the model, those are the ones that share a word with it.
    """
    if not texts:
        return []
    if embedder := model(store):
        distances = _distances(embedder, texts, text)
        near = [each for each in distances if distances[each] <= SAME_SUBJECT]
        return sorted(near, key=lambda each: distances[each])
    return sharing_a_word(texts, text, common)


def sharing_a_word(texts: dict[int, Text], text: str, common: Iterable[str] = ()) -> list[int]:
    """Ids of the texts that share a word with `text`, the best first, without the model."""
    with closing(_word_index(texts)) as index:
        return _match(index, words(text, common), False)


def _word_index(texts: dict[int, Text]) -> sqlite3.Connection:
    index = sqlite3.connect(":memory:", isolation_level=None)
    index.execute("CREATE VIRTUAL TABLE all_words USING fts5(text, tokenize = 'porter unicode61')")
    index.executemany(
        "INSERT INTO all_words (rowid, text) VALUES (?, ?)",
        [(each, f"{text.meaning}\n{text.more}") for each, text in texts.items()],
    )
    return index


def _match(index: sqlite3.Connection, words: list[str], every_word: bool) -> list[int]:
    if not words:
        return []
    rows = index.execute(
        "SELECT rowid FROM all_words WHERE all_words MATCH ? ORDER BY bm25(all_words), rowid",
        (word_query(words, every_word),),
    )
    return [row[0] for row in rows]


def _distances(embedder: embedding.Embedder, texts: dict[int, Text], text: str) -> dict[int, float]:
    wanted = embedder.embed(text)
    return {
        each: _distance(wanted, _vector(embedder, other.meaning)) for each, other in texts.items()
    }


@cache
def _vector(embedder: embedding.Embedder, text: str) -> bytes:
    """About 5 milliseconds the first time, so the first search in a session is the slowest."""
    return embedder.embed(text)


def _distance(one: bytes, other: bytes) -> float:
    """The same cosine distance that sqlite-vec gives."""
    import numpy

    a, b = (numpy.frombuffer(each, numpy.float32) for each in (one, other))
    return 1 - float(a @ b / (numpy.linalg.norm(a) * numpy.linalg.norm(b)))
