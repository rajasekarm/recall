"""Facts in the store: what is kept, what is replaced, and who gets to see it."""

import os
import sqlite3
import time

import numpy
import pytest

from recall import embedding, facts
from recall import store as store_module
from recall.store import FactNotFound, Location, RecallError, Store

SHOP, BLOG = "/code/shop", "/code/blog"
SAID = "The user said so"
KEY = "gh" + "p_" + "aB3" * 12


def texts(store, project=SHOP):
    return [fact.text for fact in store.list_facts(project)]


def test_a_project_sees_its_own_facts_and_the_general_ones(store):
    store.add_fact(None, "codex", "Never commit without asking", SAID)
    store.add_fact(SHOP, "codex", "Uses uv, not pip", SAID)
    store.add_fact(BLOG, "codex", "Uses npm", SAID)

    assert texts(store) == ["Uses uv, not pip", "Never commit without asking"]
    assert texts(store, BLOG) == ["Uses npm", "Never commit without asking"]


def test_replacing_a_fact_keeps_the_old_text(store):
    fact = store.add_fact(SHOP, "claude-code", "Uses pip", SAID)
    newer = store.replace_fact(fact.id, SHOP, "codex", "Uses uv", SAID)

    assert (newer.id, newer.version, newer.assistant) == (fact.id, 2, "codex")
    assert newer.created_at == fact.created_at
    assert texts(store) == ["Uses uv"]
    [old] = store.old_facts(fact.id)
    assert (old.version, old.text, old.assistant) == (1, "Uses pip", "claude-code")
    assert old.saved_at == fact.updated_at


def test_saving_the_same_fact_twice_keeps_one(store):
    first = store.add_fact(SHOP, "codex", "Uses uv", SAID)
    assert store.add_fact(SHOP, "claude-code", " Uses\nuv ", SAID) == first
    # The same words about another project are another fact.
    assert store.add_fact(None, "codex", "Uses uv", SAID).id != first.id


def test_new_evidence_for_the_same_fact_keeps_the_old(store):
    fact = store.add_fact(SHOP, "codex", "Uses uv", SAID)
    newer = store.add_fact(SHOP, "claude-code", "Uses uv", "uv.lock is in the project")

    assert (newer.id, newer.version) == (fact.id, 2)
    assert newer.evidence == "uv.lock is in the project"
    assert [old.evidence for old in store.old_facts(fact.id)] == [SAID]


def test_evidence_is_checked(store):
    with pytest.raises(RecallError, match="needs evidence"):
        store.add_fact(SHOP, "codex", "Uses uv", " ")
    with pytest.raises(RecallError, match="limit is 300"):
        store.add_fact(SHOP, "codex", "Uses uv", "x" * 301)
    assert KEY not in store.add_fact(SHOP, "codex", "Uses uv", f"It printed {KEY}").evidence


def test_date_is_the_one_on_the_users_clock(monkeypatch):
    monkeypatch.setenv("TZ", "Asia/Kolkata")
    time.tzset()
    try:
        assert facts.day("2026-12-25T20:00:00.000000+00:00") == "2026-12-26"
    finally:
        monkeypatch.undo()
        time.tzset()


def test_facts_from_before_evidence_say_so(recall_home, monkeypatch):
    """Recall asks for evidence since its eighth migration."""
    with monkeypatch.context() as patch:
        patch.setattr(store_module, "MIGRATIONS", store_module.MIGRATIONS[:7])
        with Store() as store:
            then = "2026-12-20T12:00:00.000000+00:00"
            store.db.execute(
                "INSERT INTO old_facts VALUES (1, 1, ?, 'Uses pip', 'codex', ?)", (SHOP, then)
            )
            store.db.execute(
                "INSERT INTO facts VALUES (1, ?, 'Uses uv', 2, 'codex', ?, ?, NULL)",
                (SHOP, then, then),
            )

    with Store() as store:
        [fact] = store.list_facts(SHOP)
        assert facts.line(fact) == (
            "- Fact 1: Uses uv (saved 2026-12-20)\n  Evidence: none recorded"
        )
        assert store.old_facts(1)[0].evidence == ""
        assert store.add_fact(SHOP, "codex", "Uses uv", SAID).evidence == SAID


def test_forgotten_fact_is_kept_but_never_listed(store):
    fact = store.add_fact(SHOP, "codex", "Uses pip", SAID)
    store.forget_fact(fact.id)

    assert texts(store) == []
    assert store.get_fact(fact.id).forgotten_at
    with pytest.raises(RecallError, match="was forgotten"):
        store.replace_fact(fact.id, SHOP, "codex", "Uses uv", SAID)
    assert store.old_facts(fact.id) == []
    assert store.add_fact(SHOP, "codex", "Uses pip", SAID).id != fact.id


def test_delete_leaves_nothing_behind(store):
    fact = store.add_fact(SHOP, "codex", "Uses pip", SAID)
    store.replace_fact(fact.id, SHOP, "codex", "Uses uv", SAID)
    store.delete_fact(fact.id)

    assert store.old_facts(fact.id) == []
    for call in (store.get_fact, store.delete_fact, store.forget_fact):
        with pytest.raises(FactNotFound):
            call(fact.id)


def test_fact_text_is_checked(store):
    with pytest.raises(RecallError, match="needs some text"):
        store.add_fact(SHOP, "codex", " \n ", SAID)
    with pytest.raises(RecallError, match="Shorten it"):
        store.add_fact(SHOP, "codex", "x" * 501, SAID)
    assert KEY not in store.add_fact(SHOP, "codex", f"The key is {KEY}", SAID).text


def test_tasks_and_log_survive_the_upgrade(recall_home, monkeypatch):
    """A database from the first version of Recall, which had four migrations."""
    shop = Location(SHOP, SHOP, "main")
    with monkeypatch.context() as patch:
        patch.setattr(store_module, "MIGRATIONS", store_module.MIGRATIONS[:4])
        with Store() as store:
            task = store.create_task(shop, "codex", title="Login", goal="Sign in")
            store.add_check(task.id, 1, "codex", "claude-code", "correct", None)
            store.add_log(shop, "codex", "s", "prompt", "Hello")
            log = store.list_log(SHOP, 10)
            with pytest.raises(sqlite3.OperationalError, match="no such table"):
                store.list_facts(SHOP)

    with Store() as store:
        assert store.get_task(task.id) == task
        assert len(store.list_checks()) == 1
        assert store.list_log(SHOP, 10) == log
        store.add_fact(SHOP, "codex", "Uses uv", SAID)
        assert texts(store) == ["Uses uv"]


def found(store, words):
    matches, others = facts.find(store, store.list_facts(SHOP), words)
    return [fact.text for fact in matches], [fact.text for fact in others]


@pytest.mark.parametrize("words", ["weight", "WEIGHTS", "parcel weighting"])
def test_other_forms_of_a_word_are_found_without_the_model(store, words):
    store.add_fact(SHOP, "codex", "Parcel weights are stored in grams", SAID)
    store.add_fact(SHOP, "codex", "Uses uv", SAID)
    assert found(store, words) == (["Parcel weights are stored in grams"], [])


@pytest.mark.parametrize("words", ['"', "AND OR NOT", "a* (b", "_", "how did we", "col:umn", "é"])
def test_odd_searches_do_not_fail(store, words):
    store.add_fact(SHOP, "codex", "Uses uv", SAID)
    found(store, words)


def test_a_fact_is_found_by_meaning(store, monkeypatch, tmp_path):
    class Model:
        name = "fake"

        def embed(self, text):
            about_mail = any(word in text.lower() for word in ("mail", "letter"))
            return numpy.array([about_mail, not about_mail], numpy.float32).tobytes()

    monkeypatch.setattr(embedding, "load", Model)
    store.add_fact(SHOP, "codex", "Uses uv", SAID)
    store.add_fact(SHOP, "codex", "Mail goes out at noon", SAID)
    assert found(store, "letters") == (["Mail goes out at noon"], ["Uses uv"])

    general = store.add_fact(None, "codex", "Mail goes out at noon", SAID)
    answer = facts.search(store, str(tmp_path), "penguins")
    assert answer.startswith("No saved fact clearly fits, out of 1.")
    assert f"Probably about something else:\n- Fact {general.id}: Mail goes out at noon" in answer


@pytest.mark.skipif("RECALL_TEST_MODEL" not in os.environ, reason="downloads 55 MB")
def test_facts_with_the_real_model(store, real_model):
    weights = "Parcel weights are stored in grams, because the carrier rejects kilograms."
    store.add_fact(SHOP, "codex", weights, SAID)
    store.add_fact(SHOP, "codex", "Use uv, not pip, to install Python packages.", SAID)
    for words in ("weight", "how heavy is a shipment?"):
        assert found(store, words)[0][:1] == [weights]
    assert found(store, "How do we bake bread")[0] == []
