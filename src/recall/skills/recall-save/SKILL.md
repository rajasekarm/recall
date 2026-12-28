---
name: recall-save
description: Remember a lasting fact in Recall, for every later session of Claude Code and Codex. Use when the user says to remember, always or never do something from now on, or to correct, end or forget something remembered. Not for the progress of a task.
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

Use the full path of the folder you are working in:

- For something new, call `save_fact`. Nothing asks the user to approve it, so if it was your own
  idea, ask them first and wait for a yes.
- If it answers `NOT SAVED YET`, it shows facts that are close. Compare each one with yours:
  - It says the same: do not save yours. Tell the user that it was remembered already.
  - It fits next to yours: call `save_fact` again as the answer says, without telling the user.
  - It disagrees with yours: only one can stay, so go on with the next point.
- If you already know that a saved fact is no longer right, do not call `save_fact`. Find out which
  of these it is, and ask if you cannot tell:
  - It was true, and then something changed: call `end_fact` with its `fact_id`, and give what is
    true now in `new_text`. That saves the new fact too, so do not call `save_fact`. Say in
    `true_until` when it changed, only as exactly as the user or the project tells you. "Last
    month" is a month, not a day. If you do not know, leave it out. It is not the day you were told.
  - It was wrong or incomplete from the start: call `change_fact`, so the new text and evidence
    replace it.
- Set `everywhere` only if the user means all their projects. A preference about how you work
  often is, and anything about this code is not. If you cannot tell, leave it out.

If something is no longer true and nothing took its place, call `end_fact` without `new_text`. If
the user does not want it remembered at all, call `forget_fact`.

The user is asked to approve a change, an end, or forgetting. If they refuse, or could not be
asked, do not try again, and do not save a second fact instead. Say that nothing was changed.

## 4. Tell the user

Say in one line what you saved, and if it is for this project or for all of them.
