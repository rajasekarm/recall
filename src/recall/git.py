"""What Git can prove about the work, without trusting anyone's notes.

`take_snapshot` records the state of the project when a task is saved. `compare` tells
what has changed since. Both only read: nothing here changes a repository.
"""

import json
import os
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path

from recall.store import Location, RecallError

TIMEOUT_SECONDS = 20
MAX_UNCOMMITTED_FILES = 1000
MAX_COMMITS_LISTED = 20

# Git reads these to work on some other repository than the one in the folder.
_REDIRECTS = {
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_PREFIX",
}


class GitError(RecallError):
    pass


@dataclass(frozen=True)
class Snapshot:
    """The project at one moment.

    `files` holds a fingerprint for each uncommitted file, or None for a deleted one.
    Files that are not listed are the same as in `commit`.
    """

    branch: str | None
    commit: str | None
    files: dict[str, str | None]
    skipped: int = 0

    def to_json(self) -> str:
        return json.dumps(asdict(self))

    @classmethod
    def from_json(cls, text: str) -> "Snapshot":
        return cls(**json.loads(text))


@dataclass(frozen=True)
class Changes:
    """What is different now, compared with a saved snapshot."""

    old_branch: str | None
    new_branch: str | None
    commits: list[str]
    more_commits: int
    history_changed: bool
    files: dict[str, str]
    skipped: int = 0

    @property
    def branch_changed(self) -> bool:
        return self.old_branch != self.new_branch

    def __bool__(self) -> bool:
        return bool(self.branch_changed or self.commits or self.history_changed or self.files)


def locate(folder: str | Path) -> Location:
    """Find the project, top folder and branch that a folder belongs to.

    All worktrees of a repository share one Git directory, so they count as one project.
    """
    folder = Path(folder).expanduser()
    if not folder.is_absolute() or not folder.is_dir():
        raise RecallError(f"{folder} is not the full path of an existing folder.")
    found = _run(folder, "rev-parse", "--path-format=absolute", "--show-toplevel", ok=(0, 128))
    if not found:
        path = str(folder.resolve())
        return Location(project=path, folder=path, branch=None)
    top = os.path.realpath(found.rstrip("\n"))
    common = _run(folder, "rev-parse", "--path-format=absolute", "--git-common-dir")
    git_dir = Path(os.path.realpath(common.rstrip("\n")))
    project = git_dir.parent if git_dir.name == ".git" else git_dir
    return Location(project=str(project), folder=top, branch=_branch(folder))


def take_snapshot(folder: str, quick: bool = False) -> Snapshot | None:
    """Record the current state. `folder` is the top folder. None if it is not in Git.

    `quick` goes by the size and time of each file instead of its content. Such a snapshot can
    only be compared with another quick one.
    """
    if not _run(folder, "rev-parse", "--git-dir", ok=(0, 128)):
        return None
    status = _run(folder, "status", "--porcelain", "-z", "--no-renames", "--untracked-files=all")
    # Each entry is two status letters, a space and the path. Folders end in a slash.
    paths = [entry[3:].rstrip("/") for entry in status.split("\0") if entry]
    kept = paths[:MAX_UNCOMMITTED_FILES]
    return Snapshot(
        branch=_branch(folder),
        commit=_run(folder, "rev-parse", "--verify", "-q", "HEAD", ok=(0, 1)).strip() or None,
        files=_stamps(folder, kept) if quick else _fingerprints(folder, kept),
        skipped=len(paths) - len(kept),
    )


def compare(saved: Snapshot, folder: str) -> Changes:
    """Tell what changed between a saved snapshot and the folder as it is now."""
    current = take_snapshot(folder)
    if current is None:
        raise GitError(f"{folder} is no longer a Git repository.")

    old, new = saved.commit, current.commit
    old_exists = old is None or _exists(folder, old)
    paths = set(saved.files) | set(current.files)
    commits: list[str] = []
    more_commits = 0
    history_changed = False
    if old != new:
        history_changed = new is None or not old_exists or not _is_ancestor(folder, old, new)
        if new is not None and old_exists:
            span = [new] if old is None else [f"{old}..{new}"]
            total = int(_run(folder, "rev-list", "--count", *span))
            log = _run(folder, "log", f"-{MAX_COMMITS_LISTED}", "--format=%h %s", *span)
            commits = log.splitlines()
            more_commits = total - len(commits)

    old_tree = _committed_files(folder, old) if old_exists else {}
    new_tree = old_tree if old == new else _committed_files(folder, new)
    if old_exists:
        paths |= {path for path in old_tree | new_tree if old_tree.get(path) != new_tree.get(path)}

    files = {}
    for path in sorted(paths):
        if not old_exists and path not in saved.files:
            files[path] = "uncommitted"  # The saved commit is gone, so we cannot tell more.
            continue
        before = saved.files[path] if path in saved.files else old_tree.get(path)
        after = current.files[path] if path in current.files else new_tree.get(path)
        if before != after:
            files[path] = "added" if before is None else "deleted" if after is None else "edited"

    return Changes(
        old_branch=saved.branch,
        new_branch=current.branch,
        commits=commits,
        more_commits=more_commits,
        history_changed=history_changed,
        files=files,
        skipped=max(saved.skipped, current.skipped),
    )


def last_move_was_commit(folder: str) -> bool:
    """Whether the last thing that moved HEAD was a commit, and not a pull or a checkout."""
    log = _run(folder, "log", "-g", "-1", "--format=%gs", "HEAD", ok=(0, 128))
    return log.startswith("commit")


def paths_between(folder: str, old: str | None, new: str | None) -> set[str]:
    """The files that differ between two commits."""
    before, after = _committed_files(folder, old), _committed_files(folder, new)
    return {path for path in before | after if before.get(path) != after.get(path)}


def _branch(folder: str | Path) -> str | None:
    return _run(folder, "symbolic-ref", "--short", "-q", "HEAD", ok=(0, 1)).strip() or None


def _exists(folder: str, commit: str) -> bool:
    return bool(_run(folder, "rev-parse", "--verify", "-q", f"{commit}^{{commit}}", ok=(0, 1, 128)))


def _is_ancestor(folder: str, old: str | None, new: str) -> bool:
    if old is None:
        return True
    return _run(folder, "merge-base", old, new, ok=(0, 1)).strip() == old


def _committed_files(folder: str, commit: str | None) -> dict[str, str]:
    """The fingerprint of every file in a commit."""
    if commit is None:
        return {}
    files = {}
    for entry in _run(folder, "ls-tree", "-r", "-z", "--full-tree", commit).split("\0"):
        if entry:
            details, path = entry.split("\t", 1)
            files[path] = details.split()[2]
    return files


def _stamps(folder: str, paths: list[str]) -> dict[str, str | None]:
    found: dict[str, str | None] = {}
    for path in paths:
        try:
            details = os.lstat(os.path.join(folder, path))
            found[path] = f"{details.st_size}-{details.st_mtime_ns}"
        except OSError:
            found[path] = None
    return found


def _fingerprints(folder: str, paths: list[str]) -> dict[str, str | None]:
    """Fingerprint files the way Git does.

    Using Git's own fingerprint means a file saved while uncommitted, then committed as it
    was, does not look changed.
    """
    found: dict[str, str | None] = {}
    regular = []
    for path in paths:
        full = os.path.join(folder, path)
        if os.path.islink(full):
            # Git stores where a link points, not the file it leads to.
            found[path] = _run(folder, "hash-object", "--stdin", input=os.readlink(full)).strip()
        elif os.path.isdir(full):
            # A repository inside this one. Git stores which commit it is on.
            head = _run(full, "rev-parse", "--verify", "-q", "HEAD", ok=(0, 1, 128)).strip()
            found[path] = head or "folder"
        elif os.path.isfile(full):
            regular.append(path)
        else:
            found[path] = None
    for start in range(0, len(regular), 200):
        batch = regular[start : start + 200]
        hashes = _run(folder, "hash-object", "--", *batch).split()
        found.update(zip(batch, hashes, strict=True))
    return found


def _run(folder: str | Path, *arguments: str, ok: tuple[int, ...] = (0,), input: str = "") -> str:
    """Run Git and return its output, or an empty string for an accepted failure."""
    env = {name: value for name, value in os.environ.items() if name not in _REDIRECTS}
    env["GIT_OPTIONAL_LOCKS"] = "0"  # Do not get in the way of your own Git commands.
    try:
        result = subprocess.run(
            ["git", *arguments],
            cwd=folder,
            env=env,
            input=input.encode("utf-8", "surrogateescape"),
            capture_output=True,
            timeout=TIMEOUT_SECONDS,
        )
    except FileNotFoundError as error:
        raise GitError("The git command was not found.") from error
    except subprocess.TimeoutExpired as error:
        raise GitError(f"git {arguments[0]} took over {TIMEOUT_SECONDS} seconds.") from error
    if result.returncode not in ok:
        problem = result.stderr.decode("utf-8", "replace").strip()
        raise GitError(f"git {arguments[0]} failed: {problem}")
    return "" if result.returncode else result.stdout.decode("utf-8", "surrogateescape")
