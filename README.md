# Recall

Recall is a memory that Claude Code and Codex share. You can stop a coding task in one and
continue it in the other, and tell either one a fact that both will know from then on.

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
  can type `/hooks`. Until you do, handoffs work, but Codex sessions are not logged and do not
  start with your facts. An update can add a hook, and then Codex asks about the new one.

<details>
<summary>What the installer changes</summary>

| What | Claude Code | Codex |
| --- | --- | --- |
| Tools | `~/.claude.json` | `~/.codex/config.toml` |
| Hooks for the work log and facts | `~/.claude/settings.json` | `~/.codex/hooks.json` |
| Permission to save and resume tasks without asking | `~/.claude/settings.json` | not needed |
| Links to the three skills | `~/.claude/skills/` | `~/.agents/skills/` |

It changes only Recall's own entries. Before it changes a hooks or settings file, it keeps a
copy in `~/.recall/backups/`. Under `permissions` in `~/.claude/settings.json`, the
`mcp__recall__` lines in `allow` run without asking, and those in `ask` always ask. You can
move a line to the other list, and an update leaves it where you put it.

</details>

**Try a handoff**

1. In Claude Code, start a task that takes a few steps. It should save its progress by
   itself. To be sure of a complete record, run `/recall-handoff`.
2. Stop halfway through it.
3. Open Codex in the same folder and run `$recall-resume`, or say "continue the work from
   Recall".

It works the same the other way round, with `$recall-handoff` in Codex and `/recall-resume`
in Claude Code.

## Remembering facts

A fact is something that stays true between tasks, such as "use uv, not pip" or "ask before
every commit". Say "remember that ..." in either assistant, or run `/recall-save` in Claude
Code or `$recall-save` in Codex.

- **Nothing is saved without your yes.** An assistant may suggest a fact, and both ask for
  your approval before they save, change or forget one. The exception is Codex, if you turn
  approvals off or choose "Always allow": then only its instructions tell it to ask.
- **A fact is for one project** unless you say that it is for all of them.
- **New sessions start with your facts**, up to about 1,500 tokens of them. The rest are found
  by search.
- **A corrected fact keeps its old text**, which `recall fact 3` shows.

## Seeing what is saved

| Command | What it does |
| --- | --- |
| `recall tasks` | Lists the open tasks of this project. Add `--all` or `--done` for more |
| `recall show 3` | Shows everything saved about task 3 |
| `recall delete 3` | Deletes task 3 for good |
| `recall facts` | Lists what both assistants know in this project. Add `--all` for every project and forgotten facts |
| `recall fact 3` | Shows fact 3 and what it said before. Add `--delete` to delete it for good |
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

`recall uninstall` disconnects both assistants and removes the command, but keeps your data
in case you come back. `recall uninstall --delete-data` deletes them as well. uv stays, because
other programs may use it.

## Where your data goes

Your tasks and facts are kept in `~/.recall/recall.db` on this machine. Resuming a task sends
its record to the company behind that assistant, and starting a session sends the facts.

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
