---
name: recall-handoff
description: Write a complete record of the current coding task to Recall before the user switches to another assistant or stops for now. Use when the user says they are switching, handing over, pausing or running out of tokens. Not for finishing a task.
---

# Hand this task over

The next assistant sees the record and the code, but nothing of this conversation. Tokens
may be nearly gone, so save first and check afterwards.

## 1. Save straight away

Call Recall's `save_task` tool with the full path of the folder you are working in.

- If this task already has a record, send its `task_id` and latest `version`. If you do not
  know them, call `resume_task` first.
- Otherwise leave both out, and send a `title` and `goal`.

Write each field so that someone who was not here can act on it:

| Field | What to write |
| --- | --- |
| `goal` | What the user asked for, with every limit and preference they gave |
| `done` | What is finished, and the files it is in. Mark anything you have not tested |
| `next` | The very next step, and any half-finished edit: which file, and what is missing |
| `failed` | What you tried that did not work, and why |
| `how_to_test` | The exact commands, with anything that must be running first |

A field you send replaces the old text, so include what is still true from before. Only
`failed` is different: Recall adds it to the earlier notes, so send just what is new. Never
write passwords, keys or tokens. Say where they are kept instead.

## 2. Check what you saved

Compare it with `git status` and what you know. If something is wrong or missing, call
`save_task` again with the new version.

## 3. Tell the user

Say that the task is saved, give its number and next step, and mention any files that are
not committed. They can continue in the other assistant, in the same folder, with
`/recall-resume` in Claude Code or `$recall-resume` in Codex.

Do not commit, push or tidy up files unless the user asks.
