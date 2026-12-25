import pytest

from recall.store import Store


@pytest.fixture(autouse=True)
def recall_home(tmp_path, monkeypatch):
    """Point every test at an empty folder, so no test can touch your real tasks."""
    home = tmp_path / "recall-home"
    monkeypatch.setenv("RECALL_HOME", str(home))
    return home


@pytest.fixture
def store():
    with Store() as store:
        yield store
