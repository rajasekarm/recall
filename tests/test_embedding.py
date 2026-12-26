"""Downloading the model, with a stand-in for the network."""

import hashlib

import pytest

from recall import embedding
from recall.store import RecallError


@pytest.fixture
def network(monkeypatch, fetch):
    files = {"a/model": b"weights", "tokenizer": b"words"}
    sums = {name: hashlib.sha256(content).hexdigest() for name, content in files.items()}
    monkeypatch.setattr(embedding, "_FILES", sums)
    fetch.files = files
    return fetch


def test_the_model_is_downloaded_once(network):
    assert embedding.download() is True
    folder = embedding.model_folder()
    assert sorted(path.name for path in folder.iterdir()) == ["model", "tokenizer"]
    assert embedding.download() is False
    assert len(network.calls) == 2


def test_a_damaged_download_is_refused_and_leaves_nothing(network):
    network.files["tokenizer"] = b"something else"
    with pytest.raises(RecallError, match="arrived damaged"):
        embedding.download()
    assert list(embedding.model_folder().parent.iterdir()) == []


def test_an_older_model_is_removed(network):
    old = embedding.model_folder().with_name("older")
    old.mkdir(parents=True)
    embedding.download()
    assert not old.exists()


def test_a_missing_model_is_reported():
    with pytest.raises(RecallError, match="not downloaded"):
        embedding.load()
