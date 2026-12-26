import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

from recall import embedding, install
from recall.store import RecallError, Store


@pytest.fixture(autouse=True)
def recall_home(tmp_path, monkeypatch):
    """Point every test at an empty folder, so no test can touch your real tasks."""
    home = tmp_path / "recall-home"
    monkeypatch.setenv("RECALL_HOME", str(home))
    return home


class Fetch:
    """Stands in for the network, so that no test downloads the model by accident."""

    def __init__(self):
        self.calls = []
        self.files = None

    def __call__(self, url, target):
        self.calls.append(url)
        if self.files is None:
            raise RecallError("no network in tests")
        [content] = [each for name, each in self.files.items() if url.endswith(name)]
        target.write_bytes(content)


@pytest.fixture(autouse=True)
def fetch(monkeypatch):
    fetch = Fetch()
    monkeypatch.setattr(embedding, "_fetch", fetch)
    embedding.load.cache_clear()
    yield fetch
    # A test may have put a stand-in here, which has no cache.
    getattr(embedding.load, "cache_clear", lambda: None)()


@pytest.fixture(scope="session")
def model_files(tmp_path_factory):
    """The real model, downloaded once for all tests that need it."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("RECALL_HOME", str(tmp_path_factory.mktemp("model")))
        embedding.download()
        return embedding.model_folder()


@pytest.fixture
def real_model(model_files):
    folder = embedding.model_folder()
    folder.parent.mkdir(parents=True)
    folder.symlink_to(model_files)


@pytest.fixture
def store():
    with Store() as store:
        yield store


class Repo:
    """A small real Git repository for tests."""

    def __init__(self, path):
        self.path = path
        path.mkdir(parents=True)
        self.git("init", "-q", "-b", "main")

    def git(self, *arguments):
        env = {
            **os.environ,
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.com",
        }
        result = subprocess.run(
            ["git", *arguments], cwd=self.path, env=env, check=True, capture_output=True, text=True
        )
        return result.stdout.strip()

    def write(self, name, text):
        path = self.path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def commit(self, message, **files):
        for name, text in files.items():
            self.write(name, text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)


@pytest.fixture
def repo(tmp_path):
    repo = Repo(tmp_path.resolve() / "shop")
    repo.commit("Start", app="one", old="going away")
    return repo


# Each stand-in writes the same file that the real `mcp add` and `mcp remove` commands do.
FAKE = """#!{python}
import json, pathlib, sys
name = pathlib.Path(sys.argv[0]).name
home = pathlib.Path({home!r})
with open(home / "calls", "a") as calls:
    print(name, *sys.argv[1:], file=calls)
words = sys.argv[1:]
adding = words[1] == "add"
command = words[words.index("--") + 1 :] if adding else []
if name == "claude":
    path = home / ".claude.json"
    data = json.loads(path.read_text()) if path.exists() else {{}}
    servers = data.setdefault("mcpServers", {{}})
    servers.pop("recall", None)
    if adding:
        servers["recall"] = {{"command": command[0], "args": command[1:]}}
    path.write_text(json.dumps(data))
else:
    path = home / ".codex" / "config.toml"
    path.parent.mkdir(exist_ok=True)
    text = ""
    if adding:
        text = "[mcp_servers.recall]\\n"
        text += f"command = {{json.dumps(command[0])}}\\nargs = {{json.dumps(command[1:])}}\\n"
    path.write_text(text)
"""


@pytest.fixture
def home(tmp_path, monkeypatch, fetch):
    """A pretend home folder, with stand-ins for claude and codex."""
    home = tmp_path / "home with space"
    programs = home / "bin"
    programs.mkdir(parents=True)
    for name in ("claude", "codex"):
        (programs / name).write_text(FAKE.format(python=sys.executable, home=str(home)))
        (programs / name).chmod(0o755)
    (programs / "recall").symlink_to(Path(sys.executable).with_name("recall"))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", str(programs))
    monkeypatch.setattr(sys, "argv", [str(programs / "recall"), "install"])
    monkeypatch.setattr(install, "_USUAL_PLACES", ())
    model = {"model": b"weights"}
    monkeypatch.setattr(embedding, "_FILES", {"model": hashlib.sha256(b"weights").hexdigest()})
    fetch.files = model
    for name in ("RECALL_HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME"):
        monkeypatch.delenv(name, raising=False)
    return home
