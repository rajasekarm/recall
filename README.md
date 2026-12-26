# Recall

Recall lets you stop a coding task in Claude Code and continue it in Codex, or the
reverse, without explaining the task again.

## Installing it

You need [Claude Code](https://code.claude.com/docs), [Codex](https://learn.chatgpt.com/docs),
or both, and Git. Then run:

```bash
curl -LsSf https://raw.githubusercontent.com/rajasekarm/recall/main/install.sh | sh
```

This installs Recall with its own copy of Python, using [uv](https://docs.astral.sh/uv/). It
looks for the `claude` and `codex` commands, connects each one it finds, and prints every
file it changed. Run it again to update Recall, or after you install the other assistant.

Two things are left for you:

- **Restart** any open Claude Code or Codex session.
- **In Codex, trust Recall's hooks.** Codex asks about all new hooks when it starts, or you
  can type `/hooks`. Until you do, handoffs work but Codex sessions are not logged.

<details>
<summary>What the installer changes</summary>

| What | Claude Code | Codex |
| --- | --- | --- |
| Tools | `~/.claude.json` | `~/.codex/config.toml` |
| Hooks for the work log | `~/.claude/settings.json` | `~/.codex/hooks.json` |
| Permission to use Recall's two tools without asking | `~/.claude/settings.json` | not needed |
| Links to the two skills | `~/.claude/skills/` | `~/.agents/skills/` |

It changes only Recall's own entries. Before it changes a hooks or settings file, it keeps a
copy in `~/.recall/backups/`. If you would rather be asked each time Claude Code uses Recall,
remove the two `mcp__recall__` lines from `~/.claude/settings.json`.

</details>

**Try a handoff**

1. In Claude Code, start a task that takes a few steps. It should save its progress by
   itself. To be sure of a complete record, run `/recall-handoff`.
2. Stop halfway through it.
3. Open Codex in the same folder and run `$recall-resume`, or say "continue the work from
   Recall".

It works the same the other way round, with `$recall-handoff` in Codex and `/recall-resume`
in Claude Code.

## Seeing what is saved

| Command | What it does |
| --- | --- |
| `recall tasks` | Lists the open tasks of this project. Add `--all` or `--done` for more |
| `recall show 3` | Shows everything saved about task 3 |
| `recall delete 3` | Deletes task 3 for good |
| `recall checks` | Shows how often a resumed record was correct, incomplete or wrong |
| `recall log` | Shows the latest logged prompts and replies of this project |
| `recall log --delete` | Deletes the whole log of this project |
| `recall pause` | Stops logging this project. `recall unpause` starts it again |
| `recall doctor` | Checks that the tools, hooks and skills still work in both assistants |

The log keeps your prompts and the final reply to each one for 14 days. Common key and
password formats are hidden before anything is saved, but this cannot catch every secret.

The assistant that resumes a task gives the verdicts in `recall checks`, so treat them as
an estimate.

## Removing it

`recall uninstall` disconnects both assistants and removes the command, but keeps your tasks
in case you come back. `recall uninstall --delete-data` deletes them as well. uv stays, because
other programs may use it.

## Where your data goes

Your tasks are kept in `~/.recall/recall.db` on this machine. Resuming a task sends its
record to the company behind that assistant.

## Working on Recall

You need [uv](https://docs.astral.sh/uv/getting-started/installation/). It downloads
Python and the libraries for you, into a `.venv` folder inside this project.

```bash
git clone https://github.com/rajasekarm/recall
cd recall
uv run recall --version   # run the command
uv run recall install     # connect this copy, to try your changes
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
| `install.sh` | The installer that people download |
| `.github/workflows/tests.yml` | Runs the tests on Linux and macOS for each pull request |
