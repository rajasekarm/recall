"""Measures how often saving a fact misses one that it repeats or contradicts.

    uv run python evals/saves.py

Run it after changing the search model or `SAME_SUBJECT` in src/recall/search.py. `Missed` are
repeats and contradictions that would be saved without a comparison, and `Compared` are unrelated
saves that need one more call of the assistant. It says nothing about how well an assistant then
judges. `SAME_SUBJECT` was chosen with everything but the farm, so that is the fairest test.
"""

import tempfile
from unittest.mock import patch

import save_cases as cases
from search import install_model

from recall import embedding, facts
from recall.store import RecallError, Store


def main() -> None:
    with tempfile.TemporaryDirectory() as home:
        install_model(home)
        with Store() as store:
            for name, known, _, _ in cases.SETS:
                for text in known:
                    store.add_fact(name, "codex", text, "Made up")
        measure("With the search model")
        with patch.object(embedding, "load", side_effect=RecallError("no model")):
            measure("\nWithout it, by shared words")


def measure(title: str) -> None:
    print(f"{title}\n{'':10}{'Repeats missed':>18}{'Conflicts missed':>18}{'Compared':>12}")
    for name, known, saves, new in cases.SETS:
        repeats, conflicts = (
            sum(fact not in close(name, text) for fact, text in zip(known, texts, strict=True))
            for texts in zip(*saves, strict=True)
        )
        compared = sum(bool(close(name, text)) for text in new)
        print(
            f"{name:10}{f'{repeats} of {len(known)}':>18}{f'{conflicts} of {len(known)}':>18}"
            f"{f'{compared} of {len(new)}':>12}"
        )
    missed = sum(
        not any(fact.startswith(start) for fact in close(name, text))
        for name, start, text in cases.FEW_SHARED_WORDS
    )
    print(f"Few shared words: {missed} of {len(cases.FEW_SHARED_WORDS)} missed")


def close(project: str, text: str) -> list[str]:
    """The facts that this one is compared with before it is saved."""
    with Store() as store:
        return [fact.text for fact in facts.close_to(store, store.list_facts(project), text)]


if __name__ == "__main__":
    main()
