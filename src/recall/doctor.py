"""`recall doctor`: checks that every part of Recall still works.

Recall fails quietly by design, so that it never disturbs your work. This is where the
failures show up.
"""

import os
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime

from recall import embedding, handoff, hook, install
from recall.store import LOG_DAYS, RecallError, Store, now

TOOLS = {
    "save_task",
    "resume_task",
    "task_versions",
    "undo_task",
    "search_history",
    "save_fact",
    "change_fact",
    "end_fact",
    "search_facts",
    "forget_fact",
    "save_howto",
    "change_howto",
    "find_howtos",
    "forget_howto",
}
START_SECONDS = 20


@dataclass
class Results:
    lines: list[str] = field(default_factory=list)
    broken: bool = False

    def good(self, text: str) -> None:
        self.lines.append(f"  ok       {text}")

    def bad(self, text: str) -> None:
        self.lines.append(f"  PROBLEM  {text}")
        self.broken = True

    def note(self, text: str) -> None:
        """Something that may be fine, such as an assistant that was not used yet."""
        self.lines.append(f"  check    {text}")


def examine() -> Results:
    results = Results()
    results.lines.append("Recall:")
    last_logged: dict[str, str | None] = {}
    facts_loaded: dict[str, str | None] = {}
    try:
        with Store() as store:
            count = len(store.list_tasks(include_done=True))
            facts_loaded = {each.id: store.facts_loaded(each.id) for each in install.assistants()}
            last_logged = {each.id: store.last_logged(each.id) for each in install.assistants()}
    except (RecallError, sqlite3.Error, OSError) as error:
        results.bad(f"the database could not be opened: {error}")
    else:
        results.good(f"the database works, tasks saved: {count}")
        _check_search(results)
    _check_hook_errors(results)

    found = 0
    for assistant in install.assistants():
        results.lines.append(f"{assistant.name}:")
        if install.find_command(assistant.command) is None:
            results.lines.append("  not installed")
            continue
        found += 1
        _check_server(assistant, results)
        _check_skills(assistant, results)
        if _check_hooks(assistant, results):
            _check_log(assistant, last_logged.get(assistant.id), results)
            _check_facts(assistant, facts_loaded.get(assistant.id), results)
    if not found:
        results.bad("neither the claude nor the codex command was found")
    return results


def _check_search(results: Results) -> None:
    """Search quietly falls back to words, so this is where the reason shows up."""
    try:
        with Store() as store:
            store.load_vector_functions()
            embedding.load().embed("hello")
    except Exception as error:
        results.bad(f"search only compares words, not meaning: {_reason(error)}")
    else:
        results.good("search finds words and meaning")


def _check_server(assistant: install.Assistant, results: Results) -> None:
    try:
        command = install.server_command(assistant)
    except RecallError as error:
        results.bad(str(error))
        return
    if command is None:
        results.bad("the tools are not connected")
        return
    try:
        tools = _start_and_list_tools(command)
    except Exception as error:
        results.bad(f"the tools did not start: {_reason(error)}")
        return
    if TOOLS <= tools:
        results.good("the tools start and answer")
    else:
        results.bad("another tool server is using the name recall")


def _start_and_list_tools(command: list[str]) -> set[str]:
    """Start the server exactly as the assistant would, and ask what it offers."""
    import anyio
    from mcp import Client, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def ask() -> set[str]:
        server = StdioServerParameters(command=command[0], args=command[1:])
        # The server writes its own messages to stderr, which would clutter this report.
        with open(os.devnull, "w") as nowhere, anyio.fail_after(START_SECONDS):
            async with Client(stdio_client(server, errlog=nowhere)) as client:
                return {tool.name for tool in (await client.list_tools()).tools}

    return anyio.run(ask)


def _reason(error: BaseException) -> str:
    # Errors from background work arrive wrapped in groups. The first real one is enough.
    while isinstance(error, BaseExceptionGroup):
        error = error.exceptions[0]
    return str(error) or type(error).__name__


def _check_skills(assistant: install.Assistant, results: Results) -> None:
    missing = [
        name
        for name in install.SKILLS
        if not (assistant.skills_folder / name / "SKILL.md").is_file()
    ]
    if missing:
        results.bad(f"missing skills: {', '.join(missing)}")
    else:
        results.good("the skills are in place")


def _check_hooks(assistant: install.Assistant, results: Results) -> bool:
    try:
        programs = install.hook_programs(assistant)
    except RecallError as error:
        results.bad(str(error))
        return False
    missing = [event for event in assistant.events if event not in programs]
    gone = sorted({program for program in programs.values() if not os.access(program, os.X_OK)})
    if missing:
        results.bad(f"missing hooks: {', '.join(missing)}")
    elif gone:
        results.bad(f"the hooks start a command that does not exist: {', '.join(gone)}")
    else:
        results.good("the hooks are in place")
        return True
    return False


def _check_log(assistant: install.Assistant, last: str | None, results: Results) -> None:
    """Whether hooks really run can only be seen from what they logged."""
    if last:
        results.good(f"last logged {handoff.age(last)}")
        return
    results.note(
        f"nothing was logged in the last {LOG_DAYS} days. If you used {assistant.name}, "
        + _hook_advice(assistant)
    )


def _check_facts(assistant: install.Assistant, last: str | None, results: Results) -> None:
    """Codex trusts each hook separately, so the log can work while this one does not."""
    if last:
        results.good(f"facts last loaded {handoff.age(last)}")
        return
    results.note(
        f"facts were never loaded. If you started {assistant.name} since the install, "
        + _hook_advice(assistant)
    )


def _hook_advice(assistant: install.Assistant) -> str:
    if assistant.id == "codex":
        return "type /hooks in Codex and trust Recall's hooks"
    return "restart it"


def _check_hook_errors(results: Results) -> None:
    log = hook.error_log()
    if not log.exists():
        return
    when = datetime.fromtimestamp(log.stat().st_mtime).astimezone()
    if when > datetime.fromisoformat(now(days_ago=LOG_DAYS)):
        results.note(f"a hook failed on {when:%d %B at %H:%M}. Details: {log}")
