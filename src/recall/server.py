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
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from recall import __version__, handoff
from recall.store import RecallError, StaleTask, Store

# Codex may only look at the first 512 characters, so the essentials come first.
INSTRUCTIONS = """\
Recall keeps a record of where a coding task stands, so Claude Code and Codex can continue \
each other's work. A session can stop without warning, so save during the work, not at the end.

- To continue earlier work, call resume_task first, then check its notes against the code.
- When you start a task that takes several steps, call save_task with a title and goal.
- Update it after each finished step, when an approach fails, and when the goal changes.
- Set status to done when the user's goal is met.

Each update needs the version from your last save. If an update is refused, someone else saved \
first: merge the newer record it returns, then try again. Keep each field short, and make "next" \
exact enough for someone who has not seen this conversation. Do this without asking the user or \
announcing every save. Do not create records for questions or for changes that take one step.
"""

Folder = Annotated[str, Field(description="Full path of the folder you are working in")]


def build_server(assistant: str) -> MCPServer:
    server = MCPServer("recall", instructions=INSTRUCTIONS, version=__version__)

    @server.tool(
        structured_output=False,
        annotations=ToolAnnotations(
            title="Save task progress", destructive_hint=False, open_world_hint=False
        ),
    )
    def save_task(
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
            str | None, Field(description="Everything finished so far, and where it is")
        ] = None,
        next: Annotated[
            str | None, Field(description="The very next step, exact enough to start on")
        ] = None,
        failed: Annotated[
            str | None, Field(description="What was tried and did not work, and why")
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
        send all of it. Recall adds the branch and the state of the files itself. Do not put
        passwords or keys in any field.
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
        folder: Folder,
        task_id: Annotated[
            int | None, Field(description="Leave out to find the task for the current branch")
        ] = None,
        more_log: Annotated[
            bool, Field(description="Include older prompts and replies, if the notes fall short")
        ] = False,
    ) -> str:
        """Read the record of an earlier task, and what was said and changed since it was saved.

        Returns a list to choose from if it is not clear which task is meant. Check the record
        against the code before you rely on it.
        """
        with _store() as store:
            return handoff.resume(store, assistant, folder, task_id, more_log)

    return server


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
    except (RecallError, sqlite3.Error, OSError) as error:
        raise ToolError(str(error)) from error
