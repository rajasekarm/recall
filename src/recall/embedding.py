"""Turning text into a vector: a list of 384 numbers that stands for its meaning.

Texts about the same thing get vectors that point the same way, even if they share no words.
The model that does this is a 55 MB file that runs on this machine, so no text leaves it.
Everything else in Recall works without it, and then search only compares words.
"""

import hashlib
import shutil
import subprocess
from functools import cache
from pathlib import Path

from recall.store import RecallError, default_path

# IBM's Granite embedding model (Apache 2.0), made smaller by storing its weights as whole
# numbers. The exact revision and checksums are fixed, so everyone gets the same model.
MODEL = "granite-embedding-small-english-r2-q8-1dc7835b"
_SOURCE = (
    "https://huggingface.co/onnx-community/granite-embedding-small-english-r2-ONNX/resolve/"
    "1dc7835ba0cb9c76a3618d0bf0c427c97671b3c8/"
)
_FILES = {
    "onnx/model_quantized.onnx": "a3fad524afc3f060216a8ddbb1ac89c9b6498fba8995b5718bde879076a2e9ba",
    "onnx/model_quantized.onnx_data": (
        "1f4cf47e4adec7f7ae09db03d071ba8667e07f9a4203142c7efa8d37fe453597"
    ),
    "tokenizer.json": "feeb83348dcb033bc6b9d2e1f7906ca9eb2d122845000c9416d894d7c2927149",
}

# About 4,500 characters. The model can read more, but the time grows with the square.
MAX_TOKENS = 1024


class Embedder:
    """The loaded model. It takes about 0.2 seconds and 150 MB of memory, so load it once."""

    name = MODEL

    def __init__(self, folder: Path):
        # These are slow to import, and the hooks and most commands never need them.
        import onnxruntime
        from tokenizers import Tokenizer, Truncation

        tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
        tokenizer.padding = None
        tokenizer.truncation = Truncation(max_length=MAX_TOKENS)
        self._tokenizer = tokenizer.compile()
        self._session = onnxruntime.InferenceSession(
            str(folder / "model_quantized.onnx"), providers=["CPUExecutionProvider"]
        )

    def embed(self, text: str) -> bytes:
        """The vector of a text, as the 32-bit numbers that sqlite-vec reads."""
        import numpy

        tokens = self._tokenizer.encode(text)
        inputs = {"input_ids": tokens.ids, "attention_mask": tokens.attention_mask}
        output = self._session.run(
            None, {name: numpy.array([ids], numpy.int64) for name, ids in inputs.items()}
        )
        # The model puts the meaning of the whole text into its first token.
        return output[0][0][0].astype(numpy.float32).tobytes()


@cache
def load() -> Embedder:
    """The model, kept in memory after the first call. Fails if it is missing or broken."""
    folder = model_folder()
    if not folder.is_dir():
        raise RecallError("the search model is not downloaded")
    return Embedder(folder)


def model_folder() -> Path:
    return default_path().parent / "models" / MODEL


def download() -> bool:
    """Fetch the model if it is not there yet. Returns whether anything was downloaded."""
    folder = model_folder()
    if folder.is_dir():
        return False
    # Download next to the final place and rename at the end, so that a folder with the
    # model's name is always complete.
    partial = folder.with_name(f"{folder.name}.partial")
    shutil.rmtree(partial, ignore_errors=True)
    partial.mkdir(mode=0o700, parents=True)
    try:
        for source, checksum in _FILES.items():
            target = partial / Path(source).name
            _fetch(_SOURCE + source, target)
            if hashlib.sha256(target.read_bytes()).hexdigest() != checksum:
                raise RecallError(f"{target.name} arrived damaged")
        # Models of earlier versions are of no use any more.
        for old in folder.parent.iterdir():
            if old != partial:
                shutil.rmtree(old, ignore_errors=True)
        partial.rename(folder)
    finally:
        shutil.rmtree(partial, ignore_errors=True)
    return True


def _fetch(url: str, target: Path) -> None:
    # curl is what installed Recall, so it is there and it gets through your network.
    command = ["curl", "-fL", "--retry", "3", "--connect-timeout", "20", "--progress-bar"]
    try:
        result = subprocess.run([*command, "-o", str(target), url])
    except OSError as error:
        raise RecallError(f"curl could not be run: {error}") from error
    if result.returncode != 0:
        raise RecallError(f"curl could not download {url}")
