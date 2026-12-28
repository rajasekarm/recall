# Recall

## What is Recall?

Recall is a memory that Claude Code and Codex share. On its own, neither one knows what you did in
the other. Recall keeps your tasks, facts and how-tos in one file on your machine, and both can read
it and add to it.

So if one of them runs out of tokens halfway through a task, you can continue in the other,
without explaining it all again. [Install it](#installing-it) with one command.

## What can you do with it?

| You want to | Say, in either assistant |
| --- | --- |
| [Continue a task](#handing-over-a-task) that you started in the other one | "Continue the work from Recall" |
| [Have both know a fact](#remembering-facts) from now on | "Remember that we use uv, not pip" |
| [Find out how something was solved](#searching-earlier-tasks) | "How did we fix the database lock?" |
| [Repeat steps that worked](#repeating-what-worked) | "Remember how we did this" |
| [Take back a bad save](#handing-over-a-task) | "Go back to the earlier version of this task" |

You can also [see, search and delete](#seeing-what-is-saved) everything in the terminal, with the
`recall` command.

## Which kinds of memory does it have?

| Memory | What it holds | Example | How it gets there |
| --- | --- | --- | --- |
| **Working memory** | The task you are on: its goal, what is done, what is next, what failed | "The login fix is half done, and one test still fails" | The assistant saves it as it works |
| **Task history** (episodic) | Earlier tasks, including what was tried and did not work | "The login bug was an expired cookie" | Every saved task becomes history |
| **Facts** (semantic) | What is true, with evidence and dates | "Use uv, not pip" | You ask, or the assistant suggests it |
| **How-tos** (procedural) | Steps that worked, how to check them, and the pitfalls | "How to add a payment provider" | You ask or the assistant offers, and you approve it |

Behind these is a [work log](#the-work-log) of your prompts and the replies from the last 14 days.
It fills in what happened after the last save, for example when a session stopped suddenly.

## Architecture

```
Claude Code ──┬── MCP tools ──┐
              └── hooks ──────┤
                              │
Codex ────────┬── MCP tools ──┼──► Recall's code ──► ~/.recall/recall.db
              └── hooks ──────┤    (Python)          (SQLite)
                              │
You ───────────── terminal ───┘
```

There are three ways in, and all of them use the same code and the same file:

| Way in | Who starts it | What it does |
| --- | --- | --- |
| **MCP tools** | The assistant, when it decides to | Save, resume, search, change and undo |
| **Hooks** | The app, at fixed moments | Load your facts and the names of how-tos when a session starts, keep the work log, and remind Claude Code to save |
| **`recall` command** | You | Show, search, undo and delete |

Four skills, such as `/recall-resume`, tell the assistants how to use the tools.

For example, this happens when you say "remember that we use uv":

1. The assistant calls the MCP tool `save_fact`, with the fact and the evidence for it.
2. A small Recall program on your machine receives the call. The assistant starts it by itself, and
   it opens no network port.
3. Recall hides common key formats and compares the fact with the ones you have. If one is close, the
   assistant first has to check that they do not repeat or contradict each other.
4. Recall writes the fact to SQLite, and the assistant tells you that it was saved.

**Why it is built this way**

- **The tools give no direct access to the database.** So Recall can look for duplicates, ask for
  your yes and keep old versions, which an assistant that writes its own SQL could skip.
- **Hooks do not depend on the assistant.** It can forget to call a tool, but the app runs the hooks
  either way.
- **SQLite needs no server.** Both assistants can use the file at once: many can read while one
  writes, and a second writer waits its turn.
- **Search runs on your machine.** It compares words, with SQLite's own search for tasks, and
  meaning, with a small local model and [sqlite-vec](https://github.com/asg017/sqlite-vec).

What an assistant reads from Recall does become part of its conversation. See
[where your data goes](#where-your-data-goes).

## Installing it

You need [Claude Code](https://code.claude.com/docs), [Codex](https://learn.chatgpt.com/docs),
or both, and Git. Then run:

```bash
curl -LsSf https://raw.githubusercontent.com/rajasekarm/recall/main/install.sh | sh
```

This installs Recall with its own copy of Python, using [uv](https://docs.astral.sh/uv/), and
downloads a 55 MB search model. Together they take about 250 MB of disk space. It looks for the `claude` and `codex` commands, connects each one it finds, and prints every
file it changed. Run it again to update Recall, or after you install the other assistant.

Two things are left for you:

- **Restart** any open Claude Code or Codex session. After an update, an open session keeps
  working with the older version until you restart it. If an update changes too much for that,
  Recall's tools stop in that session and say that you need to restart it. Codex can keep the
  older version running after you close it. When no Codex session is working, run
  `codex app-server daemon restart`.
- **In Codex, trust Recall's hooks.** Codex asks about all new hooks when it starts, or you
  can type `/hooks`. Until you do, handoffs work, but Codex sessions are not logged and do not
  start with your facts. An update can add a hook, and then Codex asks about the new one.

<details>
<summary>What the installer changes</summary>

| What | Claude Code | Codex |
| --- | --- | --- |
| Tools | `~/.claude.json` | `~/.codex/config.toml` |
| Hooks for the work log, facts, how-tos and reminders | `~/.claude/settings.json` | `~/.codex/hooks.json` |
| Permission to save, resume and search without asking | `~/.claude/settings.json` | not needed |
| Links to the four skills | `~/.claude/skills/` | `~/.agents/skills/` |

It changes only Recall's own entries. Before it changes a hooks or settings file, it keeps a
copy in `~/.recall/backups/`. Under `permissions` in `~/.claude/settings.json`, the
`mcp__recall__` lines in `allow` run without asking, and those in `ask` always ask. You can
move a line to the other list, and an update leaves it where you put it.

</details>

## Handing over a task

To try it:

1. In Claude Code, start a task that takes a few steps. It should save its progress by
   itself. To be sure of a complete record, run `/recall-handoff`.
2. Stop halfway through it.
3. Open Codex in the same folder and run `$recall-resume`, or say "continue the work from
   Recall".

Claude Code tends to forget to save, so Recall reminds it when files change and nothing was saved
for a while. It looks at Git after each command and edit, which takes 0.1 to 0.3 seconds, or
longer in a very large project: about 0.7 seconds with 50,000 files.
You do not see the reminder, only the save that follows. A trivial change, such as a typo, needs
no record.

Notes on what was tried and failed are never replaced. Each save adds to them, so the next
assistant sees every dead end and not just the latest one.

It works the same the other way round, with `$recall-handoff` in Codex and `/recall-resume`
in Claude Code.

**If a record goes wrong**, for example because a save replaced good notes, say "go back to the
earlier version of this task" in either assistant, or run `recall undo 3` in the terminal.

- **Every save keeps the version before it**, for as long as the task exists. `recall versions 3`
  shows what each save changed.
- **It changes only the notes in Recall**, never your code or Git.
- **Nothing is lost.** Going back is a new version, so you can undo it too. That is why it does not
  ask first, unlike changing a fact.
- **The whole record goes back**, with its status, its branch and its notes on failed attempts. The
  notes that went away are still shown when the task is resumed, so a dead end is not tried twice.
- Versions that were replaced before you installed this update cannot be brought back.

## Remembering facts

A fact is something that stays true between tasks, such as "use uv, not pip" or "ask before
every commit". Say "remember that ..." in either assistant, or run `/recall-save` in Claude
Code or `$recall-save` in Codex.

- **Saving is seamless.** When you ask an assistant to remember something, it saves it without a
  prompt and says in one line what it saved. If it is the assistant's own idea, it should ask
  you in the conversation first. That is an instruction it follows, not a lock.
- **Nothing twice, and nothing that disagrees.** Before a new fact is saved, Recall shows the
  assistant the saved ones about something close, and the assistant compares them. If one says the
  same, nothing new is saved. If one disagrees, it asks for your yes to replace it. If they fit
  together, the new one is saved, and you notice nothing. The assistant judges, so it can be wrong.
- **Changing, ending or forgetting a fact takes your yes.** Claude Code asks because of a permission
  rule. In Codex, Recall asks the question itself, so neither Codex's automatic reviewer nor
  "Always allow" can answer for you. Where Codex cannot show the question, nothing is changed:
  with approvals off, and in `codex exec`.
- **A fact is for one project** unless you say that it is for all of them. If you want an
  exception in one project, both facts stay, and the one for the project counts there.
- **New sessions start with your facts**, up to about 1,500 tokens of them. If they do
  not all fit, the list leaves out the evidence first. Search finds the rest, by word and by
  meaning, so "weight" finds a fact about "weights".
- **Every fact has evidence and a date**: what you said, a file, or a command's result, and the
  day it was saved. Facts saved by an older Recall show "none recorded" until you ask an
  assistant to add it.
- **A corrected fact keeps its old text and evidence**, with the dates it was in use.
  `recall fact 3` shows them.
- **A fact that stops being true becomes history.** Say "we moved from pip to uv last month". The
  old fact gets the date it was true until, and the new one takes its place, with one yes for both.
  New sessions no longer start with the old one, and search shows it as "NO LONGER TRUE". The date
  can be a day, a month, a year or unknown, so nobody has to make one up.

## Searching earlier tasks

Every task record stays after the work is done, so both assistants can look up how something was
solved, and what was tried and did not work. They search by themselves before they start on
something. You can also ask, such as "how did we fix the database lock?", or run
`recall search database lock` in the terminal.

- **Nothing to fill in.** Whatever was saved during a task is its history, including tasks from
  before this feature.
- **By name and by meaning.** A task with the exact name you ask for, such as `SQLITE_BUSY`, comes
  first. After it come the ones closest in meaning, even if they use other words.
- **It says when nothing fits.** The closest tasks are still listed by title, because it cannot
  always tell: in tests with made-up tasks and facts, it missed the fit for about 1 in 12 questions
  that had an answer, and saw one for about half of those that had none.
- **It runs on your machine.** The search model is
  [Granite Embedding Small R2](https://huggingface.co/ibm-granite/granite-embedding-small-english-r2)
  from IBM. It is made for English. If it is missing, search still compares words.
- **It searches this project** unless you ask for all of them.

## Repeating what worked

A how-to is the steps of work that comes back, such as a release or adding one more payment
provider. Say "remember how we did this" after some work, or run `/recall-howto` in Claude Code or
`$recall-howto` in Codex. When a task is finished, Recall also reminds the assistant to offer one if
the steps will be repeated.

- **Each one has** a name, when to use it, the steps, how to check that it worked, the pitfalls,
  and the evidence that it worked before.
- **Saving, changing and forgetting take your yes.** You see the result of the work and
  the steps in the question. A wrong fact
  misleads, but a wrong how-to is carried out. Codex cuts a question that is taller than its
  window, so a long one says what its last line must be. There, No is selected
  first, so pressing Enter changes nothing.
- **New sessions start with the names** and when to use them, up to about 400 tokens. The
  steps are read when the work fits.
- **Approving a how-to is not approval to run it.** The assistant is told to still ask before a
  step that cannot be undone or that others will see. That is an instruction, not a lock.
- **A corrected how-to keeps its old version.** `recall howto 3` shows both.
- **A how-to is for one project** unless you say that it works in all of them.

If a script can do the whole job, a script is better. A how-to is for work that needs judgment
between the steps.

To save how-tos in Claude Code without a prompt, move `mcp__recall__save_howto` from `ask` to
`allow` in `~/.claude/settings.json`. Codex always asks.

## Seeing what is saved

| Command | What it does |
| --- | --- |
| `recall tasks` | Lists the open tasks of this project. Add `--all` or `--done` for more |
| `recall show 3` | Shows everything saved about task 3. Add `--version 2` for what it said earlier |
| `recall versions 3` | Shows what each save changed in the record of task 3 |
| `recall undo 3` | Undoes the last change to that record. Add `--to 2` to go back to version 2 |
| `recall search <words>` | Finds the five closest tasks in this project. Add `--all` for every project |
| `recall delete 3` | Deletes task 3 and its earlier versions for good |
| `recall facts` | Lists what both assistants know in this project. Add `--all` for every project, and for ended and forgotten facts |
| `recall fact 3` | Shows fact 3, its evidence, when it ended, and what it said before. Add `--delete` to delete it for good |
| `recall howtos` | Lists the how-tos you can use in this project. Add `--all` for every project and forgotten ones |
| `recall howto 3` | Shows how-to 3 and what it said before. Add `--delete` to delete it for good |
| `recall checks` | Shows how often a resumed record was correct, incomplete or wrong |
| `recall log` | Shows the latest logged prompts and replies of this project |
| `recall log --delete` | Deletes the whole log of this project |
| `recall pause` | Stops logging this project. `recall unpause` starts it again |
| `recall doctor` | Checks that the tools, hooks and skills still work in both assistants |

## The work log

The log keeps your prompts and the final reply to each one for 14 days. Common key and
password formats are hidden before anything is saved, but this cannot catch every secret.

Resuming a task loads only what was said about it since its last save. Chat from sessions that
never saved or resumed a task is left out, and the assistant is told how much there was, so it
can ask for it if something is unexplained. Unrelated questions asked in the task's own session
still come along, because Recall cannot tell them apart. If a session moved on to a second task,
resuming the first one also shows the start of later prompts that were not clearly about either.

The assistant that resumes a task gives the verdicts in `recall checks`, so treat them as
an estimate.

## Removing it

`recall uninstall` disconnects both assistants and removes the command, but keeps your data
in case you come back. `recall uninstall --delete-data` deletes them as well. uv stays, because
other programs may use it.

## Where your data goes

Your tasks, facts and how-tos are kept in `~/.recall/recall.db` on this machine. Resuming a task
sends its record to the company behind that assistant, starting a session sends the facts and the
names of how-tos, and searching or reading sends what it finds. The search model itself sends nothing.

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
| `evals/` | Measures how well search works, `uv run python evals/search.py`, and how often a repeated or conflicting fact is missed, `uv run python evals/saves.py` |
| `install.sh` | The installer that people download |
| `.github/workflows/tests.yml` | Runs the tests on Linux and macOS for each pull request |
