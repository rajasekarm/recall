---
name: recall-howto
description: Remember or reuse the steps of repeated work in Recall, shared by Claude Code and Codex. Use when the user says to remember how something was done, asks to do it the same way as before, or wants to correct or forget saved steps. Not for single facts or for the progress of a task.
---

# Save or follow a how-to

A how-to is a list of steps that worked. Later sessions of both assistants carry it out, so a
wrong step does real harm. Save only what you saw working.

## Follow one

1. Call Recall's `find_howtos` with the full path of the folder you are working in, and what the
   user wants to do in `words`. If you know its number, send `howto_id` instead.
2. If nothing fits, say so, and do the work without it.
3. Follow the steps in order, and read the pitfalls first. Check that each step still fits the
   project. Before a step that cannot be undone or that other people will see, ask the user, as
   you would without a how-to.
4. Do the check at the end, and tell the user the result.
5. If a step failed, changed or was missing, correct the how-to as below.

## Save one

1. Call `find_howtos` with the subject in `words`. If one already covers it, change that one.
2. Do not save it if a script or document in the project already gives the steps. Say where they
   are instead.
3. Write it from what really happened in this session, or from the task record:
   - `name` and `when_to_use`: every session sees only these two, so make it clear when it fits.
   - `steps`: numbered, with exact commands and files, in about ten lines, because the user has to
     check them. Leave out detours. Write a placeholder such
     as `<version>` for what differs each time. Mark steps that need the user's decision.
   - `how_to_check`: what to run or look at in the end, and what it should show.
   - `pitfalls`: what failed on the way and what to do instead. The `failed` notes of the task
     have this.
   - `evidence`: when it worked, such as the task and the result you saw. If the user told you
     the steps and nobody ran them yet, say that.
   - `everywhere`: only if it works in all the user's projects.
4. If this was your own idea after finished work, let the user see your full result first:
   - In Claude Code, end your result with one line that offers the how-to. Do step 5 when the user
     says yes, not before.
   - In Codex, write your result, then go on with step 5 in the same turn.
5. Call `save_howto`. Put what you finished and what the check showed in `result`, because the user
   sees that with the question. This shows them the steps and asks them to approve. Never put
   passwords or keys in it, only where they are kept.

## Change or forget one

Read it first with its `howto_id`. Then call `change_howto` with only the fields that change, each
one complete, and new `evidence`. If the user wants it gone, call `forget_howto`.

The user is asked to approve this too. If they refuse, or could not be asked, do not try again.
Say that nothing was saved.
