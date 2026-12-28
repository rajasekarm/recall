"""The `recall` terminal command."""

import argparse
import shutil
import sqlite3
import sys
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

from recall import (
    __version__,
    doctor,
    facts,
    git,
    handoff,
    history,
    hook,
    howtos,
    install,
    versions,
)
from recall.handoff import ASSISTANTS
from recall.store import RecallError, Store, default_path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="recall",
        description="Memory shared by Claude Code and Codex: tasks, lasting facts and how-tos.",
    )
    parser.add_argument("--version", action="version", version=f"recall {__version__}")
    commands = parser.add_subparsers(title="commands", metavar="<command>")

    tasks = commands.add_parser("tasks", help="list the tasks of this project")
    tasks.add_argument("--all", action="store_true", help="include every project")
    tasks.add_argument("--done", action="store_true", help="include finished tasks")
    tasks.set_defaults(run=run_tasks)

    search = commands.add_parser("search", help="find earlier tasks by words or by meaning")
    search.add_argument("words", nargs="+", metavar="word")
    search.add_argument("--all", action="store_true", help="search every project")
    search.set_defaults(run=run_search)

    show = commands.add_parser("show", help="show everything saved about one task")
    show.add_argument("task_id", type=int)
    show.add_argument("--version", type=int, metavar="N", help="what it said in version N")
    show.set_defaults(run=run_show)

    earlier = commands.add_parser("versions", help="show what each save changed in one task")
    earlier.add_argument("task_id", type=int)
    earlier.set_defaults(run=run_versions)

    undo = commands.add_parser("undo", help="undo the last change to the record of one task")
    undo.add_argument("task_id", type=int)
    undo.add_argument("--to", type=int, metavar="N", help="go back to version N instead")
    undo.set_defaults(run=run_undo)

    delete = commands.add_parser("delete", help="delete one task for good")
    delete.add_argument("task_id", type=int)
    delete.add_argument("--yes", action="store_true", help="do not ask first")
    delete.set_defaults(run=run_delete)

    known = commands.add_parser("facts", help="list what both assistants know in this project")
    known.add_argument(
        "--all", action="store_true", help="every project, with ended and forgotten facts"
    )
    known.set_defaults(run=run_facts)

    fact = commands.add_parser("fact", help="show one fact and what it said before")
    fact.add_argument("fact_id", type=int)
    fact.add_argument("--delete", action="store_true", help="delete it for good instead")
    fact.set_defaults(run=run_fact)

    steps = commands.add_parser("howtos", help="list the steps saved for repeated work")
    steps.add_argument("--all", action="store_true", help="every project, with forgotten ones")
    steps.set_defaults(run=run_howtos)

    howto = commands.add_parser("howto", help="show one how-to and what it said before")
    howto.add_argument("howto_id", type=int)
    howto.add_argument("--delete", action="store_true", help="delete it for good instead")
    howto.set_defaults(run=run_howto)

    checks = commands.add_parser("checks", help="show how often resumed records were right")
    checks.set_defaults(run=run_checks)

    log = commands.add_parser("log", help="show the work log of this project")
    log.add_argument("--delete", action="store_true", help="delete this project's log instead")
    log.set_defaults(run=run_log)

    pause = commands.add_parser("pause", help="stop logging this project")
    pause.set_defaults(run=run_pause, paused=True)
    unpause = commands.add_parser("unpause", help="log this project again")
    unpause.set_defaults(run=run_pause, paused=False)

    connect = commands.add_parser("install", help="connect Recall to Claude Code and Codex")
    connect.set_defaults(run=run_install)

    check = commands.add_parser("doctor", help="check that every part still works")
    check.set_defaults(run=run_doctor)

    remove = commands.add_parser("uninstall", help="undo the install, but keep your data")
    remove.add_argument(
        "--delete-data", action="store_true", help="delete all tasks, facts, how-tos and logs too"
    )
    remove.add_argument("--yes", action="store_true", help="do not ask first")
    remove.set_defaults(run=run_uninstall)

    event = commands.add_parser("hook", help="handle one event (run by the assistant, not by you)")
    event.add_argument("--assistant", required=True, choices=ASSISTANTS)
    event.set_defaults(run=run_hook)

    mcp = commands.add_parser("mcp", help="run the tools (started by the assistant, not by you)")
    mcp.add_argument("--assistant", required=True, choices=ASSISTANTS)
    mcp.set_defaults(run=run_mcp)
    return parser


def run_tasks(options: argparse.Namespace) -> int:
    with Store() as store:
        project = None if options.all else git.locate(Path.cwd()).project
        tasks = store.list_tasks(project=project, include_done=options.done)
    if not tasks:
        print("No tasks." if options.all else "No tasks in this project. Try: recall tasks --all")
    folder = None
    for task in sorted(tasks, key=lambda task: task.project) if options.all else tasks:
        if options.all and task.project != folder:
            folder = task.project
            print(folder)
        print(handoff.summary(task))
    return 0


def run_search(options: argparse.Namespace) -> int:
    with Store() as store:
        project = None if options.all else git.locate(Path.cwd()).project
        matches, others = history.find(store, project, " ".join(options.words))
    if not matches:
        print("No earlier task clearly fits." + ("" if options.all else " Try: --all"))
    for heading, found in ((None, matches), ("Probably about something else:", others)):
        if found and heading:
            print(f"\n{heading}")
        for task in found:
            print(handoff.summary(task) + (f" in {task.project}" if options.all else ""))
    return 0


def run_show(options: argparse.Namespace) -> int:
    with Store() as store:
        print(handoff.record(versions.get(store, options.task_id, options.version)))
    return 0


def run_versions(options: argparse.Namespace) -> int:
    with Store() as store:
        print(versions.overview(store, options.task_id))
    print(f"\nTo read one in full: recall show {options.task_id} --version N")
    print(f"To go back to one: recall undo {options.task_id} --to N")
    return 0


def run_undo(options: argparse.Namespace) -> int:
    with Store() as store:
        old = store.get_task(options.task_id)
        # Undoing twice in a row brings the change back, because an undo is a change as well.
        back_to = old.version - 1 if options.to is None else options.to
        if back_to < 1:
            raise RecallError(f"Task {old.id} has no earlier version to go back to.")
        new = store.undo_task(old.id, old.version, back_to)
    print(versions.what_changed(old, new, back_to))
    print(f"\nTo undo this: recall undo {new.id} --to {old.version}")
    return 0


def run_delete(options: argparse.Namespace) -> int:
    with Store() as store:
        task = store.get_task(options.task_id)
        if not options.yes:
            print(handoff.summary(task))
            if input("Delete it for good? [y/N] ").strip().lower() not in ("y", "yes"):
                print("Kept.")
                return 1
        store.delete_task(task.id)
    print(f"Deleted task {task.id}.")
    return 0


def run_facts(options: argparse.Namespace) -> int:
    with Store() as store:
        if options.all:
            found = store.all_facts()
        else:
            found = store.list_facts(git.locate(Path.cwd()).project)
    if not found:
        print('No facts yet. Tell Claude Code or Codex to "remember" something.')
    heading = None
    for fact in found:
        place = fact.project or "Every project"
        if place != heading:
            heading = place
            print(heading)
        forgotten = fact.forgotten_at and not fact.ended_at
        notes = [f"forgotten {facts.day(fact.forgotten_at)}"] if forgotten else []
        print(facts.line(fact, *notes))
    return 0


def run_fact(options: argparse.Namespace) -> int:
    with Store() as store:
        fact = store.get_fact(options.fact_id)
        old = store.old_facts(fact.id)
        if options.delete:
            store.delete_fact(fact.id)
            print(f"Deleted fact {fact.id} and everything it said before.")
            return 0
    print(facts.line(fact))
    print(f"  For: {fact.project or 'every project'}")
    print(f"  Saved by {handoff.assistant_name(fact.assistant)} {handoff.age(fact.updated_at)}")
    if old:
        print(f"  First saved {facts.day(fact.created_at)}")
    if fact.ended_at:
        print(f"  Recall was told that it ended {facts.day(fact.ended_at)}")
    elif fact.forgotten_at:
        print(f"  Forgotten {facts.day(fact.forgotten_at)}")
    until = fact.updated_at
    for each in old:
        who = handoff.assistant_name(each.assistant)
        print(f"  {facts.day(each.saved_at)} to {facts.day(until)}, by {who}: {each.text}")
        print(f"    Evidence: {each.evidence or 'none recorded'}")
        until = each.saved_at
    return 0


def run_howtos(options: argparse.Namespace) -> int:
    with Store() as store:
        if options.all:
            found = store.all_howtos()
        else:
            found = store.list_howtos(git.locate(Path.cwd()).project)
    if not found:
        print('No how-tos yet. After some work, say "remember how we did this".')
    heading = None
    for howto in found:
        place = howto.project or "Every project"
        if place != heading:
            heading = place
            print(heading)
        notes = [f"forgotten {facts.day(howto.forgotten_at)}"] if howto.forgotten_at else []
        print(howtos.line(howto, *notes))
    return 0


def run_howto(options: argparse.Namespace) -> int:
    with Store() as store:
        howto = store.get_howto(options.howto_id)
        old = store.old_howtos(howto.id)
        if options.delete:
            store.delete_howto(howto.id)
            print(f"Deleted how-to {howto.id} and everything it said before.")
            return 0
    print(howtos.record(howto))
    print(f"For: {howto.project or 'every project'}")
    print(f"Saved by {handoff.assistant_name(howto.assistant)} {handoff.age(howto.updated_at)}")
    if howto.forgotten_at:
        print(f"Forgotten {facts.day(howto.forgotten_at)}")
    until = howto.updated_at
    for each in old:
        who = handoff.assistant_name(each.assistant)
        dates = f"{facts.day(each.saved_at)} to {facts.day(until)}"
        print(f"\n--- Version {each.version}, {dates}, by {who}\n{howtos.record(each)}")
        until = each.saved_at
    return 0


def run_checks(options: argparse.Namespace) -> int:
    with Store() as store:
        checks = store.list_checks()
    if not checks:
        print("No records have been checked yet. This fills up as tasks are resumed.")
        return 0
    counts = Counter(check.verdict for check in checks)
    print(
        f"{len(checks)} checked: {counts['correct']} correct, "
        f"{counts['incomplete']} incomplete, {counts['wrong']} wrong"
    )
    for check in checks:
        if check.verdict != "correct":
            print(
                f"- {check.created_at[:10]}, task {check.task_id}, {check.verdict} "
                f"(written by {handoff.assistant_name(check.author)}, "
                f"checked by {handoff.assistant_name(check.checker)}): "
                f"{check.note or 'no note'}"
            )
    return 0


def run_log(options: argparse.Namespace) -> int:
    project = git.locate(Path.cwd()).project
    with Store() as store:
        if options.delete:
            print(f"Deleted {store.delete_log(project)} entries.")
            return 0
        entries = store.list_log(project, limit=50)
        paused = store.is_paused(project)
    for entry in entries:
        print(handoff.log_entry(entry), end="\n\n")
    if not entries:
        print("Nothing is logged for this project.")
    if paused:
        print("The log is paused for this project. To start it again: recall unpause")
    return 0


def run_pause(options: argparse.Namespace) -> int:
    project = git.locate(Path.cwd()).project
    with Store() as store:
        store.set_paused(project, options.paused)
    if options.paused:
        print(f"Paused the work log for {project}. Task records and facts are still saved.")
        print("To delete what is already logged: recall log --delete")
    else:
        print(f"The work log is on for {project}.")
    return 0


def run_install(options: argparse.Namespace) -> int:
    report = install.install()
    print("\n".join(report.lines))
    if report.problems:
        print("\nSome steps were not done. See the lines above.")
    print("\nRestart any open Claude Code or Codex session, so that it uses this version.")
    if install.find_command("codex"):
        # Codex 0.180.0 does. Restarting it here could interrupt work that is still running.
        print(
            "Codex can keep the older version running after you close it. When no Codex session is"
        )
        print("working, run: codex app-server daemon restart")
        print("In Codex, type /hooks and trust Recall's hooks. Until then, Codex")
        print(
            "logs nothing and does not start with your facts. After an update, it asks again only"
        )
        print("about new hooks.")
    if shutil.which("recall") is None:
        print("To use recall in the terminal, run `uv tool update-shell` and open a new one.")
    print("Claude Code now saves tasks and facts without asking. It asks before it changes a fact,")
    print("and before it saves or changes a how-to.")
    print("To undo all of this: recall uninstall")
    return 1 if report.problems else 0


def run_doctor(options: argparse.Namespace) -> int:
    results = doctor.examine()
    print("\n".join(results.lines))
    if results.broken:
        print("\nTo repair the connections, run: recall install")
    return 1 if results.broken else 0


def run_uninstall(options: argparse.Namespace) -> int:
    if options.delete_data and not options.yes:
        with Store() as store:
            tasks, known = len(store.list_tasks(include_done=True)), len(store.all_facts())
            steps = len(store.all_howtos())
        question = (
            f"Delete {tasks} tasks, {known} facts, {steps} how-tos and the whole log for good? "
            "[y/N] "
        )
        if input(question).strip().lower() not in ("y", "yes"):
            print("Nothing was changed.")
            return 1
    report = install.uninstall()
    print("\n".join(report.lines))
    if options.delete_data:
        install.delete_data()
        print("Deleted all tasks, facts, how-tos and logs.")
    else:
        print(f"Your tasks, facts and how-tos are still in {default_path().parent}.")
    if report.problems:
        print("Some steps were not done, so the recall command was kept.")
        return 1
    if not install.remove_program():
        print("The recall command itself was not installed by uv, so it was left in place.")
    return 0


def run_hook(options: argparse.Namespace) -> int:
    if answer := hook.handle(options.assistant, sys.stdin.read()):
        print(answer)
    return 0


def run_mcp(options: argparse.Namespace) -> int:
    # Loading the MCP library takes about half a second, so only this command does it.
    from recall.server import build_server

    build_server(options.assistant).run()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command and return its exit code. `argv` is None outside tests."""
    parser = build_parser()
    options = parser.parse_args(argv)
    if "run" not in options:
        parser.print_help()
        return 0
    try:
        return options.run(options)
    except (RecallError, sqlite3.Error) as error:
        print(f"recall: {error}", file=sys.stderr)
        return 1
