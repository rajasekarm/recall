"""Earlier versions of a task record, and going back to one."""

import sqlite3

import pytest

from recall import handoff, versions
from recall import store as store_module
from recall.cli import main
from recall.store import SAVED_FIELDS, Location, RecallError, StaleTask, Store

LOGIN = Location(project="/code/shop", folder="/code/shop", branch="google-login")
MAIN = Location(project="/code/shop", folder="/code/shop-2", branch="main")


@pytest.fixture
def task(store):
    """Three versions: a good one, a better one, and one that spoiled it."""
    first = store.create_task(
        LOGIN, "claude-code", "{}", title="Google login", goal="Sign in", next="Write the route"
    )
    store.update_task(first.id, 1, LOGIN, "claude-code", "{}", done="The route", next="Tests")
    return store.update_task(
        first.id, 2, MAIN, "codex", title="Dark mode", next="", failed="CSS", status="done"
    )


def saved(task):
    return [getattr(task, name) for name in SAVED_FIELDS]


def test_every_save_keeps_the_version_before(store, task):
    second, first = store.old_tasks(task.id)
    assert (first.version, first.next, first.done) == (1, "Write the route", "")
    assert (second.version, second.next, second.assistant) == (2, "Tests", "claude-code")
    assert first.updated_at < second.updated_at < task.updated_at
    assert first.replaced_at[:19] >= first.updated_at[:19]


def test_going_back_brings_everything_back_as_a_new_version(store, task):
    good = store.old_tasks(task.id)[0]
    back = store.undo_task(task.id, 3, 2)
    assert back.version == 4
    assert saved(back) == saved(good)
    assert back.created_at == task.created_at

    again = store.undo_task(task.id, 4, 3)
    assert again.version == 5
    assert saved(again) == saved(task)
    assert [old.version for old in store.old_tasks(task.id)] == [4, 3, 2, 1]


def test_refused_undo_changes_nothing(store, task):
    with pytest.raises(StaleTask):
        store.undo_task(task.id, 2, 1)
    with pytest.raises(RecallError, match="already at version 3"):
        store.undo_task(task.id, 3, 3)
    with pytest.raises(RecallError, match="no version 9"):
        store.undo_task(task.id, 3, 9)
    assert store.get_task(task.id) == task
    assert len(store.old_tasks(task.id)) == 2


def test_deleting_a_task_deletes_its_versions(store, task):
    other = store.create_task(LOGIN, "codex", title="Other", goal="Other")
    store.update_task(other.id, 1, LOGIN, "codex", done="Some")
    store.delete_task(task.id)
    assert store.old_tasks(task.id) == []
    assert len(store.old_tasks(other.id)) == 1


def test_a_session_from_before_the_update_also_keeps_versions(recall_home, monkeypatch):
    """Recall had eleven migrations before undo. SQLite's triggers work for the older code too."""
    with monkeypatch.context() as patch:
        patch.setattr(store_module, "MIGRATIONS", store_module.MIGRATIONS[:11])
        older = Store()
    task = older.create_task(LOGIN, "codex", title="Login", goal="Sign in", next="One")
    older.update_task(task.id, 1, LOGIN, "codex", next="Two")
    with Store() as newer:
        older.update_task(task.id, 2, LOGIN, "codex", next="Three")
        assert [old.next for old in newer.old_tasks(task.id)] == ["Two"]
        text = versions.overview(newer, task.id)
        assert "The versions before this one were not kept" in text
        with pytest.raises(RecallError, match="no version 1"):
            newer.undo_task(task.id, 3, 1)
        assert newer.undo_task(task.id, 3, 2).next == "Two"

        # What only the older code deletes has to be gone as well.
        older.db.execute("DELETE FROM tasks WHERE id = ?", (task.id,))
        assert newer.old_tasks(task.id) == []
    older.close()


def test_a_trigger_is_not_split_in_a_migration():
    script = "CREATE TABLE a (b); CREATE TRIGGER c AFTER DELETE ON a BEGIN SELECT 1; END; SELECT 2"
    statements = list(store_module._statements(script))
    assert len(statements) == 3
    db = sqlite3.connect(":memory:")
    for statement in statements:
        db.execute(statement)


def test_overview_says_what_each_save_changed(store, task):
    store.undo_task(task.id, 3, 2)
    store.undo_task(task.id, 4, 3)
    store.undo_task(task.id, 5, 4)
    text = versions.overview(store, task.id)
    sixth, fifth, fourth, third, second, first = text.split("\n\n")[1:]
    assert sixth.splitlines()[0].endswith("went back to 2")
    assert fifth.splitlines()[0].endswith("went back to 3")
    assert fourth.splitlines()[0].endswith("went back to 2")
    assert "saved by Codex" in third
    assert "  Title: Dark mode" in third
    assert "  Next: removed: Tests" in third
    assert "  Status: done" in third
    assert "  Branch: main" in third
    assert "  Done: The route" in second and "Goal" not in second
    assert "The first version" in first

    short = versions.overview(store, task.id, limit=2)
    assert "Version 4," not in short
    assert "4 earlier versions are not listed" in short


def test_undo_in_the_terminal(store, task, capsys):
    assert main(["undo", "1"]) == 0
    out = capsys.readouterr().out
    assert "says again what it said in version 2. This is saved as version 4" in out
    assert "Title:\n- Dark mode\n+ Google login" in out
    assert "To undo this: recall undo 1 --to 3" in out
    assert store.get_task(1).title == "Google login"

    main(["undo", "1"])
    assert store.get_task(1).title == "Dark mode"
    main(["undo", "1", "--to", "1"])
    assert store.get_task(1).next == "Write the route"

    capsys.readouterr()
    assert main(["versions", "1"]) == 0
    assert "went back to 1" in capsys.readouterr().out
    assert main(["show", "1", "--version", "3"]) == 0
    assert "Title: Dark mode" in capsys.readouterr().out
    assert main(["show", "1", "--version", "9"]) == 1

    new = store.create_task(LOGIN, "codex", title="New", goal="New")
    assert main(["undo", str(new.id)]) == 1
    assert "no earlier version" in capsys.readouterr().err


def test_resuming_after_an_undo_compares_with_the_time_of_the_notes(store, repo):
    folder = str(repo.path)
    handoff.save(store, "codex", folder, session="a", title="Login", goal="Sign in")
    here = Location(folder, folder, "main")
    store.add_log(here, "codex", "a", "reply", "The route is ready")
    repo.write("route.py", "new")
    handoff.save(store, "codex", folder, 1, 1, session="a", next="Something wrong")
    assert "The route is ready" not in handoff.resume(store, "claude-code", folder)

    store.undo_task(1, 2, 1)
    notes = handoff.resume(store, "claude-code", folder)
    assert "put back to what it said in version 1" in notes
    assert "added: route.py" in notes
    assert "The route is ready" in notes

    handoff.save(store, "codex", folder, 1, 3, session="a", next="Tests")
    assert "put back" not in handoff.resume(store, "claude-code", folder)


def test_a_session_that_missed_the_undo_does_not_bring_it_back(store, repo):
    folder = str(repo.path)
    handoff.save(store, "codex", folder, title="Login", goal="Sign in")
    handoff.save(store, "codex", folder, 1, 1, goal="Something wrong")
    store.undo_task(1, 2, 1)
    with pytest.raises(RecallError, match="Do not bring back what was undone"):
        handoff.save(store, "codex", folder, 1, 2, next="Tests")


def test_a_failed_attempt_that_was_undone_is_not_forgotten(store, repo):
    folder = str(repo.path)
    handoff.save(store, "codex", folder, title="Login", goal="Sign in", failed="Port 8000")
    handoff.save(store, "codex", folder, 1, 1, failed="Port 80\nLibrary X")
    assert "a save was undone" not in handoff.resume(store, "claude-code", folder)
    store.undo_task(1, 2, 1)

    # It is still shown after later saves, until it is in the record again.
    handoff.save(store, "claude-code", folder, 1, 3, next="Tests")
    notes = handoff.resume(store, "codex", folder)
    assert "Tried and failed: Port 8000\n" in notes
    assert "before you try the same again:\nPort 80\nLibrary X\n\n" in notes
    handoff.save(store, "codex", folder, 1, 4, failed="Library X on every port")
    assert "before you try the same again:\nPort 80\n\n" in handoff.resume(store, "codex", folder)
    handoff.save(store, "codex", folder, 1, 5, failed="Port 80")
    assert "a save was undone" not in handoff.resume(store, "codex", folder)
