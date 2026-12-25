# Recall

Recall lets you stop a coding task in Claude Code and continue it in Codex, or the
reverse, without explaining the task again.

It is being built in small steps.

## Connecting it by hand

A one-command installer comes later. Until then, run this inside your copy of this
repository. It needs [uv](https://docs.astral.sh/uv/getting-started/installation/).

```bash
uv tool install --editable .
claude mcp add --scope user recall -- "$(command -v recall)" mcp --assistant claude-code
codex mcp add recall -- "$(command -v recall)" mcp --assistant codex
```

If the first command says its folder is not on your `PATH`, run `uv tool update-shell` and
open a new terminal. Restart any open Claude Code or Codex session.

**Try a handoff**

1. In Claude Code, start a small task and say "save this task to Recall".
2. Stop halfway through it.
3. Open Codex in the same folder and say "continue the work from Recall".

To disconnect, run `claude mcp remove --scope user recall`, `codex mcp remove recall` and
`uv tool uninstall recall`.

Your tasks are kept in `~/.recall/recall.db` on this machine. Resuming a task sends its
record to the company behind that assistant.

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
