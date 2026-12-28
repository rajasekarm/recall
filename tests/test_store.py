import multiprocessing
import sqlite3
import stat

import pytest

from recall import store as store_module
from recall.store import Location, OutdatedRecall, RecallError, StaleTask, Store, TaskNotFound

MAIN = Location(project="/code/shop", folder="/code/shop", branch="main")
LOGIN = Location(project="/code/shop", folder="/code/shop", branch="google-login")
OTHER = Location(project="/code/blog", folder="/code/blog", branch="main")


def make_task(store, location=LOGIN, **values):
    values = {"title": "Google login", "goal": "Let people sign in with Google", **values}
    return store.create_task(location, "claude-code", **values)


def test_new_task_can_be_read_back(store):
    task = make_task(store, next="Store the refresh token")

    assert store.get_task(task.id) == task
    assert task.version == 1
    assert task.status == "active"
    assert task.branch == "google-login"
    assert task.assistant == "claude-code"
    assert task.next == "Store the refresh token"
    assert task.done == ""


def test_tasks_survive_a_restart(recall_home):
    with Store() as first:
        task = make_task(first)
    with Store() as second:
        assert second.get_task(task.id) == task


@pytest.mark.parametrize("values", [{"title": " "}, {"goal": ""}])
def test_new_task_needs_title_and_goal(store, values):
    with pytest.raises(RecallError, match="needs a"):
        make_task(store, **values)


def test_update_changes_only_the_given_fields(store):
    task = make_task(store, next="Write the callback route")

    updated = store.update_task(task.id, 1, LOGIN, "codex", done="Callback route", next="Tests")

    assert updated.version == 2
    assert updated.assistant == "codex"
    assert (updated.done, updated.next) == ("Callback route", "Tests")
    assert (updated.title, updated.goal) == (task.title, task.goal)
    assert updated.created_at == task.created_at
    assert updated.updated_at > task.updated_at


@pytest.mark.parametrize(
    ("old", "new", "kept"),
    [
        (
            "Library X: not async",
            "Library Y: too slow",
            "Library X: not async\nLibrary Y: too slow",
        ),
        ("", "Library X", "Library X"),
        ("Library X", "", "Library X"),
        # The old text is sent again, with more, with other line breaks, or only in part.
        ("- X\n- Y", "- X\n- Y\n- Z", "- X\n- Y\n- Z"),
        ("X is not async", "X is not\nasync", "X is not async"),
        ("- X\n- Y", "- Y", "- X\n- Y"),
        ("Tried port 80", "Tried port 8000", "Tried port 80\nTried port 8000"),
        ("Tried port 8000", "Tried port 80", "Tried port 8000\nTried port 80"),
    ],
)
def test_failed_attempts_are_added_and_never_lost(store, old, new, kept):
    task = make_task(store, failed=old)
    assert store.update_task(task.id, 1, LOGIN, "codex", failed=new).failed == kept


def test_update_from_an_old_version_is_refused(store):
    task = make_task(store)
    newer = store.update_task(task.id, 1, LOGIN, "codex", done="Written by Codex")

    with pytest.raises(StaleTask) as refused:
        store.update_task(task.id, 1, LOGIN, "claude-code", done="Written by Claude")

    assert refused.value.current == newer
    assert store.get_task(task.id) == newer


def test_task_follows_the_work_to_a_new_branch(store):
    task = make_task(store, MAIN)
    assert store.update_task(task.id, 1, LOGIN, "claude-code").branch == "google-login"


def test_task_cannot_be_updated_from_another_project(store):
    task = make_task(store)
    with pytest.raises(RecallError, match="belongs to"):
        store.update_task(task.id, 1, OTHER, "codex", done="Oops")


def test_bad_status_is_refused(store):
    with pytest.raises(RecallError, match="active, paused, done"):
        make_task(store, status="finished")


def test_unknown_field_is_refused(store):
    with pytest.raises(TypeError, match="version"):
        make_task(store, version="9")


def test_list_is_newest_first_and_hides_done(store):
    first = make_task(store, title="First")
    second = make_task(store, title="Second")
    finished = make_task(store, title="Finished", status="done")
    elsewhere = make_task(store, OTHER, title="Elsewhere")
    store.update_task(first.id, 1, LOGIN, "codex")

    def ids(**options):
        return [task.id for task in store.list_tasks(**options)]

    assert ids(project="/code/shop") == [first.id, second.id]
    assert ids() == [first.id, elsewhere.id, second.id]
    assert finished.id in ids(include_done=True)


def test_delete(store):
    task = make_task(store)
    store.delete_task(task.id)

    with pytest.raises(TaskNotFound):
        store.get_task(task.id)
    with pytest.raises(TaskNotFound):
        store.delete_task(task.id)


def test_deleting_a_task_deletes_its_checks(store):
    first, second = make_task(store), make_task(store)
    for task in (first, second):
        store.add_check(task.id, 1, "codex", "claude-code", "wrong", "The route is missing")
    store.delete_task(first.id)
    assert [check.task_id for check in store.list_checks()] == [second.id]


def test_only_this_user_can_open_the_file(store, recall_home):
    make_task(store)
    assert stat.S_IMODE(recall_home.stat().st_mode) == 0o700
    files = list(recall_home.iterdir())
    assert "recall.db-wal" in [file.name for file in files]
    assert {stat.S_IMODE(file.stat().st_mode) for file in files} == {0o600}


def update_recall(monkeypatch, migration, breaking=False):
    """Let a newer Recall open the database once, and then go on with this one."""
    newer = [*store_module.MIGRATIONS, migration]
    with monkeypatch.context() as patch:
        patch.setattr(store_module, "MIGRATIONS", newer)
        if breaking:
            patch.setattr(store_module, "OLDEST_COMPATIBLE", len(newer))
        Store().close()


def test_an_open_session_keeps_working_after_an_update(store, monkeypatch):
    """The newer Recall adds a column to every table, and the older code uses all of them."""
    names = "tasks checks log paused_projects facts old_facts fact_loads task_index progress"
    columns = [f"ALTER TABLE {name} ADD COLUMN extra TEXT DEFAULT 'new'" for name in names.split()]
    before = make_task(store)
    update_recall(monkeypatch, "; ".join([*columns, "CREATE TABLE extra (id INTEGER)"]))

    with Store() as older:
        task = older.update_task(before.id, 1, LOGIN, "codex", done="Route")
        assert older.list_tasks() == [task]
        older.index_task(task, "google login")
        assert older.match_tasks(None, ["google"], every_word=True) == [task.id]
        older.add_check(task.id, 1, "codex", "claude-code", "correct", None)
        assert len(older.list_checks()) == 1
        older.add_log(LOGIN, "codex", "s", "prompt", "Hello")
        assert [each.text for each in older.list_log(LOGIN.project, 5)] == ["Hello"]
        older.set_paused(LOGIN.project, True)
        assert older.is_paused(LOGIN.project)
        fact = older.add_fact(None, "codex", "Use uv", "The user said so")
        older.replace_fact(fact.id, None, "codex", "Use uv, not pip", "The user said so")
        assert [each.text for each in older.list_facts(LOGIN.project)] == ["Use uv, not pip"]
        assert [each.text for each in older.old_facts(fact.id)] == ["Use uv"]
        older.note_facts_loaded("codex")
        assert older.facts_loaded("codex")
        for steps in (0, 1):
            with older.progress("s", LOGIN) as progress:
                assert progress.steps == steps
                progress.steps += 1
        # The older code must not take the database back to its own version.
        [version] = older.db.execute("PRAGMA user_version").fetchone()
        assert version == len(store_module.MIGRATIONS) + 1


def test_older_code_leaves_a_database_alone_that_it_cannot_use(recall_home, monkeypatch):
    update_recall(monkeypatch, "DROP TABLE checks", breaking=True)
    with pytest.raises(OutdatedRecall, match="Install the latest"):
        Store()


def test_failed_migration_leaves_nothing_half_done(recall_home, monkeypatch):
    with Store() as store:
        task = make_task(store)
    broken = "CREATE TABLE extra (id INTEGER); INSERT INTO missing VALUES (1);"
    with monkeypatch.context() as patch:
        patch.setattr(store_module, "MIGRATIONS", [*store_module.MIGRATIONS, broken])
        with pytest.raises(sqlite3.OperationalError):
            Store()
    with Store() as store:
        assert store.get_task(task.id) == task
        tables = store.db.execute("SELECT name FROM sqlite_master WHERE name = 'extra'")
        assert tables.fetchall() == []


def test_snapshot_is_replaced_on_every_save(store):
    task = store.create_task(LOGIN, "codex", snapshot="{}", title="Login", goal="Sign in")
    assert task.snapshot == "{}"
    assert store.update_task(task.id, 1, LOGIN, "codex", snapshot=None).snapshot is None


def test_older_database_is_upgraded_and_keeps_its_tasks(recall_home):
    recall_home.mkdir()
    old = sqlite3.connect(recall_home / "recall.db")
    old.executescript(store_module.MIGRATIONS[0] + "PRAGMA user_version = 1;")
    old.execute(
        "INSERT INTO tasks (project, folder, title, goal, assistant, created_at, updated_at)"
        " VALUES ('/p', '/p', 'Old task', 'g', 'codex', 't', 't')"
    )
    old.commit()
    old.close()
    with Store() as store:
        assert [task.title for task in store.list_tasks()] == ["Old task"]


def write_many(barrier, count):
    barrier.wait()
    with Store() as store:
        for number in range(count):
            make_task(store, title=f"Task {number}")


def update_until_done(barrier, task_id, count):
    """Add one to a counter in the record `count` times, retrying when refused."""
    barrier.wait()
    with Store() as store:
        for _ in range(count):
            task = store.get_task(task_id)
            while True:
                try:
                    store.update_task(
                        task.id, task.version, LOGIN, "codex", done=str(int(task.done) + 1)
                    )
                    break
                except StaleTask as stale:
                    task = stale.current


def run_together(target, *args):
    context = multiprocessing.get_context("spawn")
    barrier = context.Barrier(2)
    workers = [context.Process(target=target, args=(barrier, *args)) for _ in range(2)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(60)
    assert [worker.exitcode for worker in workers] == [0, 0]


def test_two_processes_can_write_at_once(recall_home):
    """Both also race to create the file and its tables."""
    run_together(write_many, 100)
    with Store() as store:
        assert len(store.list_tasks()) == 200


def test_no_update_is_lost_between_two_processes(recall_home):
    with Store() as store:
        task = make_task(store, done="0")
    run_together(update_until_done, task.id, 50)
    with Store() as store:
        assert store.get_task(task.id).done == "100"
