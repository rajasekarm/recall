"""How-tos in the store: what is kept, what is replaced, and which ones a search finds."""

import os

import pytest

from recall import howtos
from recall import store as store_module
from recall.store import HowtoNotFound, RecallError, Store

SHOP, BLOG = "/code/shop", "/code/blog"
KEY = "gh" + "p_" + "aB3" * 12


@pytest.fixture
def add(store):
    def add(name="Release", project=SHOP, **values):
        needed = {"when_to_use": "To ship", "steps": "1. Push", "how_to_check": "Look"}
        values = {**needed, "evidence": "Done today", **values}
        return store.add_howto(project, "claude-code", name=name, **values)

    return add


def names(store, project=SHOP):
    return [howto.name for howto in store.list_howtos(project)]


def test_a_project_sees_its_own_howtos_and_the_general_ones(store, add):
    add("Tidy branches", None)
    add("Release")
    add("Write a post", BLOG)
    assert names(store) == ["Release", "Tidy branches"]
    assert names(store, BLOG) == ["Write a post", "Tidy branches"]


def test_a_change_keeps_the_other_fields_and_the_old_version(store, add):
    howto = add(pitfalls="It is slow")
    newer = store.replace_howto(
        howto.id, SHOP, "codex", steps="1. Test\n2. Push", evidence="Ran it"
    )

    assert (newer.id, newer.version, newer.assistant) == (howto.id, 2, "codex")
    assert (newer.steps, newer.pitfalls) == ("1. Test\n2. Push", "It is slow")
    assert newer.created_at == howto.created_at
    [old] = store.old_howtos(howto.id)
    assert (old.version, old.steps, old.evidence) == (1, "1. Push", "Done today")
    assert (old.assistant, old.saved_at) == ("claude-code", howto.updated_at)


def test_a_name_is_used_once_in_a_place(store, add):
    first, second = add("Release"), add("Tidy branches")
    with pytest.raises(RecallError, match="already called"):
        add("RELEASE")
    with pytest.raises(RecallError, match="already called"):
        store.replace_howto(second.id, SHOP, "codex", name="release")
    store.replace_howto(first.id, SHOP, "codex", name="Release", steps="1. Test")
    add("Release", BLOG)
    store.forget_howto(first.id)
    add("Release")


def test_text_is_checked(store, add):
    howto = add(" Release\n it ", steps=f" 1. Use {KEY}\n2. Push ")
    assert howto.name == "Release it"
    assert howto.steps.startswith("1. Use ") and howto.steps.endswith("\n2. Push")
    assert KEY not in howto.steps
    for field in ("name", "when_to_use", "steps", "how_to_check", "evidence"):
        with pytest.raises(RecallError, match="needs text for"):
            store.replace_howto(howto.id, SHOP, "codex", **{field: " "})
    assert store.replace_howto(howto.id, SHOP, "codex", pitfalls="").pitfalls == ""


def test_forgotten_howto_is_kept_and_deleted_one_is_not(store, add):
    howto = add()
    store.replace_howto(howto.id, SHOP, "codex", steps="1. Test")
    store.forget_howto(howto.id)
    assert names(store) == []
    assert store.get_howto(howto.id).forgotten_at
    with pytest.raises(RecallError, match="was forgotten"):
        store.replace_howto(howto.id, SHOP, "codex", steps="1. Push")

    store.delete_howto(howto.id)
    assert store.old_howtos(howto.id) == []
    for call in (store.get_howto, store.delete_howto, store.forget_howto):
        with pytest.raises(HowtoNotFound):
            call(howto.id)


def test_facts_survive_the_upgrade_and_older_code_still_works(recall_home, monkeypatch):
    """Recall had ten migrations before how-tos."""

    def open_with_older_code():
        with monkeypatch.context() as patch:
            patch.setattr(store_module, "MIGRATIONS", store_module.MIGRATIONS[:10])
            with Store() as store:
                store.add_fact(SHOP, "codex", "Uses uv", "The user said so")
                return store.list_facts(SHOP)

    before = open_with_older_code()
    with Store() as store:
        assert store.list_facts(SHOP) == before
        assert store.list_howtos(SHOP) == []
    # A session that was open during the update goes on like this.
    assert open_with_older_code() == before


def test_search_without_the_model_compares_words(store, add, tmp_path):
    add("Release", steps="1. Run twine")
    add("Rotate the logs")
    listed = store.list_howtos(SHOP)
    matches, others = howtos.search(store, listed, "releasing")
    assert [howto.name for howto in matches] == ["Release"]
    assert others == []
    assert howtos.search(store, listed, "twine")[0] == matches, "the steps are searched too"
    assert howtos.search(store, listed, "penguins") == ([], [])


def test_many_matches_are_not_all_given_in_full(store, add, tmp_path):
    for number in range(4):
        add(f"Release part {number}", None)
    answer = howtos.find(store, str(tmp_path), words="release")
    assert answer.count("\nSteps:\n") == 2
    assert "These fit too" in answer
    assert "No saved how-to clearly fits, out of 4." in howtos.find(
        store, str(tmp_path), words="penguins"
    )


@pytest.mark.skipif("RECALL_TEST_MODEL" not in os.environ, reason="downloads 55 MB")
def test_howtos_with_the_real_model(store, real_model, add):
    add("Release a new version", when_to_use="The user wants to publish the package")
    add("Add a database migration", when_to_use="A table needs a new column")
    listed = store.list_howtos(SHOP)
    for words, name in (
        ("ship the next version", "Release a new version"),
        ("change the schema of a table", "Add a database migration"),
    ):
        assert howtos.search(store, listed, words)[0][0].name == name
    assert howtos.search(store, listed, "How do we bake bread")[0] == []
