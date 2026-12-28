"""How a search is ranked, for tasks and for facts: exact matches first, then meaning."""

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from recall import embedding
from recall.store import RecallError, Store

# Up to this distance, something is called a match. No distance separates right from wrong:
# a question in other words can be as far from its answer as from something unrelated. So what
# is further away is never left out, only shown as unlikely. Measured by evals/search.py, and
# only right for this model.
CLOSE = 0.22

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
    the same. So something with the exact name you asked for always goes first.
    """
    if not query.strip():
        raise RecallError("Say what to search for.")
    subject = words(query, common)
    some = match(subject, False)
    exact = set(match(subject, True))
    for name in _NAME.findall(query):
        exact |= set(match([name], True))

    place = {each: number for number, each in enumerate(some)}
    far = float("inf")
    ranked = sorted(
        distances.keys() | exact | place.keys(),
        # What has no vector comes after the others, in the order of the word search.
        key=lambda each: (each not in exact, distances.get(each, far), place.get(each, far)),
    )[:limit]
    # Something without a vector was found by a word, and there is no distance to doubt it.
    matches = [each for each in ranked if each in exact or distances.get(each, 0) <= CLOSE]
    return Ranking(matches, [each for each in ranked if each not in matches])
