# Recall

Recall lets you stop a coding task in Claude Code and continue it in Codex, or the
reverse, without explaining the task again.

It is being built in small steps.

## Working on Recall

You need [uv](https://docs.astral.sh/uv/getting-started/installation/). It downloads
Python and the libraries for you, into a `.venv` folder inside this project.

```bash
git clone https://github.com/rajasekarm/recall
cd recall
uv run recall --version   # run the command
uv run pytest             # run the tests
uv run ruff check .       # look for mistakes
uv run ruff format .      # tidy the layout
```

| Path | What it holds |
| --- | --- |
| `pyproject.toml` | Name, Python version, libraries and tool settings |
| `uv.lock` | The exact library versions, so every machine gets the same ones |
| `src/recall/` | The code |
| `tests/` | The tests |
| `.github/workflows/tests.yml` | Runs the tests on Linux and macOS for each pull request |
