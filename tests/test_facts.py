"""Facts in the store: what is kept, what is replaced, and who gets to see it."""

import os
import sqlite3
import time
from datetime import date, timedelta
from functools import partial

import numpy
import pytest

from recall import embedding, facts
from recall import store as store_module
from recall.store import FactNotFound, Location, RecallError, Store, end_date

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


def test_ended_fact_is_history_and_its_replacement_is_current(store):
    pip = store.add_fact(None, "codex", "Uses pip", SAID)
    ended = store.end_fact(pip.id, "claude-code", "2025-11", "uv.lock was added", "Uses uv")

    [current] = store.list_facts(SHOP)
    assert (current.text, current.project, current.assistant) == ("Uses uv", None, "claude-code")
    assert (current.id, current.evidence) == (ended.replaced_by, "uv.lock was added")
    assert store.list_ended_facts(SHOP) == [ended]
    assert (ended.text, ended.evidence, ended.true_until) == ("Uses pip", SAID, "2025-11")
    assert ended.ended_at > "2026", "when Recall was told is not when it stopped"
    # If it becomes true again, it is a new fact, and the history stays.
    assert store.add_fact(None, "codex", "Uses pip", SAID).id != pip.id
    assert store.list_ended_facts(SHOP) == [ended]


def test_ending_again_corrects_the_end(store):
    fact = store.add_fact(SHOP, "codex", "Uses pip", SAID)
    store.end_fact(fact.id, "codex", "2025-11-03", SAID)
    kept = store.end_fact(fact.id, "codex", "", SAID, "Uses uv")
    assert (kept.true_until, kept.replaced_by) == ("2025-11-03", 2)
    corrected = store.end_fact(fact.id, "codex", "2025", "The user said: some time in 2025")
    assert (corrected.true_until, corrected.replaced_by) == ("2025", 2)
    with pytest.raises(RecallError, match="Fact 2 already took the place of fact 1"):
        store.end_fact(fact.id, "codex", "2025", SAID, "Uses poetry")
    store.delete_fact(2)
    assert store.get_fact(fact.id).replaced_by is None


def test_ending_can_point_to_a_fact_that_was_saved_before(store):
    pip = store.add_fact(SHOP, "codex", "Uses pip", SAID)
    uv = store.add_fact(SHOP, "codex", "Uses uv", "uv.lock is in the project")
    assert store.end_fact(pip.id, "codex", "", SAID, "Uses uv").replaced_by == uv.id
    assert store.list_facts(SHOP) == [uv]


def test_forgetting_an_ended_fact_takes_it_out_of_the_history(store):
    fact = store.add_fact(SHOP, "codex", "Uses pip", SAID)
    store.end_fact(fact.id, "codex", "", SAID)
    store.forget_fact(fact.id)
    assert store.list_ended_facts(SHOP) == []
    with pytest.raises(RecallError, match="was forgotten"):
        store.end_fact(fact.id, "codex", "", SAID)


@pytest.mark.parametrize("text", ["2026-02-30", "2026-13", "20251103", "2025-11-3", "0000", "soon"])
def test_what_is_not_a_date_is_refused(text):
    with pytest.raises(RecallError, match="is not a date"):
        end_date(text)


def test_an_end_can_be_today_but_not_later():
    today = date.today()
    for length in (4, 7, 10):
        assert end_date(today.isoformat()[:length]) == today.isoformat()[:length]
    with pytest.raises(RecallError, match="still to come"):
        end_date((today + timedelta(days=1)).isoformat())


def test_older_code_never_gives_out_an_ended_fact(store):
    """A session that was open during the update only knows `forgotten_at`."""
    fact = store.add_fact(SHOP, "codex", "Uses pip", SAID)
    store.end_fact(fact.id, "codex", "2025", SAID)
    current = "SELECT id FROM facts WHERE forgotten_at IS NULL"
    assert store.db.execute(current).fetchall() == []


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
    assert answer.startswith("No current fact clearly fits, out of 1.")
    assert f"Probably about something else:\n- Fact {general.id}: Mail goes out at noon" in answer


def test_a_fact_seen_after_the_comparison_is_compared_too(store, tmp_path):
    """The other assistant can save something in between."""
    here = str(tmp_path)
    store.add_fact(here, "codex", "Install packages with pip", SAID)
    store.add_fact(here, "codex", "Install packages with poetry", SAID)
    save = partial(facts.save, store, "codex", here, "Install packages with uv", SAID)
    assert "compared_with set to [1, 2]" in save(compared_with=[1])
    assert "Saved fact 3" in save(compared_with=[1, 2])


def test_the_same_text_is_compared_only_with_another_place(store, tmp_path):
    here = str(tmp_path)
    store.add_fact(here, "codex", "Uses uv", SAID)
    save = partial(facts.save, store, "codex", here, "Uses uv", "uv.lock")
    again = save()
    assert again.startswith("Nothing new: this was remembered already, as Fact 1: Uses uv")
    assert "Saved" not in again
    assert store.get_fact(1).evidence == "uv.lock", "only the evidence is renewed"

    wider = save(everywhere=True)
    assert wider.startswith("NOT SAVED YET")
    assert "change_fact with everywhere set to true" in wider
    assert "exception for one project" in wider
    assert len(store.list_facts(here)) == 1


def test_a_fact_of_another_project_does_not_stop_a_save(store, tmp_path):
    store.add_fact(BLOG, "codex", "Uses npm", SAID)
    assert "Saved" in facts.save(store, "codex", str(tmp_path), "Uses npm", SAID, everywhere=True)


def test_a_refused_fact_is_refused_before_it_is_compared(store, tmp_path):
    here = str(tmp_path)
    store.add_fact(here, "codex", "Uses uv", SAID)
    with pytest.raises(RecallError, match="needs evidence"):
        facts.save(store, "codex", here, "Uses uv and pip", " ")
    assert KEY not in facts.save(store, "codex", here, f"The uv key is {KEY}", SAID)


def test_a_changed_text_is_checked_against_the_others(store, tmp_path):
    here = str(tmp_path)
    store.add_fact(here, "codex", "Uses pip", SAID)
    store.add_fact(here, "codex", "Install tools with poetry", SAID)
    store.add_fact(here, "codex", "Ask before every commit", SAID)
    warning = "If one now says the same or disagrees"
    changed = facts.change(store, "codex", here, 1, "Install tools with uv", SAID)
    ended = facts.end(store, "codex", here, 1, SAID, new_text="Install tools with pixi")
    for answer in (changed, ended):
        assert warning in answer
        assert "Fact 2: Install tools with poetry" in answer
        assert "commit" not in answer
    assert warning not in facts.end(store, "codex", here, 2, SAID)


@pytest.mark.skipif("RECALL_TEST_MODEL" not in os.environ, reason="downloads 55 MB")
def test_facts_with_the_real_model(store, real_model):
    weights = "Parcel weights are stored in grams, because the carrier rejects kilograms."
    store.add_fact(SHOP, "codex", weights, SAID)
    store.add_fact(SHOP, "codex", "Use uv, not pip, to install Python packages.", SAID)
    for words in ("weight", "how heavy is a shipment?"):
        assert found(store, words)[0][:1] == [weights]
    assert found(store, "How do we bake bread")[0] == []


@pytest.mark.skipif("RECALL_TEST_MODEL" not in os.environ, reason="downloads 55 MB")
def test_saving_with_the_real_model(store, real_model, tmp_path):
    here = str(tmp_path)
    store.add_fact(here, "codex", "Ask before every commit.", SAID)
    save = partial(facts.save, store, "codex", here, evidence=SAID)
    # The same, and the opposite, without a word in common.
    for text in (
        "The user wants to approve changes before they enter the git history.",
        "You may save work to git whenever you like.",
    ):
        assert "Fact 1: Ask before every commit." in save(text)
    assert "Saved fact 2" in save("Customers can order without an account.")
