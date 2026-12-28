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

from recall import __version__, facts, handoff, history
from recall.store import OutdatedRecall, RecallError, StaleTask, Store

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
- To correct a fact, call change_fact. Do not save a second one that disagrees.
- If you were not shown any facts from Recall in this session, call search_facts before you \
start on a task.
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


class Consent(BaseModel):
    """The form that Codex shows. It has to have a field, because Codex can answer an empty
    form by itself."""

    answer: Literal["Yes", "No"] = Field(title="Your answer")


def build_server(assistant: str) -> MCPServer:
    # A new fact is saved without a prompt, but one that is there already is only changed or
    # forgotten with the user's yes. Claude Code asks because of a rule that the installer adds.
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
        return Elicit(question, Consent)

    def may_forget(folder: str, fact_id: int) -> Consent | Elicit[Consent]:
        if not asks_itself:
            return Consent(answer="Yes")
        with _store() as store:
            return Elicit(facts.forget_question(store, folder, fact_id), Consent)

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
    ) -> str:
        """Remember something new for every later session of Claude Code and Codex.

        Only call this when the user asked you to remember it, or said yes when you offered.
        Then say in one line what you saved. For preferences, rules and decisions, not for the
        progress of a task. Do not put passwords or keys in it. Recall adds the date itself.
        """
        with _store() as store:
            return facts.save(store, assistant, folder, text, evidence, everywhere)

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
        """Replace what a saved fact says, when it is no longer right or complete.

        The user is asked to approve it. Send the whole new text and its evidence. Recall keeps
        the old ones.
        """
        _require_yes(consent)
        with _store() as store:
            return facts.change(store, assistant, folder, fact_id, text, evidence, everywhere)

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

        It finds the same meaning in other words, and says so when nothing clearly fits.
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
        """Stop using a fact that is no longer true. Only call this when the user agreed."""
        _require_yes(consent)
        with _store() as store:
            return facts.forget(store, folder, fact_id)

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
    except StaleTask as error:
        raise ToolError(handoff.explain_stale(error)) from error
    except OutdatedRecall as error:
        # This process started before an update, and the assistant keeps it until it is closed.
        raise ToolError(
            "Recall was updated while this session was open, and its tools cannot work here any "
            "more. Nothing was saved or read. Tell the user to restart this session: close it, "
            "then open it again. Recall does not have to be installed again. Do not retry."
        ) from error
    except (RecallError, sqlite3.Error, OSError) as error:
        raise ToolError(str(error)) from error
