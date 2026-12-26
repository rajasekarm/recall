"""The `recall` terminal command."""

import argparse
import shutil
import sqlite3
import sys
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

from recall import __version__, doctor, git, handoff, hook, install
from recall.handoff import ASSISTANTS
from recall.store import RecallError, Store, default_path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="recall",
        description="Hand a coding task over between Claude Code and Codex.",
    )
    parser.add_argument("--version", action="version", version=f"recall {__version__}")
    commands = parser.add_subparsers(title="commands", metavar="<command>")

    tasks = commands.add_parser("tasks", help="list the tasks of this project")
    tasks.add_argument("--all", action="store_true", help="include every project")
    tasks.add_argument("--done", action="store_true", help="include finished tasks")
    tasks.set_defaults(run=run_tasks)

    show = commands.add_parser("show", help="show everything saved about one task")
    show.add_argument("task_id", type=int)
    show.set_defaults(run=run_show)

    delete = commands.add_parser("delete", help="delete one task for good")
    delete.add_argument("task_id", type=int)
    delete.add_argument("--yes", action="store_true", help="do not ask first")
    delete.set_defaults(run=run_delete)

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

    remove = commands.add_parser("uninstall", help="undo the install, but keep your tasks")
    remove.add_argument("--delete-data", action="store_true", help="delete all tasks and logs too")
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


def run_show(options: argparse.Namespace) -> int:
    with Store() as store:
        print(handoff.record(store.get_task(options.task_id)))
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
        print(f"Paused the work log for {project}. Task records are still saved.")
        print("To delete what is already logged: recall log --delete")
    else:
        print(f"The work log is on for {project}.")
    return 0


def run_install(options: argparse.Namespace) -> int:
    report = install.install()
    print("\n".join(report.lines))
    if report.problems:
        print("\nSome steps were not done. See the lines above.")
    print("\nRestart any open Claude Code or Codex session.")
    if install.find_command("codex"):
        print("In Codex, type /hooks and trust Recall's hooks. Until then, Codex logs nothing.")
    if shutil.which("recall") is None:
        print("To use recall in the terminal, run `uv tool update-shell` and open a new one.")
    print("Claude Code may now use Recall's two tools without asking you each time.")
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
            count = len(store.list_tasks(include_done=True))
        question = f"Delete {count} tasks and the whole log for good? [y/N] "
        if input(question).strip().lower() not in ("y", "yes"):
            print("Nothing was changed.")
            return 1
    report = install.uninstall()
    print("\n".join(report.lines))
    if options.delete_data:
        install.delete_data()
        print("Deleted all tasks and logs.")
    else:
        print(f"Your tasks are still in {default_path().parent}.")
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
