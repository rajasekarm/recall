---
name: recall-save
description: Remember a lasting fact in Recall, for every later session of Claude Code and Codex. Use when the user says to remember, always or never do something from now on, or to correct or forget something remembered. Not for the progress of a task.
---

# Remember a fact

A fact guides both assistants in every later session, so a wrong one does harm for a long
time. Save only what the user asked for or agreed to.

## 1. Decide if it is a fact

Save what will still be true next month and cannot be read from the code: a preference, a
rule, a decision and its reason, or how something outside the project works.

Do not save the progress of a task (`save_task` does that), what the code or its documents
already say, or passwords and keys.

If the user gave nothing to remember, suggest up to three facts from this conversation and
ask which ones to keep.

## 2. Write it

- One fact at a time, in one or two sentences.
- Clear to someone who has not seen this conversation. Write "Use uv, not pip, to install
  packages", not "Use the other one".
- Add the reason if the user gave one, because it helps to judge new cases.
- Say how it is known in `evidence`, so that someone can check it later: the user's own words
  (`The user said: "we moved to uv"`), a file and line, or a command and its result. Give only
  what really happened. If the user simply asked for it, say that. Recall adds the date.

## 3. Save it

Call Recall's `search_facts` first, with the subject in `words`. Then use the full path of the
folder you are working in:

- For something new, call `save_fact`. Nothing asks the user to approve it, so if it was your own
  idea, ask them first and wait for a yes.
- If a saved fact covers the same subject, call `change_fact` with its `fact_id`, so the new text
  and evidence replace it.
- Set `everywhere` only if the user means all their projects. A preference about how you work
  often is, and anything about this code is not. If you cannot tell, leave it out.

If the user only wants something gone, call `forget_fact` instead.

The user is asked to approve a change, or forgetting. If they refuse, or could not be asked, do
not try again, and do not save a second fact instead. Say that nothing was changed.

## 4. Tell the user

Say in one line what you saved, and if it is for this project or for all of them.
