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

Then add the two skills, which are written instructions for using Recall well:

```bash
mkdir -p ~/.claude/skills ~/.agents/skills
for skill in recall-resume recall-handoff; do
  ln -s "$PWD/src/recall/skills/$skill" ~/.claude/skills/
  ln -s "$PWD/src/recall/skills/$skill" ~/.agents/skills/
done
```

Last, add the hooks, which save your prompts and the replies. In `~/.claude/settings.json`,
merge this with what is already there, using the full path that `command -v recall` prints:

```json
{
  "hooks": {
    "UserPromptSubmit": [
      { "hooks": [{ "type": "command", "command": "/full/path/recall hook --assistant claude-code", "timeout": 10 }] }
    ],
    "Stop": [
      { "hooks": [{ "type": "command", "command": "/full/path/recall hook --assistant claude-code", "timeout": 10 }] }
    ],
    "StopFailure": [
      { "hooks": [{ "type": "command", "command": "/full/path/recall hook --assistant claude-code", "timeout": 10 }] }
    ]
  }
}
```

Do the same in `~/.codex/hooks.json` with `--assistant codex` and without `StopFailure`,
which Codex does not have. Then type `/hooks` in Codex and trust them.

If the first command says its folder is not on your `PATH`, run `uv tool update-shell` and
open a new terminal. Restart any open Claude Code or Codex session.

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

The log keeps your prompts and the final reply to each one for 14 days. Common key and
password formats are hidden before anything is saved, but this cannot catch every secret.

The assistant that resumes a task gives the verdicts in `recall checks`, so treat them as
an estimate.

## Disconnecting

To disconnect, run `claude mcp remove --scope user recall`, `codex mcp remove recall` and
`uv tool uninstall recall`, then delete the four skill links and the hooks.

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
