import pytest

from recall import git
from recall.git import GitError, Snapshot, compare, locate, take_snapshot
from recall.store import Location, RecallError


def snapshot(repo):
    """Take a snapshot and pass it through JSON, as saving it does."""
    return Snapshot.from_json(take_snapshot(str(repo.path)).to_json())


def changes(repo, saved):
    return compare(saved, str(repo.path))


def test_locate_from_a_subfolder(repo):
    (repo.path / "src").mkdir()
    path = str(repo.path)
    assert locate(repo.path / "src") == Location(project=path, folder=path, branch="main")


def test_worktrees_are_one_project(repo):
    tree = repo.path.parent / "shop-login"
    repo.git("worktree", "add", "-q", "-b", "login", str(tree))
    assert locate(tree) == Location(project=str(repo.path), folder=str(tree), branch="login")


def test_locate_with_no_branch_checked_out(repo):
    repo.git("checkout", "-q", "--detach")
    assert locate(repo.path).branch is None


def test_folder_outside_git(tmp_path):
    path = str(tmp_path.resolve())
    assert locate(tmp_path) == Location(project=path, folder=path, branch=None)
    assert take_snapshot(path) is None


@pytest.mark.parametrize("folder", [".", "/no/such/folder"])
def test_bad_folder_is_refused(folder):
    with pytest.raises(RecallError, match="full path"):
        locate(folder)


def test_git_is_not_sent_to_another_repository(repo, tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "elsewhere"))
    assert locate(repo.path).branch == "main"


def test_nothing_changed(repo):
    repo.write("app", "unfinished")
    repo.write("new", "unfinished")
    saved = snapshot(repo)

    result = changes(repo, saved)

    assert not result
    assert result.files == {}


def test_changes_to_files(repo):
    repo.write("app", "half done")
    repo.write("draft", "half done")
    saved = snapshot(repo)

    repo.write("app", "finished")
    repo.write("folder/brand new é.txt", "new")
    (repo.path / "draft").unlink()
    (repo.path / "old").unlink()

    assert changes(repo, saved).files == {
        "app": "edited",
        "draft": "deleted",
        "folder/brand new é.txt": "added",
        "old": "deleted",
    }


def test_undoing_an_edit_counts_as_a_change(repo):
    repo.write("app", "half done")
    saved = snapshot(repo)
    repo.git("checkout", "app")
    assert changes(repo, saved).files == {"app": "edited"}


def test_committing_saved_work_is_not_a_file_change(repo):
    repo.write("app", "finished")
    saved = snapshot(repo)
    repo.commit("Finish the app")

    result = changes(repo, saved)

    assert [line.split(" ", 1)[1] for line in result.commits] == ["Finish the app"]
    assert result.files == {}
    assert not result.history_changed


def test_new_commits_show_their_files(repo):
    saved = snapshot(repo)
    repo.commit("Add cart", cart="1")
    repo.commit("Edit cart", cart="2")

    result = changes(repo, saved)

    assert [line.split(" ", 1)[1] for line in result.commits] == ["Edit cart", "Add cart"]
    assert result.files == {"cart": "added"}


def test_long_commit_lists_are_cut(repo, monkeypatch):
    monkeypatch.setattr(git, "MAX_COMMITS_LISTED", 2)
    saved = snapshot(repo)
    for number in range(5):
        repo.commit(f"Commit {number}", app=str(number))
    result = changes(repo, saved)
    assert (len(result.commits), result.more_commits) == (2, 3)


def test_branch_change(repo):
    saved = snapshot(repo)
    repo.git("checkout", "-q", "-b", "login")
    result = changes(repo, saved)
    assert result.branch_changed
    assert (result.old_branch, result.new_branch) == ("main", "login")


def test_rewritten_history(repo):
    repo.commit("First try", app="two")
    saved = snapshot(repo)
    repo.write("app", "three")
    repo.git("commit", "-q", "-a", "--amend", "-m", "Second try")

    result = changes(repo, saved)

    assert result.history_changed
    assert result.files == {"app": "edited"}


def test_saved_commit_no_longer_exists(repo):
    repo.write("app", "half done")
    now = snapshot(repo)
    saved = Snapshot(branch=now.branch, commit="0" * 39 + "1", files=now.files)
    repo.write("draft", "new")

    result = changes(repo, saved)

    assert result.history_changed
    assert result.files == {"draft": "uncommitted"}


def test_repository_without_commits(tmp_path, repo):
    empty = type(repo)(tmp_path / "empty")
    empty.write("app", "one")
    saved = snapshot(empty)
    assert saved.commit is None
    empty.commit("Start")

    result = changes(empty, saved)

    assert len(result.commits) == 1
    assert result.files == {}
    assert not result.history_changed


def test_links_and_repositories_inside(repo):
    (repo.path / "link").symlink_to("app")
    (repo.path / "broken").symlink_to("nowhere")
    inner = type(repo)(repo.path / "inner")
    inner.commit("Inner", file="1")
    saved = snapshot(repo)
    assert not changes(repo, saved)

    (repo.path / "link").unlink()
    (repo.path / "link").symlink_to("old")
    inner.commit("Inner again", file="2")
    assert changes(repo, saved).files == {"inner": "edited", "link": "edited"}

    saved = snapshot(repo)
    repo.git("add", "link", "broken", "inner")
    repo.git("commit", "-q", "-m", "Add links")
    assert changes(repo, saved).files == {}


def test_huge_numbers_of_files_are_cut(repo, monkeypatch):
    monkeypatch.setattr(git, "MAX_UNCOMMITTED_FILES", 3)
    for number in range(5):
        repo.write(f"file{number}", "x")
    saved = snapshot(repo)
    assert (len(saved.files), saved.skipped) == (3, 2)
    assert changes(repo, saved).skipped == 2


def test_missing_git_is_explained(repo, monkeypatch):
    monkeypatch.setenv("PATH", "")
    with pytest.raises(GitError, match="not found"):
        locate(repo.path)


def test_ignored_files_are_left_out(repo):
    repo.commit("Ignore", **{".gitignore": "secret.env"})
    repo.write("secret.env", "KEY=1")
    assert snapshot(repo).files == {}
