"""Measures how well search finds the right record, and says so when there is none.

    uv run python evals/search.py

Run it after changing the search model or `CLOSE` in src/recall/search.py. It uses made-up
records in a temporary folder, not your own, and downloads the model there unless you installed
Recall. `CLOSE` was chosen with the shop and the clinic. The podcast app was
written afterwards, so it is the fairest test.
"""

import os
import tempfile
from collections.abc import Callable

import search_cases as cases

from recall import embedding, facts, history
from recall.store import Location, Store


def main() -> None:
    with tempfile.TemporaryDirectory() as home:
        install_model(home)
        print(f"{'':24}{'First':>8}{'Top five':>10}{'Missed':>8}{'False match':>13}")
        for name, tasks, not_in_tasks, known, not_in_facts in cases.SETS:
            with Store() as store:
                for title, goal, done, failed, _ in tasks:
                    store.create_task(
                        Location(name, name, None),
                        "codex",
                        title=title,
                        goal=goal,
                        done=done,
                        failed=failed,
                        status="done",
                    )
                for text, _ in known:
                    store.add_fact(name, "codex", text, "Made up")
                listed = store.list_facts(name)
                measure(
                    f"{name}, history",
                    lambda query, name=name: [
                        [task.title for task in part] for part in history.find(store, name, query)
                    ],
                    [(question, task[0]) for task in tasks for question in task[-1]],
                    not_in_tasks,
                )
                measure(
                    f"{name}, facts",
                    lambda query, listed=listed: [
                        [fact.text for fact in part] for part in facts.find(store, listed, query)
                    ],
                    [(question, text) for text, questions in known for question in questions],
                    not_in_facts,
                )


def install_model(home: str) -> None:
    """Use this folder instead of your own, with the model that you have or a new download."""
    model = embedding.model_folder()
    os.environ["RECALL_HOME"] = home
    if model.is_dir():
        embedding.model_folder().parent.mkdir()
        embedding.model_folder().symlink_to(model)
    else:
        embedding.download()
    embedding.load()


def measure(
    name: str,
    find: Callable[[str], list[list[str]]],
    answered: list[tuple[str, str]],
    unanswered: list[str],
) -> None:
    """`Missed` is "nothing clearly fits" although there is an answer, `False match` the reverse."""
    first = top = missed = 0
    for question, answer in answered:
        matches, others = find(question)
        shown = matches + others
        first += shown[0] == answer
        top += answer in shown[:5]
        missed += not matches
    false = sum(bool(find(question)[0]) for question in unanswered)
    shares = [count / len(answered) for count in (first, top, missed)]
    print(
        f"{name:24}{shares[0]:>8.0%}{shares[1]:>10.0%}{shares[2]:>8.0%}"
        f"{false / len(unanswered):>13.0%}   ({len(answered)} and {len(unanswered)} questions)"
    )


if __name__ == "__main__":
    main()
