"""Finding earlier tasks by exact words and by meaning.

Most tests use a stand-in for the model that knows two subjects, so they need no download. The
comparing of vectors is done by the real sqlite-vec.
"""

import os
import sqlite3

import numpy
import pytest

from recall import embedding, history, hook
from recall.cli import main
from recall.store import MIGRATIONS, Location, RecallError, Store

SUBJECTS = [{"locked", "busy", "concurrent"}, {"theme", "dark", "night"}]


class FakeModel:
    name = "fake"

    def __init__(self):
        self.texts = []

    def embed(self, text):
        self.texts.append(text)
        words = set(text.casefold().replace("_", " ").split())
        vector = [len(words & subject) + 0.01 for subject in SUBJECTS]
        return numpy.array(vector, numpy.float32).tobytes()


@pytest.fixture
def model(monkeypatch):
    model = FakeModel()
    monkeypatch.setattr(embedding, "load", lambda: model)
    return model


@pytest.fixture
def save(store, repo):
    def save(title, goal="A goal", project=str(repo.path), **fields):
        fields.setdefault("status", "done")
        return store.create_task(
            Location(project, project, "main"), "codex", title=title, goal=goal, **fields
        )

    return save


def titles(store, query, project=None):
    """What is shown, the best first, whether it seems to fit or not."""
    matches, others = history.find(store, project, query)
    return [task.title for task in matches + others]


def test_the_same_meaning_in_other_words_is_found(store, save, model):
    save("Dark theme")
    save("Fix SQLITE_BUSY")
    assert titles(store, "concurrent writers") == ["Fix SQLITE_BUSY", "Dark theme"]


def test_an_exact_name_goes_before_a_closer_meaning(store, save, model):
    save("Dark theme", done="Night colours in theme.css")
    save("Clean up", done="Removed ERR_4012")
    save("Clean up more", done="Removed ERR_4021")
    assert titles(store, "dark night theme ERR_4012")[0] == "Clean up"


def test_shared_words_outweigh_a_slightly_closer_meaning(store, save, model):
    save("Dark theme")
    save("Dark night theme", done="Checkout was busy, and showed the basket and coupon")
    # "payments" is in neither, so no task has the exact words.
    question = "dark checkout basket coupon payments"
    assert titles(store, question)[0] == "Dark night theme"


def test_without_the_model_words_still_work(store, save):
    save("Dark theme")
    save("Fix the export", failed="The xlsx library used too much memory")
    assert titles(store, "why not use xlsx for exports?") == ["Fix the export"]
    assert titles(store, "unrelated") == []


def test_a_vector_is_added_once_the_model_is_there(store, save, monkeypatch):
    save("Fix SQLITE_BUSY")
    assert titles(store, "concurrent") == []
    monkeypatch.setattr(embedding, "load", FakeModel)
    assert titles(store, "concurrent") == ["Fix SQLITE_BUSY"]


def test_only_changed_tasks_are_indexed_again(store, save, model, repo):
    task = save("Fix SQLITE_BUSY")
    titles(store, "x")
    assert len(model.texts) == 2  # The task and the query.
    titles(store, "x")
    assert len(model.texts) == 3

    here = Location(str(repo.path), str(repo.path), "main")
    store.update_task(task.id, task.version, here, "codex", title="Dark theme")
    assert titles(store, "sqlite_busy") == ["Dark theme"]  # Close to nothing, so just listed.
    assert store.match_tasks(None, ["SQLITE_BUSY"], every_word=True) == []
    assert store.match_tasks(None, ["dark"], every_word=True) == [task.id]


def test_a_large_backlog_is_embedded_over_several_searches(store, save, model, monkeypatch):
    monkeypatch.setattr(history, "MAX_EMBEDDED_AT_ONCE", 2)
    for number in range(3):
        save(f"Task {number}")
    assert len(titles(store, "task")) == 3  # The third one is still found by its words.
    assert len(store.tasks_to_index(None, "fake")) == 1
    titles(store, "task")
    assert store.tasks_to_index(None, "fake") == []


def test_projects_are_kept_apart_unless_asked(store, save, model, repo):
    save("Dark theme here")
    save("Dark theme there", project="/code/blog")
    here = history.search(store, str(repo.path), "dark theme")
    assert "Dark theme here" in here and "there" not in here
    everywhere = history.search(store, str(repo.path), "dark theme", everywhere=True)
    assert "Dark theme here" in everywhere
    assert "Dark theme there" in everywhere and "Project: /code/blog" in everywhere


def test_a_deleted_task_leaves_nothing_in_the_file(store, save, model):
    save("Dark theme")
    task = save("Zanzibar", done="xylophone " * 50)
    titles(store, "xylophone")
    store.delete_task(task.id)
    assert "Zanzibar" not in titles(store, "xylophone")
    store.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    content = store.path.read_bytes().lower()
    assert b"zanzibar" not in content and b"xylophon" not in content


def test_a_task_deleted_while_it_was_indexed_stays_deleted(store, save):
    task = save("Dark theme")
    store.delete_task(task.id)
    store.index_task(task, "dark theme")
    assert store.db.execute("SELECT count(*) FROM task_words").fetchone()[0] == 0


@pytest.mark.parametrize("query", ['"', "AND OR NOT", "a* (b", "_", "how did we", "col:umn", "é"])
def test_odd_queries_do_not_fail(store, save, model, query):
    save("Dark theme")
    history.find(store, None, query)


def test_an_empty_query_is_refused(store):
    with pytest.raises(RecallError, match="what to search for"):
        history.find(store, None, "  ")


def test_long_fields_are_cut_in_the_answer(store, save, model, repo):
    save("Dark theme", done="word " * 500)
    answer = history.search(store, str(repo.path), "dark")
    assert "[...]" in answer and len(answer) < 1500


def test_tasks_from_before_the_upgrade_are_found(tmp_path, model):
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    before = len(MIGRATIONS) - 1
    for script in MIGRATIONS[:before]:
        db.executescript(script)
    db.execute(f"PRAGMA user_version = {before}")
    db.execute(
        "INSERT INTO tasks (project, folder, title, goal, assistant, created_at, updated_at) "
        "VALUES ('/shop', '/shop', 'Dark theme', 'g', 'codex', '2026', '2026')"
    )
    db.commit()
    db.close()
    with Store(path) as store:
        assert titles(store, "night") == ["Dark theme"]


def test_a_new_session_hears_about_the_history_once_there_is_one(store, save, repo):
    start = f'{{"hook_event_name": "SessionStart", "cwd": "{repo.path}"}}'
    save("Still open", status="active")
    assert "search_history" not in hook.handle("codex", start)
    save("Dark theme")
    assert "with 1 finished task." in hook.handle("codex", start)


def test_the_search_command(store, save, model, repo, monkeypatch, capsys):
    save("Dark theme")
    save("Dark blog", project="/code/blog")
    monkeypatch.chdir(repo.path)
    assert main(["search", "night", "theme"]) == 0
    assert "Dark theme" in (output := capsys.readouterr().out) and "Dark blog" not in output
    assert main(["search", "night", "--all"]) == 0
    assert "in /code/blog" in capsys.readouterr().out
    assert main(["search", "concurrent"]) == 0
    output = capsys.readouterr().out
    assert output.startswith("No earlier task clearly fits. Try: --all")
    assert "Probably about something else:\n- Task 1: Dark theme" in output


def test_it_says_when_nothing_fits_and_still_shows_the_closest(store, save, model, repo):
    save("Dark theme", done="Colours in theme.css")
    answer = history.search(store, str(repo.path), "concurrent")
    assert "No earlier task in this project clearly fits." in answer
    # The model can be wrong, so the title is there, but not the details.
    assert "ignore these unless a title fits:\n- Task 1: Dark theme" in answer
    assert "theme.css" not in answer


def test_unlikely_tasks_are_kept_apart_from_matches(store, save, model, repo):
    save("Dark theme")
    save("Fix SQLITE_BUSY")
    matches, others = history.find(store, None, "concurrent")
    assert [task.title for task in matches] == ["Fix SQLITE_BUSY"]
    assert [task.title for task in others] == ["Dark theme"]


def test_an_exact_match_fits_however_far_its_meaning_is(store, save, model):
    save("Dark theme", done="Removed ERR_4012")
    matches, _ = history.find(store, None, "locked busy concurrent ERR_4012")
    assert [task.title for task in matches] == ["Dark theme"]


@pytest.mark.skipif("RECALL_TEST_MODEL" not in os.environ, reason="downloads 55 MB")
def test_the_real_model(store, save, real_model):
    save("Dark mode flashes white on load", "No white flash when the theme is dark")
    save("Fix SQLITE_BUSY when both assistants save", "Two processes must not lose a write")
    save("Duplicate charges on retry", "A network retry charged a card twice")
    assert titles(store, "customer billed two times")[0] == "Duplicate charges on retry"
    assert titles(store, "database is locked")[0].startswith("Fix SQLITE_BUSY")
    assert titles(store, "screen blinks at night")[0].startswith("Dark mode")
    matches, _ = history.find(store, None, "customer billed two times")
    assert matches[0].title == "Duplicate charges on retry"
    assert history.find(store, None, "How do we bake bread")[0] == []
    assert len(embedding.load().embed("word " * 5000)) == 384 * 4
