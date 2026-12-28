"""The core of Recall: the one place that reads and writes the SQLite file.

The tools, hooks and terminal commands all go through `Store`, so the rules that keep
the data safe live here and nowhere else.
"""

import os
import re
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, fields
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from recall.secrets import mask

STATUSES = ("active", "paused", "done")

# How long a process waits when the other assistant is writing at the same moment.
BUSY_TIMEOUT_MS = 5000

LOG_DAYS = 14
MAX_LOG_TEXT = 20_000
MAX_FACT_TEXT = 500
MAX_EVIDENCE = 300
# The parts of a how-to and the most characters each may have. The first two are loaded in every
# session, so they are short. The rest is only read when the how-to is used.
HOWTO_FIELDS = {
    "name": 80,
    "when_to_use": 200,
    "steps": 4000,
    "how_to_check": 1000,
    "pitfalls": 2000,
    "evidence": MAX_EVIDENCE,
}

# Each entry moves the database forward by one version. To change the tables, add a new
# entry at the end. Never edit an old one, because existing files have already run it.
#
# A session that was open during an update keeps running the older code on the new tables. So
# only add things: tables, indexes, and columns that may be empty or have a default. If older
# code could fail or do harm on the new tables, also raise OLDEST_COMPATIBLE.
MIGRATIONS = [
    """
    CREATE TABLE tasks (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        project     TEXT NOT NULL,
        folder      TEXT NOT NULL,
        branch      TEXT,
        title       TEXT NOT NULL,
        goal        TEXT NOT NULL,
        done        TEXT NOT NULL DEFAULT '',
        next        TEXT NOT NULL DEFAULT '',
        failed      TEXT NOT NULL DEFAULT '',
        how_to_test TEXT NOT NULL DEFAULT '',
        status      TEXT NOT NULL DEFAULT 'active'
                    CHECK (status IN ('active', 'paused', 'done')),
        version     INTEGER NOT NULL DEFAULT 1,
        assistant   TEXT NOT NULL,
        created_at  TEXT NOT NULL,
        updated_at  TEXT NOT NULL
    );
    CREATE INDEX tasks_by_project ON tasks (project, status);
    """,
    # The state of the project when the task was last saved, as JSON from git.Snapshot.
    "ALTER TABLE tasks ADD COLUMN snapshot TEXT",
    # What the assistant that resumed a task thought of the record it was given.
    """
    CREATE TABLE checks (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id    INTEGER NOT NULL,
        version    INTEGER NOT NULL,
        author     TEXT NOT NULL,
        checker    TEXT NOT NULL,
        verdict    TEXT NOT NULL CHECK (verdict IN ('correct', 'incomplete', 'wrong')),
        note       TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE log (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        session    TEXT NOT NULL,
        assistant  TEXT NOT NULL,
        project    TEXT NOT NULL,
        branch     TEXT,
        kind       TEXT NOT NULL CHECK (kind IN ('prompt', 'reply', 'error')),
        text       TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE INDEX log_by_project ON log (project, created_at);
    CREATE INDEX log_by_time ON log (created_at);
    CREATE TABLE paused_projects (project TEXT PRIMARY KEY);
    """,
    # `facts` holds each fact as it is now, and `old_facts` what it said before. A fact with
    # no project is true everywhere. A forgotten fact stays, but is never given to anyone.
    """
    CREATE TABLE facts (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        project      TEXT,
        text         TEXT NOT NULL,
        version      INTEGER NOT NULL DEFAULT 1,
        assistant    TEXT NOT NULL,
        created_at   TEXT NOT NULL,
        updated_at   TEXT NOT NULL,
        forgotten_at TEXT
    );
    CREATE INDEX facts_by_project ON facts (project);
    CREATE TABLE old_facts (
        fact_id    INTEGER NOT NULL,
        version    INTEGER NOT NULL,
        project    TEXT,
        text       TEXT NOT NULL,
        assistant  TEXT NOT NULL,
        saved_at   TEXT NOT NULL,
        PRIMARY KEY (fact_id, version)
    )
    """,
    # When each assistant last started a session with the facts, so `recall doctor` can tell.
    "CREATE TABLE fact_loads (assistant TEXT PRIMARY KEY, loaded_at TEXT NOT NULL)",
    # What search needs to find tasks. Both are made from the tasks and can be rebuilt at any
    # time. `task_words` is SQLite's own word index (FTS5), where "porter" lets "fixed" find
    # "fixes". `task_index` says which version of a task was indexed, and holds its vector.
    """
    CREATE VIRTUAL TABLE task_words USING fts5(text, tokenize = 'porter unicode61');
    CREATE TABLE task_index (
        task_id INTEGER PRIMARY KEY,
        version INTEGER NOT NULL,
        model   TEXT,
        vector  BLOB
    )
    """,
    # Why a fact is believed. Empty for what was saved before Recall asked for it.
    """
    ALTER TABLE facts ADD COLUMN evidence TEXT NOT NULL DEFAULT '';
    ALTER TABLE old_facts ADD COLUMN evidence TEXT NOT NULL DEFAULT ''
    """,
    # How far each session is ahead of its task record. See progress.py.
    """
    CREATE TABLE progress (
        session    TEXT NOT NULL,
        project    TEXT NOT NULL,
        folder     TEXT NOT NULL,
        task_id    INTEGER,
        snapshot   TEXT,
        steps      INTEGER NOT NULL DEFAULT 0,
        reminded   INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (session, project)
    )
    """,
    # When a session saved, finished or resumed a task. With this, the log of a task can be told
    # from other chat on the same branch. See worklog.py.
    """
    CREATE TABLE session_links (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        session    TEXT NOT NULL,
        task_id    INTEGER NOT NULL,
        kind       TEXT NOT NULL CHECK (kind IN ('saved', 'finished', 'resumed')),
        created_at TEXT NOT NULL
    )
    """,
    # How-tos work like facts: `howtos` holds each one as it is now, `old_howtos` what it said
    # before, no project means every project, and a forgotten one stays but is never given out.
    """
    CREATE TABLE howtos (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        project      TEXT,
        name         TEXT NOT NULL,
        when_to_use  TEXT NOT NULL,
        steps        TEXT NOT NULL,
        how_to_check TEXT NOT NULL,
        pitfalls     TEXT NOT NULL DEFAULT '',
        evidence     TEXT NOT NULL,
        version      INTEGER NOT NULL DEFAULT 1,
        assistant    TEXT NOT NULL,
        created_at   TEXT NOT NULL,
        updated_at   TEXT NOT NULL,
        forgotten_at TEXT
    );
    CREATE INDEX howtos_by_project ON howtos (project);
    CREATE TABLE old_howtos (
        howto_id     INTEGER NOT NULL,
        version      INTEGER NOT NULL,
        project      TEXT,
        name         TEXT NOT NULL,
        when_to_use  TEXT NOT NULL,
        steps        TEXT NOT NULL,
        how_to_check TEXT NOT NULL,
        pitfalls     TEXT NOT NULL,
        evidence     TEXT NOT NULL,
        assistant    TEXT NOT NULL,
        saved_at     TEXT NOT NULL,
        PRIMARY KEY (howto_id, version)
    )
    """,
    # What each task record said before it was changed. SQLite itself fills and empties this with
    # triggers, so it also works when a session that was open during the update saves or deletes
    # a task with older code. A new column in `tasks` that an undo should bring back needs one
    # here too, and a new trigger.
    """
    CREATE TABLE old_tasks (
        id          INTEGER NOT NULL,
        version     INTEGER NOT NULL,
        project     TEXT NOT NULL,
        folder      TEXT NOT NULL,
        branch      TEXT,
        title       TEXT NOT NULL,
        goal        TEXT NOT NULL,
        done        TEXT NOT NULL,
        next        TEXT NOT NULL,
        failed      TEXT NOT NULL,
        how_to_test TEXT NOT NULL,
        status      TEXT NOT NULL,
        assistant   TEXT NOT NULL,
        created_at  TEXT NOT NULL,
        updated_at  TEXT NOT NULL,
        snapshot    TEXT,
        replaced_at TEXT NOT NULL,
        PRIMARY KEY (id, version)
    );
    CREATE TRIGGER keep_old_task AFTER UPDATE ON tasks WHEN new.version != old.version
    BEGIN
        INSERT INTO old_tasks VALUES (
            old.id, old.version, old.project, old.folder, old.branch, old.title, old.goal,
            old.done, old.next, old.failed, old.how_to_test, old.status, old.assistant,
            old.created_at, old.updated_at, old.snapshot,
            strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')
        );
    END;
    CREATE TRIGGER delete_old_tasks AFTER DELETE ON tasks
    BEGIN
        DELETE FROM old_tasks WHERE id = old.id;
    END;
    """,
    # A fact that was true and then stopped being true. `true_until` is when it stopped, as exact
    # as anyone knows, and `ended_at` is when Recall was told. An ended fact has `forgotten_at` as
    # well, so that a session with older code, which only knows that column, never gives it out as
    # current. A fact that was only forgotten has no `ended_at`.
    """
    ALTER TABLE facts ADD COLUMN ended_at TEXT;
    ALTER TABLE facts ADD COLUMN true_until TEXT NOT NULL DEFAULT '';
    ALTER TABLE facts ADD COLUMN end_evidence TEXT NOT NULL DEFAULT '';
    ALTER TABLE facts ADD COLUMN replaced_by INTEGER
    """,
]


# Older code may use the database if it knows at least this many migrations. After a change that
# it cannot work with, set this to the new number of migrations.
OLDEST_COMPATIBLE = 0


@dataclass(frozen=True)
class Location:
    """Where work happens. `branch` is None outside Git or when no branch is checked out."""

    project: str
    folder: str
    branch: str | None


@dataclass(frozen=True)
class Task:
    """One row of the tasks table. The field names are the column names.

    `updated_at` is when these notes were written. Going back to an earlier version brings its
    time back too, because the log and Git have to be compared with the moment of the notes.
    """

    id: int
    project: str
    folder: str
    branch: str | None
    title: str
    goal: str
    done: str
    next: str
    failed: str
    how_to_test: str
    status: str
    version: int
    assistant: str
    created_at: str
    updated_at: str
    snapshot: str | None


@dataclass(frozen=True)
class OldTask(Task):
    """What a task record said until `replaced_at`."""

    replaced_at: str


@dataclass(frozen=True)
class Check:
    """One verdict on a record. `author` wrote the record and `checker` resumed from it."""

    id: int
    task_id: int
    version: int
    author: str
    checker: str
    verdict: str
    note: str
    created_at: str


@dataclass(frozen=True)
class LogEntry:
    """One prompt, reply or error. `session` tells the assistant's sessions apart."""

    id: int
    session: str
    assistant: str
    project: str
    branch: str | None
    kind: str
    text: str
    created_at: str


@dataclass(frozen=True)
class SessionLink:
    """A session worked on a task at this moment. `kind` is saved, finished or resumed."""

    session: str
    task_id: int
    kind: str
    created_at: str


@dataclass(frozen=True)
class Fact:
    """Something that stays true between tasks. `project` is None if it is true everywhere.

    `updated_at` is when the present text and evidence were saved. `evidence` is empty if the
    fact is older than that field.

    If `ended_at` is set, it was true once and is kept as history. `true_until` is a day, a month
    or a year, or empty if nobody knows. `replaced_by` is the fact that is true instead.
    """

    id: int
    project: str | None
    text: str
    version: int
    assistant: str
    created_at: str
    updated_at: str
    forgotten_at: str | None
    evidence: str
    ended_at: str | None
    true_until: str
    end_evidence: str
    replaced_by: int | None


@dataclass(frozen=True)
class OldFact:
    """What a fact said before it was corrected."""

    fact_id: int
    version: int
    project: str | None
    text: str
    assistant: str
    saved_at: str
    evidence: str


@dataclass(frozen=True)
class Howto:
    """Steps that worked, to repeat them. `project` is None if they work everywhere."""

    id: int
    project: str | None
    name: str
    when_to_use: str
    steps: str
    how_to_check: str
    pitfalls: str
    evidence: str
    version: int
    assistant: str
    created_at: str
    updated_at: str
    forgotten_at: str | None


@dataclass(frozen=True)
class OldHowto:
    """What a how-to said before it was changed."""

    howto_id: int
    version: int
    project: str | None
    name: str
    when_to_use: str
    steps: str
    how_to_check: str
    pitfalls: str
    evidence: str
    assistant: str
    saved_at: str


@dataclass
class Progress:
    """What a session did since it last saved its task.

    `steps` counts the tool calls that changed files, and `reminded` is what that count was at
    the last reminder. `snapshot` is a quick one from Git, to see the next change.
    """

    task_id: int | None = None
    snapshot: str | None = None
    steps: int = 0
    reminded: int = 0


# The fields an assistant writes. Recall fills in all the others itself.
ASSISTANT_FIELDS = ("title", "goal", "done", "next", "failed", "how_to_test", "status")
# What going back to an earlier version brings back: all that a save can change.
SAVED_FIELDS = (*ASSISTANT_FIELDS, "folder", "branch", "assistant", "snapshot", "updated_at")


class RecallError(Exception):
    """A problem worth explaining to whoever is using Recall."""


class OutdatedRecall(RecallError):
    """A newer Recall changed the database in a way that this one cannot work with."""


class TaskNotFound(RecallError):
    pass


class FactNotFound(RecallError):
    pass


class HowtoNotFound(RecallError):
    pass


class StaleTask(RecallError):
    """Someone else saved the task first. `current` is the newer record."""

    def __init__(self, current: Task):
        super().__init__(f"Task {current.id} has moved on to version {current.version}.")
        self.current = current


def now(days_ago: int = 0) -> str:
    """The time in UTC, in a fixed-width format, so sorting the text sorts by time."""
    time = datetime.now(UTC) - timedelta(days=days_ago)
    return time.isoformat(timespec="microseconds")


def default_path() -> Path:
    home = os.environ.get("RECALL_HOME")
    return (Path(home) if home else Path.home() / ".recall") / "recall.db"


class Store:
    def __init__(self, path: Path | None = None):
        self.path = path or default_path()
        _create_private_file(self.path)
        # isolation_level=None means every statement is saved at once. Without it, Python
        # leaves a write open until commit(), and the other assistant would be locked out.
        self.db = sqlite3.connect(self.path, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
        # Overwrite deleted text with zeros, so it does not linger in the file.
        self.db.execute("PRAGMA secure_delete = ON")
        _use_write_ahead_log(self.db)
        _migrate(self.db)
        self._delete_old_log()

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def create_task(
        self, location: Location, assistant: str, snapshot: str | None = None, **values: str
    ) -> Task:
        """Start a record. `title` and `goal` are required, the other fields are optional."""
        values = _checked(values)
        for name in ("title", "goal"):
            if not values.get(name, "").strip():
                raise RecallError(f"A new task needs a {name}.")
        created = now()
        row = {
            **values,
            "project": location.project,
            "folder": location.folder,
            "branch": location.branch,
            "assistant": assistant,
            "snapshot": snapshot,
            "created_at": created,
            "updated_at": created,
        }
        columns = ", ".join(row)
        slots = ", ".join(f":{name}" for name in row)
        cursor = self.db.execute(f"INSERT INTO tasks ({columns}) VALUES ({slots})", row)
        return self.get_task(cursor.lastrowid)

    def update_task(
        self,
        task_id: int,
        version: int,
        location: Location,
        assistant: str,
        snapshot: str | None = None,
        **values: str,
    ) -> Task:
        """Change only the fields given, if `version` is still the newest one.

        A given field replaces the old text, except that `failed` is added to it. An assistant
        often sends only its latest failure, and a lost one may be tried again.

        The version check and the write are one SQL statement. If they were two, the other
        assistant could save between them and its update would be lost.
        """
        values = _checked(values)
        for name in ("title", "goal"):
            if name in values and not values[name].strip():
                raise RecallError(f"The {name} cannot be empty.")
        task = self.get_task(task_id)
        if task.project != location.project:
            raise RecallError(
                f"Task {task_id} belongs to {task.project}, not to {location.project}."
            )
        if "failed" in values:
            values["failed"] = _add_note(task.failed, values["failed"])
        row = {
            **values,
            "folder": location.folder,
            "branch": location.branch,
            "assistant": assistant,
            "snapshot": snapshot,
            "updated_at": now(),
        }
        changes = ", ".join(f"{name} = :{name}" for name in row)
        cursor = self.db.execute(
            f"UPDATE tasks SET {changes}, version = version + 1 "
            "WHERE id = :task_id AND version = :expected_version",
            {**row, "task_id": task_id, "expected_version": version},
        )
        current = self.get_task(task_id)
        if cursor.rowcount == 0:
            raise StaleTask(current)
        return current

    def undo_task(self, task_id: int, version: int, back_to: int) -> Task:
        """Make the record say again what it said in version `back_to`, if `version` is the newest.

        This adds a version like any other save, so an undo can be undone in the same way.
        """
        with self._transaction():
            current = self.get_task(task_id)
            if current.version != version:
                raise StaleTask(current)
            if back_to == version:
                raise RecallError(f"Task {task_id} is already at version {version}.")
            changes = ", ".join(f"{name} = old.{name}" for name in SAVED_FIELDS)
            cursor = self.db.execute(
                f"UPDATE tasks SET {changes}, version = tasks.version + 1 FROM old_tasks AS old "
                "WHERE tasks.id = :id AND old.id = :id AND old.version = :back_to",
                {"id": task_id, "back_to": back_to},
            )
            if cursor.rowcount == 0:
                raise RecallError(
                    f"Recall has no version {back_to} of task {task_id}. Versions that were "
                    "replaced before Recall could undo are not kept."
                )
            return self.get_task(task_id)

    def old_tasks(self, task_id: int) -> list[OldTask]:
        """What a task record said before, newest first."""
        rows = self.db.execute(
            "SELECT * FROM old_tasks WHERE id = ? ORDER BY version DESC", (task_id,)
        )
        return [_from_row(OldTask, row) for row in rows]

    def get_task(self, task_id: int) -> Task:
        row = self.db.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            raise TaskNotFound(f"There is no task {task_id}.")
        return _from_row(Task, row)

    def list_tasks(self, project: str | None = None, include_done: bool = False) -> list[Task]:
        """Tasks with the most recently updated first, from every project unless one is given."""
        rows = self.db.execute(
            """
            SELECT * FROM tasks
            WHERE (:project IS NULL OR project = :project)
              AND (:include_done OR status != 'done')
            ORDER BY updated_at DESC, id DESC
            """,
            {"project": project, "include_done": include_done},
        )
        return [_from_row(Task, row) for row in rows]

    def delete_task(self, task_id: int) -> None:
        """Delete a task and everything said about it. A trigger deletes its old versions."""
        with self._transaction():
            if self.db.execute("DELETE FROM tasks WHERE id = ?", (task_id,)).rowcount == 0:
                raise TaskNotFound(f"There is no task {task_id}.")
            self.db.execute("DELETE FROM checks WHERE task_id = ?", (task_id,))
            self.db.execute("DELETE FROM session_links WHERE task_id = ?", (task_id,))
            self._remove_from_index(task_id)

    def tasks_to_index(self, project: str | None, model: str | None) -> list[Task]:
        """Tasks that changed since they were indexed, or have no vector of `model` yet."""
        rows = self.db.execute(
            """
            SELECT tasks.* FROM tasks LEFT JOIN task_index ON task_id = tasks.id
            WHERE (:project IS NULL OR project = :project)
              AND (task_id IS NULL OR task_index.version != tasks.version
                   OR (:model IS NOT NULL AND model IS NOT :model))
            ORDER BY updated_at DESC, tasks.id DESC
            """,
            {"project": project, "model": model},
        )
        return [_from_row(Task, row) for row in rows]

    def index_task(
        self, task: Task, words: str, model: str | None = None, vector: bytes | None = None
    ) -> None:
        """Make a task searchable, unless it was changed or deleted in the meantime."""
        with self._transaction():
            current = self.db.execute(
                "SELECT 1 FROM tasks WHERE id = ? AND version = ?", (task.id, task.version)
            )
            if current.fetchone() is None:
                return
            self._remove_from_index(task.id)
            self.db.execute("INSERT INTO task_words (rowid, text) VALUES (?, ?)", (task.id, words))
            self.db.execute(
                "INSERT INTO task_index (task_id, version, model, vector) VALUES (?, ?, ?, ?)",
                (task.id, task.version, model, vector),
            )

    def match_tasks(self, project: str | None, words: list[str], every_word: bool) -> list[int]:
        """Ids of the tasks that contain the words, the best match first."""
        if not words:
            return []
        rows = self.db.execute(
            """
            SELECT tasks.id FROM task_words JOIN tasks ON tasks.id = task_words.rowid
            WHERE task_words MATCH :query AND (:project IS NULL OR project = :project)
            ORDER BY bm25(task_words), tasks.id DESC
            """,
            {"query": word_query(words, every_word), "project": project},
        )
        return [row["id"] for row in rows]

    def load_vector_functions(self) -> None:
        """Add sqlite-vec, which lets SQL compare vectors, to this connection."""
        import sqlite_vec

        self.db.enable_load_extension(True)
        try:
            sqlite_vec.load(self.db)
        finally:
            self.db.enable_load_extension(False)

    def task_distances(self, project: str | None, model: str, vector: bytes) -> dict[int, float]:
        """How far each task is from `vector`. Call `load_vector_functions` first.

        This compares every task, which takes about 10 milliseconds for 10,000 of them.
        """
        rows = self.db.execute(
            """
            SELECT tasks.id, vec_distance_cosine(vector, :vector) AS distance
            FROM task_index JOIN tasks ON tasks.id = task_id
            WHERE model = :model AND (:project IS NULL OR project = :project)
            """,
            {"vector": vector, "model": model, "project": project},
        )
        return {row["id"]: row["distance"] for row in rows}

    def add_check(
        self, task_id: int, version: int, author: str, checker: str, verdict: str, note: str | None
    ) -> None:
        self.db.execute(
            "INSERT INTO checks (task_id, version, author, checker, verdict, note, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (task_id, version, author, checker, verdict, mask(note or ""), now()),
        )

    def list_checks(self) -> list[Check]:
        """Every verdict, newest first."""
        rows = self.db.execute("SELECT * FROM checks ORDER BY id DESC")
        return [_from_row(Check, row) for row in rows]

    def add_log(
        self, location: Location, assistant: str, session: str, kind: str, text: str
    ) -> None:
        """Log one prompt, reply or error, unless the log is paused for this project."""
        # Mask before cutting. The other way round, half a key could be left at the cut.
        text = mask(text)
        if len(text) > MAX_LOG_TEXT:
            text = text[:MAX_LOG_TEXT] + f"\n[cut, {len(text) - MAX_LOG_TEXT} more characters]"
        self.db.execute(
            """
            INSERT INTO log (session, assistant, project, branch, kind, text, created_at)
            SELECT ?, ?, ?, ?, ?, ?, ?
            WHERE NOT EXISTS (SELECT 1 FROM paused_projects WHERE project = ?)
            """,
            (session, assistant, location.project, location.branch, kind, text, now())
            + (location.project,),
        )

    def list_log(self, project: str, limit: int | None = None) -> list[LogEntry]:
        """The latest entries of a project, or all of them, oldest first."""
        rows = self.db.execute(
            "SELECT * FROM log WHERE project = ? ORDER BY id DESC LIMIT ?",
            (project, -1 if limit is None else limit),
        ).fetchall()
        return [_from_row(LogEntry, row) for row in reversed(rows)]

    def link_session(self, session: str, task: Task, resumed: bool = False) -> None:
        """Note that a session just saved or resumed a task."""
        kind = "resumed" if resumed else "finished" if task.status == "done" else "saved"
        self.db.execute(
            "INSERT INTO session_links (session, task_id, kind, created_at) VALUES (?, ?, ?, ?)",
            (session, task.id, kind, now()),
        )

    def session_links(self, project: str) -> list[SessionLink]:
        """Which sessions worked on the tasks of a project, oldest first."""
        rows = self.db.execute(
            """
            SELECT session_links.* FROM session_links JOIN tasks ON tasks.id = task_id
            WHERE project = ? ORDER BY session_links.id
            """,
            (project,),
        )
        return [_from_row(SessionLink, row) for row in rows]

    def has_log(self, project: str, assistant: str) -> bool:
        found = self.db.execute(
            "SELECT 1 FROM log WHERE project = ? AND assistant = ? LIMIT 1", (project, assistant)
        )
        return found.fetchone() is not None

    def last_logged(self, assistant: str) -> str | None:
        """When an assistant last logged anything, in any project."""
        found = self.db.execute("SELECT max(created_at) FROM log WHERE assistant = ?", (assistant,))
        return found.fetchone()[0]

    def delete_log(self, project: str) -> int:
        """Delete a project's whole log, and return how many entries there were."""
        return self.db.execute("DELETE FROM log WHERE project = ?", (project,)).rowcount

    def set_paused(self, project: str, paused: bool) -> None:
        if paused:
            self.db.execute(
                "INSERT OR IGNORE INTO paused_projects (project) VALUES (?)", (project,)
            )
        else:
            self.db.execute("DELETE FROM paused_projects WHERE project = ?", (project,))

    def is_paused(self, project: str) -> bool:
        found = self.db.execute("SELECT 1 FROM paused_projects WHERE project = ?", (project,))
        return found.fetchone() is not None

    @contextmanager
    def progress(self, session: str, location: Location) -> Iterator[Progress]:
        """Read the progress of a session in one project, and save what the caller changes.

        Tools can run side by side, so nobody else may write in between.
        """
        with self._transaction():
            self.db.execute("DELETE FROM progress WHERE updated_at < ?", (now(days_ago=LOG_DAYS),))
            row = self.db.execute(
                "SELECT * FROM progress WHERE session = ? AND project = ?",
                (session, location.project),
            ).fetchone()
            progress = Progress()
            if row:
                progress = Progress(**{each.name: row[each.name] for each in fields(Progress)})
                if row["folder"] != location.folder:
                    progress.snapshot = None  # It is about another worktree.
            yield progress
            self.db.execute(
                "INSERT OR REPLACE INTO progress "
                "(session, project, folder, task_id, snapshot, steps, reminded, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (session, location.project, location.folder, progress.task_id)
                + (progress.snapshot, progress.steps, progress.reminded, now()),
            )

    def add_fact(self, project: str | None, assistant: str, text: str, evidence: str) -> Fact:
        """Save a new fact. If one already says exactly this, only its evidence is replaced."""
        text, evidence = fact_text(text), fact_evidence(evidence)
        with self._transaction():
            same = self._same_fact(project, text)
            if same is None:
                return self._insert_fact(project, assistant, text, evidence)
            if same.evidence != evidence:
                self._replace_fact(same.id, project, assistant, text, evidence)
            return self.get_fact(same.id)

    def replace_fact(
        self, fact_id: int, project: str | None, assistant: str, text: str, evidence: str
    ) -> Fact:
        """Change what a fact says and why, and keep what it said before.

        Unlike a task, this asks for no version. If both assistants change a fact at the same
        moment, the last one wins and the other text is still in `old_facts`.
        """
        text, evidence = fact_text(text), fact_evidence(evidence)
        with self._transaction():
            self.current_fact(fact_id)
            self._replace_fact(fact_id, project, assistant, text, evidence)
            return self.get_fact(fact_id)

    def end_fact(
        self,
        fact_id: int,
        assistant: str,
        true_until: str,
        evidence: str,
        new_text: str | None = None,
    ) -> Fact:
        """Keep a fact as history, because it stopped being true.

        `new_text` is what is true instead. It becomes a fact of its own, for the same projects,
        in the same step, so that no session starts with both or with neither. Ending a fact again
        corrects its date and evidence, or adds what replaced it.
        """
        true_until, evidence = end_date(true_until), fact_evidence(evidence)
        with self._transaction():
            fact = self.known_fact(fact_id)
            text = replacement_text(fact, new_text)
            ended = now()
            self.db.execute(
                "UPDATE facts SET forgotten_at = ?, ended_at = ?, true_until = ?, "
                "end_evidence = ? WHERE id = ?",
                (ended, ended, true_until or fact.true_until, evidence, fact_id),
            )
            if text:
                newer = self._same_fact(fact.project, text) or self._insert_fact(
                    fact.project, assistant, text, evidence
                )
                self.db.execute(
                    "UPDATE facts SET replaced_by = ? WHERE id = ?", (newer.id, fact_id)
                )
            return self.get_fact(fact_id)

    def forget_fact(self, fact_id: int) -> Fact:
        """Stop using a fact, also as history. The row stays, so a mistake can be looked up."""
        with self._transaction():
            fact = self.known_fact(fact_id)
            self.db.execute(
                "UPDATE facts SET forgotten_at = ?, ended_at = NULL WHERE id = ?", (now(), fact_id)
            )
        return fact

    def delete_fact(self, fact_id: int) -> None:
        """Delete a fact and everything it said before."""
        with self._transaction():
            if self.db.execute("DELETE FROM facts WHERE id = ?", (fact_id,)).rowcount == 0:
                raise FactNotFound(f"There is no fact {fact_id}.")
            self.db.execute("DELETE FROM old_facts WHERE fact_id = ?", (fact_id,))
            self.db.execute("UPDATE facts SET replaced_by = NULL WHERE replaced_by = ?", (fact_id,))

    def get_fact(self, fact_id: int) -> Fact:
        row = self.db.execute("SELECT * FROM facts WHERE id = ?", (fact_id,)).fetchone()
        if row is None:
            raise FactNotFound(f"There is no fact {fact_id}.")
        return _from_row(Fact, row)

    def list_facts(self, project: str) -> list[Fact]:
        """What is true in a project: its own facts first, then the ones true everywhere."""
        rows = self.db.execute(
            """
            SELECT * FROM facts
            WHERE (project = ? OR project IS NULL) AND forgotten_at IS NULL
            ORDER BY project IS NULL, updated_at DESC, id DESC
            """,
            (project,),
        )
        return [_from_row(Fact, row) for row in rows]

    def list_ended_facts(self, project: str) -> list[Fact]:
        """What was true in a project or everywhere, and is not any more, the last ended first."""
        rows = self.db.execute(
            """
            SELECT * FROM facts
            WHERE (project = ? OR project IS NULL) AND ended_at IS NOT NULL
            ORDER BY ended_at DESC, id DESC
            """,
            (project,),
        )
        return [_from_row(Fact, row) for row in rows]

    def all_facts(self) -> list[Fact]:
        """Every fact of every project, with the ended and forgotten ones."""
        rows = self.db.execute("SELECT * FROM facts ORDER BY project, id")
        return [_from_row(Fact, row) for row in rows]

    def old_facts(self, fact_id: int) -> list[OldFact]:
        """What a fact said before, newest first."""
        rows = self.db.execute(
            "SELECT * FROM old_facts WHERE fact_id = ? ORDER BY version DESC", (fact_id,)
        )
        return [_from_row(OldFact, row) for row in rows]

    def note_facts_loaded(self, assistant: str) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO fact_loads (assistant, loaded_at) VALUES (?, ?)",
            (assistant, now()),
        )

    def facts_loaded(self, assistant: str) -> str | None:
        """When an assistant last started a session with the facts, in any project."""
        found = self.db.execute(
            "SELECT loaded_at FROM fact_loads WHERE assistant = ?", (assistant,)
        ).fetchone()
        return found["loaded_at"] if found else None

    def _same_fact(self, project: str | None, text: str) -> Fact | None:
        """The current fact that says exactly this."""
        row = self.db.execute(
            "SELECT * FROM facts WHERE project IS ? AND text = ? AND forgotten_at IS NULL",
            (project, text),
        ).fetchone()
        return _from_row(Fact, row) if row else None

    def _insert_fact(self, project: str | None, assistant: str, text: str, evidence: str) -> Fact:
        saved = now()
        cursor = self.db.execute(
            "INSERT INTO facts (project, text, evidence, assistant, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (project, text, evidence, assistant, saved, saved),
        )
        return self.get_fact(cursor.lastrowid)

    def _replace_fact(
        self, fact_id: int, project: str | None, assistant: str, text: str, evidence: str
    ) -> None:
        self.db.execute(
            """
            INSERT INTO old_facts (fact_id, version, project, text, evidence, assistant, saved_at)
            SELECT id, version, project, text, evidence, assistant, updated_at
            FROM facts WHERE id = ?
            """,
            (fact_id,),
        )
        self.db.execute(
            "UPDATE facts SET project = ?, text = ?, evidence = ?, assistant = ?, updated_at = ?, "
            "version = version + 1 WHERE id = ?",
            (project, text, evidence, assistant, now(), fact_id),
        )

    def current_fact(self, fact_id: int) -> Fact:
        """A fact that is true now."""
        fact = self.known_fact(fact_id)
        if fact.ended_at:
            raise RecallError(
                f"Fact {fact_id} is history, because it stopped being true. If it is true again, "
                "save it as a new fact."
            )
        return fact

    def known_fact(self, fact_id: int) -> Fact:
        """A fact that is true now, or was."""
        fact = self.get_fact(fact_id)
        if fact.forgotten_at and not fact.ended_at:
            raise RecallError(f"Fact {fact_id} was forgotten. Save it as a new fact instead.")
        return fact

    def add_howto(self, project: str | None, assistant: str, **values: str) -> Howto:
        """Save a new how-to. Every field is needed, except pitfalls."""
        values = howto_values({**dict.fromkeys(HOWTO_FIELDS, ""), **values})
        with self._transaction():
            self.require_free_name(values["name"], project)
            saved = now()
            row = {
                **values,
                "project": project,
                "assistant": assistant,
                "created_at": saved,
                "updated_at": saved,
            }
            columns = ", ".join(row)
            slots = ", ".join(f":{name}" for name in row)
            cursor = self.db.execute(f"INSERT INTO howtos ({columns}) VALUES ({slots})", row)
            return self.get_howto(cursor.lastrowid)

    def replace_howto(
        self, howto_id: int, project: str | None, assistant: str, **values: str
    ) -> Howto:
        """Change only the fields given, and keep what the how-to said before.

        As with a fact, the last change wins, and the other one is still in `old_howtos`.
        """
        values = howto_values(values)
        with self._transaction():
            old = self.current_howto(howto_id)
            self.require_free_name(values.get("name", old.name), project, except_id=howto_id)
            copied = f"version, project, {', '.join(HOWTO_FIELDS)}, assistant"
            self.db.execute(
                f"INSERT INTO old_howtos (howto_id, {copied}, saved_at) "
                f"SELECT id, {copied}, updated_at FROM howtos WHERE id = ?",
                (howto_id,),
            )
            row = {**values, "project": project, "assistant": assistant, "updated_at": now()}
            changes = ", ".join(f"{name} = :{name}" for name in row)
            self.db.execute(
                f"UPDATE howtos SET {changes}, version = version + 1 WHERE id = :id",
                {**row, "id": howto_id},
            )
            return self.get_howto(howto_id)

    def forget_howto(self, howto_id: int) -> Howto:
        """Stop using a how-to. The row stays, so a mistake can be looked up."""
        with self._transaction():
            howto = self.current_howto(howto_id)
            self.db.execute("UPDATE howtos SET forgotten_at = ? WHERE id = ?", (now(), howto_id))
        return howto

    def delete_howto(self, howto_id: int) -> None:
        """Delete a how-to and everything it said before."""
        with self._transaction():
            if self.db.execute("DELETE FROM howtos WHERE id = ?", (howto_id,)).rowcount == 0:
                raise HowtoNotFound(f"There is no how-to {howto_id}.")
            self.db.execute("DELETE FROM old_howtos WHERE howto_id = ?", (howto_id,))

    def get_howto(self, howto_id: int) -> Howto:
        row = self.db.execute("SELECT * FROM howtos WHERE id = ?", (howto_id,)).fetchone()
        if row is None:
            raise HowtoNotFound(f"There is no how-to {howto_id}.")
        return _from_row(Howto, row)

    def current_howto(self, howto_id: int) -> Howto:
        howto = self.get_howto(howto_id)
        if howto.forgotten_at:
            raise RecallError(f"How-to {howto_id} was forgotten. Save it as a new one instead.")
        return howto

    def list_howtos(self, project: str) -> list[Howto]:
        """What can be used in a project: its own how-tos first, then the ones for everywhere."""
        rows = self.db.execute(
            """
            SELECT * FROM howtos
            WHERE (project = ? OR project IS NULL) AND forgotten_at IS NULL
            ORDER BY project IS NULL, updated_at DESC, id DESC
            """,
            (project,),
        )
        return [_from_row(Howto, row) for row in rows]

    def all_howtos(self) -> list[Howto]:
        """Every how-to of every project, with the forgotten ones."""
        rows = self.db.execute("SELECT * FROM howtos ORDER BY project, id")
        return [_from_row(Howto, row) for row in rows]

    def old_howtos(self, howto_id: int) -> list[OldHowto]:
        """What a how-to said before, newest first."""
        rows = self.db.execute(
            "SELECT * FROM old_howtos WHERE howto_id = ? ORDER BY version DESC", (howto_id,)
        )
        return [_from_row(OldHowto, row) for row in rows]

    def require_free_name(
        self, name: str, project: str | None, except_id: int | None = None
    ) -> None:
        """Two how-tos with one name in one place would leave an assistant to guess."""
        for howto in self.db.execute(
            "SELECT id, name FROM howtos WHERE project IS ? AND forgotten_at IS NULL", (project,)
        ):
            if howto["id"] != except_id and howto["name"].casefold() == name.casefold():
                raise RecallError(
                    f"How-to {howto['id']} is already called {howto['name']!r}. Read it with "
                    "find_howtos, then change that one or choose another name."
                )

    def _remove_from_index(self, task_id: int) -> None:
        self.db.execute("DELETE FROM task_index WHERE task_id = ?", (task_id,))
        if self.db.execute("DELETE FROM task_words WHERE rowid = ?", (task_id,)).rowcount:
            # FTS5 only marks words as deleted. This rewrites its index without them.
            self.db.execute("INSERT INTO task_words (task_words) VALUES ('optimize')")

    def _delete_old_log(self) -> None:
        """Runs whenever Recall is used, so nothing has to be scheduled."""
        limit = (now(days_ago=LOG_DAYS),)
        # Look first, because even a DELETE that finds nothing has to wait for other writers.
        if self.db.execute("SELECT 1 FROM log WHERE created_at < ? LIMIT 1", limit).fetchone():
            self.db.execute("DELETE FROM log WHERE created_at < ?", limit)
            # Without a log there is nothing left to tell apart.
            self.db.execute(
                "DELETE FROM session_links "
                "WHERE created_at < ? AND session NOT IN (SELECT session FROM log)",
                limit,
            )

    @contextmanager
    def _transaction(self) -> Iterator[None]:
        """Run several statements as one: either all of them are saved, or none."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")


def _from_row(kind: type, row: sqlite3.Row):
    """Take only the columns this version knows. A newer Recall may have added others."""
    return kind(**{field.name: row[field.name] for field in fields(kind)})


def _checked(values: dict[str, str]) -> dict[str, str]:
    """Refuse bad fields, and hide secrets in the good ones."""
    # The names go into the SQL text, so only names from our own list may pass.
    unknown = set(values) - set(ASSISTANT_FIELDS)
    if unknown:
        raise TypeError(f"Unknown task fields: {', '.join(sorted(unknown))}")
    if values.get("status", "active") not in STATUSES:
        raise RecallError(f"Status must be one of: {', '.join(STATUSES)}.")
    return {name: mask(value) for name, value in values.items()}


def _add_note(old: str, new: str) -> str:
    """Both notes, or only the longer one if it has every word of the other in the same order.

    So an assistant that sends the old text again, with or without more, does not double it.
    """
    # The spaces around them make "port 80" different from the start of "port 8000".
    old_words, new_words = (f" {' '.join(text.split())} " for text in (old, new))
    if not new.strip() or new_words in old_words:
        return old
    if not old.strip() or old_words in new_words:
        return new
    return f"{old.rstrip()}\n{new.lstrip()}"


def fact_text(text: str) -> str:
    """One line with no secrets, short enough that a whole list of facts stays cheap to load."""
    text = mask(" ".join(text.split()))
    if not text:
        raise RecallError("A fact needs some text.")
    if len(text) > MAX_FACT_TEXT:
        raise RecallError(
            f"This fact has {len(text)} characters and the limit is {MAX_FACT_TEXT}. "
            "Shorten it, or split it into separate facts."
        )
    return text


def word_query(words: list[str], every_word: bool) -> str:
    """What to give to SQLite's word index to find these words."""
    # In quotes, a word is only text, and SQLITE_BUSY means "sqlite" followed by "busy".
    quoted = ['"' + word.replace('"', '""') + '"' for word in words]
    return (" AND " if every_word else " OR ").join(quoted)


def fact_evidence(text: str) -> str:
    """One short line with no secrets, like the fact itself."""
    text = mask(" ".join(text.split()))
    if not text:
        raise RecallError(
            "A fact needs evidence: what the user said, a file, or a command and its result."
        )
    if len(text) > MAX_EVIDENCE:
        raise RecallError(
            f"The evidence has {len(text)} characters and the limit is {MAX_EVIDENCE}. Shorten it."
        )
    return text


def end_date(text: str) -> str:
    """When a fact stopped being true: a day, a month, a year, or empty if nobody knows.

    An assistant that had to give a day would make one up when the user says "last month".
    """
    text = text.strip()
    if not text:
        return ""
    try:
        if not re.fullmatch("[0-9]{4}(-[0-9]{2}){0,2}", text):
            raise ValueError
        date.fromisoformat(text + "-01-01"[len(text) - 4 :])
    except ValueError:
        raise RecallError(
            f"{text!r} is not a date. Write it like 2026-12-28, or 2026-12 or 2026 if that is all "
            "that is known, or leave it out."
        ) from None
    today = date.today().isoformat()  # on the user's own clock
    if text > today[: len(text)]:
        raise RecallError(
            f"{text} is still to come, and today is {today}. End a fact once it is no longer true."
        )
    return text


def replacement_text(old: Fact, text: str | None) -> str | None:
    """Check what is true instead of a fact that ends."""
    if text is None or not text.strip():
        return None
    text = fact_text(text)
    if text == old.text:
        raise RecallError("The new text says the same as the fact that ends.")
    if old.replaced_by:
        raise RecallError(
            f"Fact {old.replaced_by} already took the place of fact {old.id}. If that one is no "
            "longer right, change or end it instead."
        )
    return text


def howto_values(values: dict[str, str]) -> dict[str, str]:
    """Check the given fields of a how-to, and take out secrets."""
    clean = {}
    for name, text in values.items():
        label, limit = name.replace("_", " "), HOWTO_FIELDS[name]
        # The steps, the check and the pitfalls may have several lines.
        text = text.strip() if limit >= 1000 else " ".join(text.split())
        text = mask(text)
        if not text and name != "pitfalls":
            raise RecallError(f"A how-to needs text for: {label}.")
        if len(text) > limit:
            raise RecallError(
                f"In this how-to, {label} has {len(text)} characters and the limit is {limit}. "
                "Shorten it."
            )
        clean[name] = text
    return clean


def _create_private_file(path: Path) -> None:
    """Create the file so that only this user account can open it.

    SQLite gives its extra -wal and -shm files the same permissions as the main file.
    """
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))


def _use_write_ahead_log(db: sqlite3.Connection) -> None:
    """Let one process read while another writes. The setting is remembered in the file."""
    deadline = time.monotonic() + BUSY_TIMEOUT_MS / 1000
    while db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
        try:
            db.execute("PRAGMA journal_mode = WAL")
        except sqlite3.OperationalError:
            # SQLite does not always wait by itself for this one change, so we do.
            if time.monotonic() > deadline:
                raise
            time.sleep(0.02)


def _migrate(db: sqlite3.Connection) -> None:
    """Bring the tables up to date, or check that this code can use newer ones.

    SQLite has room for two numbers of our own in the file. `user_version` is how many
    migrations it has run, and `application_id` is the OLDEST_COMPATIBLE that goes with them.
    """
    if _is_up_to_date(db):
        return
    # BEGIN IMMEDIATE takes the write lock first, so if both assistants start together,
    # one migrates and the other waits, then finds the work already done.
    db.execute("BEGIN IMMEDIATE")
    try:
        if not _is_up_to_date(db):
            for script in MIGRATIONS[_number(db, "user_version") :]:
                for statement in _statements(script):
                    db.execute(statement)
            db.execute(f"PRAGMA user_version = {len(MIGRATIONS)}")
            db.execute(f"PRAGMA application_id = {OLDEST_COMPATIBLE}")
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise


def _statements(script: str) -> Iterator[str]:
    """Split a script, but not at the semicolons inside a trigger."""
    statement = ""
    for part in script.split(";"):
        statement += part
        if sqlite3.complete_statement(statement + ";"):
            yield statement
            statement = ""
        else:
            statement += ";"
    if statement.strip("; \n"):
        yield statement


def _is_up_to_date(db: sqlite3.Connection) -> bool:
    """Whether the tables have all that this code needs. Fails if they are too new for it."""
    if _number(db, "user_version") < len(MIGRATIONS):
        return False
    if _number(db, "application_id") > len(MIGRATIONS):
        raise OutdatedRecall(
            "This Recall is older than its database. Install the latest version of Recall."
        )
    return True


def _number(db: sqlite3.Connection, name: str) -> int:
    return db.execute(f"PRAGMA {name}").fetchone()[0]
