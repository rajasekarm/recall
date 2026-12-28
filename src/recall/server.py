"""The MCP server: how an assistant reaches Recall.

Claude Code and Codex each start their own copy with `recall mcp`, talk to it over stdin
and stdout, and stop it when they close. MCP builds each tool's input form from the
function's type hints, and shows the docstring to the model.
"""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated, Literal

from mcp.server import MCPServer
from mcp.server.elicitation import AcceptedElicitation, ElicitationResult
from mcp.server.mcpserver import Context, Elicit, Resolve
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from recall import __version__, facts, handoff, history, howtos, versions
from recall.store import OutdatedRecall, RecallError, Store

# Codex may only look at the first 512 characters, so the essentials come first.
INSTRUCTIONS = """\
Recall keeps a record of where a coding task stands, so Claude Code and Codex can continue \
each other's work, and facts that stay true between tasks. A session can stop without warning, \
so save during the work, not at the end.

- To continue earlier work, call resume_task first, then check its notes against the code.
- When you start work that will change files, call save_task with a title and goal.
- Update it after each finished step, when an approach fails, and when the goal changes.
- Set status to done when the user's goal is met.
- Before you start a task or look for the cause of a problem, call search_history to see what was \
done or tried before.
- If the user wants to undo a change to a task record, call task_versions and then undo_task.

Each update needs the version from your last save. If an update is refused, someone else saved \
first: merge the newer record it returns, then try again. Keep each field short, and make "next" \
exact enough for someone who has not seen this conversation. Do this without asking the user or \
announcing every save. Do not create records for questions or for trivial \
changes such as a typo, but do for a bug fix, even a small one.

Facts are different, because each one guides every later session of both assistants. Nothing \
stops a save, so it is up to you to save only what the user wants.
- When the user asks you to remember something lasting, call save_fact, and say in one line what \
you saved.
- When you notice a lasting preference, rule or decision, ask in one line if you should remember \
it, and call save_fact only after a yes. Do not ask about what the code or its documents say.
- If a fact was true and something changed, call end_fact, and give what is true now as new_text. \
If it was wrong from the start, call change_fact. Do not save a second one that disagrees.
- save_fact may answer that it has not saved yet, and show facts that are close. Compare them and \
do what it says, so that nothing is kept twice and no two facts disagree.
- If you were not shown any facts from Recall in this session, call search_facts before you \
start on a task.

How-tos are the steps of work that will be repeated, such as a release.
- When the work fits a how-to, read it with find_howtos before you start, and follow it.
- When the user asks you to remember how something is done, or you finish work that they will \
repeat, call save_howto. The user is asked to approve it, and has to know the result by then. So \
first save the task as done and write your result to the user, then call it in the same turn.
- If a step failed or was missing, call change_howto after the work is done.
"""

Folder = Annotated[str, Field(description="Full path of the folder you are working in")]
FactText = Annotated[
    str, Field(description="One fact in one or two sentences, clear without this conversation")
]
Evidence = Annotated[
    str,
    Field(
        description="How this is known, in a few words: what the user said, a file and line, or "
        "a command and its result. Only what really happened, never a guess"
    ),
]

HowtoName = Annotated[
    str, Field(description="What it does, in a few words, such as: Release a new version")
]
WhenToUse = Annotated[
    str, Field(description="One sentence that tells a later session when this fits")
]
Steps = Annotated[
    str,
    Field(
        description="Numbered steps in order, with exact commands and files, short enough for the "
        "user to check: about ten lines. Only steps that really worked, and a placeholder such as "
        "<version> for what differs each time"
    ),
]
HowToCheck = Annotated[
    str, Field(description="What shows that it worked: a command and what it should print")
]
Pitfalls = Annotated[
    str, Field(description="What goes wrong or was tried and failed, and what to do instead")
]
HowtoEvidence = Annotated[
    str,
    Field(
        description="When these steps worked, in a few words: the task and the result that was "
        "seen, or what the user said. Never a guess"
    ),
]
# Claude Code tends to ask before it writes its result, whatever it is told. It shows what a tool is
# given, so this puts the result in the question itself.
Result = Annotated[
    str,
    Field(
        min_length=1,
        description="Shown to the user with the question, and not saved: what you just finished, "
        "and what the check really showed, in one or two sentences. If there was no work, say "
        "where the steps come from. Your full result still belongs in your message",
    ),
]
HowtoId = Annotated[int, Field(description="The number of the how-to")]


class Consent(BaseModel):
    """The form that Codex shows. It has to have a field, because Codex can answer an empty
    form by itself. Codex selects the first answer, so that is the one that changes nothing."""

    answer: Literal["No", "Yes"] = Field(title="Your answer")


# Codex cuts a question that does not fit in the window, without a sign and without scrolling. So
# a question that is longer than a small window has room for says how to tell.
WINDOW_LINES, WINDOW_WIDTH = 8, 76
LAST_LINE = "End of the question."


def _ask(question: str) -> Elicit[Consent]:
    """Nobody should approve something without knowing that a part of it is not shown."""
    if sum(1 + len(each) // WINDOW_WIDTH for each in question.splitlines()) > WINDOW_LINES:
        question = (
            f'If you cannot see the last line, "{LAST_LINE}", make the window taller before you '
            f"answer.\n\n{question}\n\n{LAST_LINE}"
        )
    return Elicit(question, Consent)


def build_server(assistant: str) -> MCPServer:
    # A new fact is saved without a prompt, but one that is there already is only changed, ended or
    # forgotten with the user's yes. A how-to also needs a yes when it is new, because a wrong
    # one is carried out. Claude Code asks because of a rule that the installer adds.
    # Codex asks about tools marked as destructive, but its automatic reviewer may answer in the
    # user's place. So in Codex, Recall asks by itself with a form, which Codex always leaves to
    # the user, and the mark is off so that nobody is asked twice.
    asks_itself = assistant == "codex"

    def may_change(
        folder: str,
        fact_id: int,
        text: str,
        evidence: str,
        everywhere: bool | None,
    ) -> Consent | Elicit[Consent]:
        if not asks_itself:
            return Consent(answer="Yes")
        with _store() as store:
            question = facts.change_question(store, folder, fact_id, text, evidence, everywhere)
        return _ask(question)

    def may_end(
        folder: str, fact_id: int, evidence: str, true_until: str, new_text: str | None
    ) -> Consent | Elicit[Consent]:
        if not asks_itself:
            return Consent(answer="Yes")
        with _store() as store:
            return _ask(facts.end_question(store, folder, fact_id, evidence, true_until, new_text))

    def may_forget(folder: str, fact_id: int) -> Consent | Elicit[Consent]:
        if not asks_itself:
            return Consent(answer="Yes")
        with _store() as store:
            return _ask(facts.forget_question(store, folder, fact_id))

    def may_save_howto(
        folder: str,
        result: str,
        name: str,
        when_to_use: str,
        steps: str,
        how_to_check: str,
        evidence: str,
        pitfalls: str,
        everywhere: bool,
    ) -> Consent | Elicit[Consent]:
        if not asks_itself:
            return Consent(answer="Yes")
        with _store() as store:
            question = howtos.save_question(
                store,
                folder,
                result,
                everywhere,
                name=name,
                when_to_use=when_to_use,
                steps=steps,
                how_to_check=how_to_check,
                evidence=evidence,
                pitfalls=pitfalls,
            )
        return _ask(question)

    def may_change_howto(
        folder: str,
        howto_id: int,
        evidence: str,
        name: str | None,
        when_to_use: str | None,
        steps: str | None,
        how_to_check: str | None,
        pitfalls: str | None,
        everywhere: bool | None,
    ) -> Consent | Elicit[Consent]:
        if not asks_itself:
            return Consent(answer="Yes")
        with _store() as store:
            question = howtos.change_question(
                store,
                folder,
                howto_id,
                everywhere,
                name=name,
                when_to_use=when_to_use,
                steps=steps,
                how_to_check=how_to_check,
                pitfalls=pitfalls,
                evidence=evidence,
            )
        return _ask(question)

    def may_forget_howto(folder: str, howto_id: int) -> Consent | Elicit[Consent]:
        if not asks_itself:
            return Consent(answer="Yes")
        with _store() as store:
            return _ask(howtos.forget_question(store, folder, howto_id))

    server = MCPServer("recall", instructions=INSTRUCTIONS, version=__version__)

    @server.tool(
        structured_output=False,
        annotations=ToolAnnotations(
            title="Save task progress", destructive_hint=False, open_world_hint=False
        ),
    )
    def save_task(
        context: Context,
        folder: Folder,
        task_id: Annotated[
            int | None, Field(description="The task to update. Leave out to create a new one")
        ] = None,
        version: Annotated[
            int | None, Field(description="The version you last read or saved. Needed to update")
        ] = None,
        title: Annotated[str | None, Field(description="A few words. Needed to create")] = None,
        goal: Annotated[
            str | None,
            Field(description="What the user wants, with any limits they set. Needed to create"),
        ] = None,
        done: Annotated[
            str | None,
            Field(description="Everything finished so far, where it is, and why it was done so"),
        ] = None,
        next: Annotated[
            str | None, Field(description="The very next step, exact enough to start on")
        ] = None,
        failed: Annotated[
            str | None,
            Field(
                description="What was tried and did not work, and why. Send only what is new: it "
                "is added to the earlier notes, which stay. If one of those was wrong, add that"
            ),
        ] = None,
        how_to_test: Annotated[
            str | None, Field(description="Commands that show whether the work is correct")
        ] = None,
        status: Literal["active", "paused", "done"] | None = None,
        record_check: Annotated[
            Literal["correct", "incomplete", "wrong"] | None,
            Field(description="Only on the first save after resuming: how good the record was"),
        ] = None,
        check_note: Annotated[
            str | None, Field(description="With record_check: what was missing or wrong")
        ] = None,
    ) -> str:
        """Create or update the record of the current task, so another assistant can continue it.

        Fields you leave out keep their saved text. A field you send replaces the old text, so
        send all of it, except for failed, which is added to it. Recall adds the branch and the
        state of the files itself. Do not put passwords or keys in any field.
        """
        with _store() as store:
            return handoff.save(
                store,
                assistant,
                folder,
                task_id,
                version,
                record_check,
                check_note,
                _session(context),
                title=title,
                goal=goal,
                done=done,
                next=next,
                failed=failed,
                how_to_test=how_to_test,
                status=status,
            )

    @server.tool(
        structured_output=False,
        annotations=ToolAnnotations(
            title="Resume a task", read_only_hint=True, open_world_hint=False
        ),
    )
    def resume_task(
        context: Context,
        folder: Folder,
        task_id: Annotated[
            int | None, Field(description="Leave out to find the task for the current branch")
        ] = None,
        more_log: Annotated[
            bool,
            Field(description="Include older prompts and replies, if the first answer falls short"),
        ] = False,
        other_chat: Annotated[
            bool,
            Field(
                description="Never on the first call. Adds chat that is probably unrelated, for "
                "when an earlier answer said some was left out and Git shows unexplained work"
            ),
        ] = False,
    ) -> str:
        """Read the record of an earlier task, and what was said about it and changed since then.

        Returns a list to choose from if it is not clear which task is meant. Check the record
        against the code before you rely on it.
        """
        with _store() as store:
            return handoff.resume(
                store, assistant, folder, task_id, more_log, _session(context), other_chat
            )

    @server.tool(
        structured_output=False,
        annotations=ToolAnnotations(
            title="See versions of a task", read_only_hint=True, open_world_hint=False
        ),
    )
    def task_versions(
        folder: Folder,
        task_id: Annotated[int, Field(description="The task to look at")],
        version: Annotated[
            int | None,
            Field(description="Read this version in full. Leave out to list what each one changed"),
        ] = None,
    ) -> str:
        """See what a task record said before, and what each save changed.

        Use it when the user asks for this, or to find the version to go back to with undo_task.
        """
        with _store() as store:
            return versions.look(store, task_id, version)

    # This does not ask for a yes, unlike changing a fact. Any save may already replace a task
    # record without one, and going back loses nothing, because it can be undone as well.
    @server.tool(
        structured_output=False,
        annotations=ToolAnnotations(
            title="Undo changes to a task", destructive_hint=False, open_world_hint=False
        ),
    )
    def undo_task(
        folder: Folder,
        task_id: Annotated[int, Field(description="The task whose record should go back")],
        version: Annotated[int, Field(description="The newest version, from task_versions")],
        back_to: Annotated[int, Field(description="The version whose text should come back")],
    ) -> str:
        """Put a task record back to what it said in an earlier version.

        Only call this when the user asked for it. It changes the notes in Recall and never the
        code or Git. Going back is saved as a new version, so it can be undone too.
        """
        with _store() as store:
            return versions.undo(store, folder, task_id, version, back_to)

    @server.tool(
        structured_output=False,
        annotations=ToolAnnotations(
            title="Search earlier tasks", read_only_hint=True, open_world_hint=False
        ),
    )
    def search_history(
        folder: Folder,
        query: Annotated[
            str,
            Field(description="The problem or subject, with exact names such as an error code"),
        ],
        everywhere: Annotated[
            bool, Field(description="Search all the user's projects, not just this one")
        ] = False,
    ) -> str:
        """Find earlier tasks like this one: how they were solved, and what was tried and failed.

        Use it before you start a task or debug a problem, and when the user asks what was done
        before. It finds the same meaning in other words, and says so when nothing clearly fits.
        """
        with _store() as store:
            return history.search(store, folder, query, everywhere)

    @server.tool(
        structured_output=False,
        annotations=ToolAnnotations(
            title="Remember a fact", destructive_hint=False, open_world_hint=False
        ),
    )
    def save_fact(
        folder: Folder,
        text: FactText,
        evidence: Evidence,
        everywhere: Annotated[
            bool,
            Field(description="True only if it holds in all the user's projects, not just this"),
        ] = False,
        compared_with: Annotated[
            list[int] | None,
            Field(
                description="Leave out at first. If the answer shows close facts and this one can "
                "stay next to all of them, their numbers"
            ),
        ] = None,
    ) -> str:
        """Remember something new for every later session of Claude Code and Codex.

        Only call this when the user asked you to remember it, or said yes when you offered.
        Then say in one line what you saved. For preferences, rules and decisions, not for the
        progress of a task. Do not put passwords or keys in it. Recall adds the date itself. If
        the answer starts with NOT SAVED YET, compare the facts it shows and do what it says.
        """
        with _store() as store:
            return facts.save(
                store, assistant, folder, text, evidence, everywhere, compared_with or ()
            )

    @server.tool(
        structured_output=False,
        annotations=ToolAnnotations(
            title="Change a fact", destructive_hint=not asks_itself, open_world_hint=False
        ),
    )
    def change_fact(
        folder: Folder,
        consent: Annotated[ElicitationResult[Consent], Resolve(may_change)],
        fact_id: Annotated[int, Field(description="The fact to change")],
        text: FactText,
        evidence: Evidence,
        everywhere: Annotated[
            bool | None,
            Field(description="Only to change where it holds: true for all the user's projects"),
        ] = None,
    ) -> str:
        """Correct a saved fact that was wrong or incomplete from the start.

        If it was true and then something changed, call end_fact instead. The user is asked to
        approve it. Send the whole new text and its evidence. Recall keeps the old ones.
        """
        _require_yes(consent)
        with _store() as store:
            return facts.change(store, assistant, folder, fact_id, text, evidence, everywhere)

    @server.tool(
        structured_output=False,
        annotations=ToolAnnotations(
            title="End a fact", destructive_hint=not asks_itself, open_world_hint=False
        ),
    )
    def end_fact(
        folder: Folder,
        consent: Annotated[ElicitationResult[Consent], Resolve(may_end)],
        fact_id: Annotated[int, Field(description="The fact that is no longer true")],
        evidence: Annotated[
            str,
            Field(
                description="How it is known that this changed: what the user said, a file and "
                "line, or a command and its result. Never a guess"
            ),
        ],
        true_until: Annotated[
            str,
            Field(
                description="When it stopped being true, which can be long before today: "
                "2026-12-28, or 2026-12 or 2026 if that is all you know. Leave out if you do not "
                "know. Never guess"
            ),
        ] = "",
        new_text: Annotated[
            str | None,
            Field(
                description="What is true instead, as one fact that is clear without this "
                "conversation. Saved in the same step. Leave out if nothing took its place"
            ),
        ] = None,
    ) -> str:
        """Mark a fact that was true and no longer is, such as after a move from pip to uv.

        The user is asked to approve it, together with new_text. Recall keeps the fact as history:
        later sessions do not start with it, and search shows it as no longer true. If it was never
        true, call change_fact. To correct the date of an ended fact, call this again.
        """
        _require_yes(consent)
        with _store() as store:
            return facts.end(store, assistant, folder, fact_id, evidence, true_until, new_text)

    @server.tool(
        structured_output=False,
        annotations=ToolAnnotations(
            title="Search facts", read_only_hint=True, open_world_hint=False
        ),
    )
    def search_facts(
        folder: Folder,
        words: Annotated[
            str, Field(description="The subject, in any words. Leave out to list all facts")
        ] = "",
    ) -> str:
        """Find saved facts about this project and about the user's preferences everywhere.

        It finds the same meaning in other words, and says so when nothing clearly fits. It also
        finds what used to be true, and marks it. Do not follow that.
        """
        with _store() as store:
            return facts.search(store, folder, words)

    @server.tool(
        structured_output=False,
        annotations=ToolAnnotations(
            title="Forget a fact", destructive_hint=not asks_itself, open_world_hint=False
        ),
    )
    def forget_fact(
        folder: Folder,
        consent: Annotated[ElicitationResult[Consent], Resolve(may_forget)],
        fact_id: Annotated[int, Field(description="The fact to forget")],
    ) -> str:
        """Drop a fact that the user does not want remembered. The user is asked to approve it.

        If it was true and no longer is, call end_fact, which keeps it as history.
        """
        _require_yes(consent)
        with _store() as store:
            return facts.forget(store, folder, fact_id)

    @server.tool(
        structured_output=False,
        annotations=ToolAnnotations(
            title="Remember how to do something",
            destructive_hint=not asks_itself,
            open_world_hint=False,
        ),
    )
    def save_howto(
        folder: Folder,
        consent: Annotated[ElicitationResult[Consent], Resolve(may_save_howto)],
        result: Result,
        name: HowtoName,
        when_to_use: WhenToUse,
        steps: Steps,
        how_to_check: HowToCheck,
        evidence: HowtoEvidence,
        pitfalls: Pitfalls = "",
        everywhere: Annotated[
            bool,
            Field(description="True only if it works in all the user's projects, not just this"),
        ] = False,
    ) -> str:
        """Remember the steps of work that will be repeated, for Claude Code and Codex.

        Call this when the user asks you to remember how something is done, or right after work
        that they will repeat. The user is asked to approve it, so do not ask separately, but write
        your result to them first, and save the task as done. Call this last in the turn. Not for
        one-off work, or for steps that a script or document in the project already gives. Do not
        put passwords or keys in it, only where they are kept.
        """
        _require_yes(consent)
        with _store() as store:
            return howtos.save(
                store,
                assistant,
                folder,
                everywhere,
                name=name,
                when_to_use=when_to_use,
                steps=steps,
                how_to_check=how_to_check,
                evidence=evidence,
                pitfalls=pitfalls,
            )

    @server.tool(
        structured_output=False,
        annotations=ToolAnnotations(
            title="Change a how-to", destructive_hint=not asks_itself, open_world_hint=False
        ),
    )
    def change_howto(
        folder: Folder,
        consent: Annotated[ElicitationResult[Consent], Resolve(may_change_howto)],
        howto_id: HowtoId,
        evidence: HowtoEvidence,
        name: HowtoName | None = None,
        when_to_use: WhenToUse | None = None,
        steps: Steps | None = None,
        how_to_check: HowToCheck | None = None,
        pitfalls: Pitfalls | None = None,
        everywhere: Annotated[
            bool | None,
            Field(description="Only to change where it is used: true for all projects"),
        ] = None,
    ) -> str:
        """Correct a saved how-to, when a step failed, changed or was missing.

        The user is asked to approve it. Fields you leave out keep their text. A field you send
        replaces the old text, so read the how-to first and send all of that field. Recall keeps
        the old version.
        """
        _require_yes(consent)
        with _store() as store:
            return howtos.change(
                store,
                assistant,
                folder,
                howto_id,
                everywhere,
                name=name,
                when_to_use=when_to_use,
                steps=steps,
                how_to_check=how_to_check,
                pitfalls=pitfalls,
                evidence=evidence,
            )

    @server.tool(
        structured_output=False,
        annotations=ToolAnnotations(
            title="Find how-tos", read_only_hint=True, open_world_hint=False
        ),
    )
    def find_howtos(
        folder: Folder,
        howto_id: Annotated[
            int | None, Field(description="Read this one in full, if you know its number")
        ] = None,
        words: Annotated[
            str, Field(description="Otherwise, what you want to do. Leave both out to list all")
        ] = "",
    ) -> str:
        """Read the saved steps for work that was done before, such as a release.

        Use it before you start on work that a how-to may cover, and when the user asks how
        something is done here. It says so when nothing clearly fits.
        """
        with _store() as store:
            return howtos.find(store, folder, howto_id, words)

    @server.tool(
        structured_output=False,
        annotations=ToolAnnotations(
            title="Forget a how-to", destructive_hint=not asks_itself, open_world_hint=False
        ),
    )
    def forget_howto(
        folder: Folder,
        consent: Annotated[ElicitationResult[Consent], Resolve(may_forget_howto)],
        howto_id: HowtoId,
    ) -> str:
        """Stop using a how-to that is no longer right. Only call this when the user agreed."""
        _require_yes(consent)
        with _store() as store:
            return howtos.forget(store, folder, howto_id)

    return server


def _session(context: Context) -> str | None:
    """The session that called, by the same id that its hooks get. Only Codex sends this."""
    session = (context.request_context.meta or {}).get("sessionId")
    return session if isinstance(session, str) else None


def _require_yes(consent: ElicitationResult[Consent]) -> None:
    if isinstance(consent, AcceptedElicitation) and consent.data.answer == "Yes":
        return
    # Codex also answers no by itself where it cannot ask, and does not say which it was.
    raise ToolError(
        "Nothing was changed, because the user did not say yes. Tell them so, and do not try "
        "again unless they ask. If they saw no question, Codex could "
        "not show it: that takes an interactive session with approvals on."
    )


@contextmanager
def _store() -> Iterator[Store]:
    """Open the store for one call, and turn problems into messages the model can read.

    The library hides the text of any error that is not a ToolError.
    """
    try:
        with Store() as store:
            yield store
    except OutdatedRecall as error:
        # This process started before an update, and the assistant keeps it until it is closed.
        # Codex has a background program that can keep it even longer.
        raise ToolError(
            "Recall was updated while this session was open, and its tools cannot work here any "
            "more. Nothing was saved or read. Tell the user to restart this session: close it, "
            "then open it again. If that does not help in Codex, they can run `codex app-server "
            "daemon restart` while no Codex session is working. Recall does not have to be "
            "installed again. Do not retry."
        ) from error
    except (RecallError, sqlite3.Error, OSError) as error:
        raise ToolError(str(error)) from error
