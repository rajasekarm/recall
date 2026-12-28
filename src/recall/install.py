"""Connecting Recall to Claude Code and Codex, and undoing it.

These files belong to you and to other tools, so the rules are: change only Recall's own
entries, keep a copy of a file before changing it, leave a file alone if it cannot be
understood, and report every change. Installing twice changes nothing the second time.
"""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from importlib.resources import as_file, files
from pathlib import Path

from recall import embedding, progress
from recall.store import RecallError, default_path, now

SERVER = "recall"
SKILLS = ("recall-resume", "recall-handoff", "recall-save", "recall-howto")
# In Claude Code, "ask" wins over every "allow", and it also asks in auto mode. Saving a new fact
# runs without asking, but changing, ending or forgetting one always takes your yes. So does a new
# how-to, because a wrong one is carried out. In Codex, server.py asks for the same tools.
TOOL_PERMISSIONS = {
    "allow": (
        "mcp__recall__save_task",
        "mcp__recall__resume_task",
        "mcp__recall__task_versions",
        "mcp__recall__undo_task",
        "mcp__recall__search_history",
        "mcp__recall__search_facts",
        "mcp__recall__save_fact",
        "mcp__recall__find_howtos",
    ),
    "ask": (
        "mcp__recall__change_fact",
        "mcp__recall__end_fact",
        "mcp__recall__forget_fact",
        "mcp__recall__save_howto",
        "mcp__recall__change_howto",
        "mcp__recall__forget_howto",
    ),
}
HOOK_TIMEOUT_SECONDS = 10
# Events that happen for every tool, and the tools that matter to Recall.
MATCHERS = {"PostToolUse": "|".join(progress.WATCHED_TOOLS)}

# Finds Recall's own hooks among yours: ".../recall hook --assistant codex".
_OUR_HOOK = re.compile(r"\brecall['\"]? hook --assistant ")

# Where the commands are often installed, for terminals that have not picked them up yet.
_USUAL_PLACES = ("~/.local/bin", "~/.claude/local", "/opt/homebrew/bin", "/usr/local/bin")


@dataclass
class Report:
    """What was done, and what could not be."""

    lines: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    def did(self, action: str, path: Path) -> None:
        self.lines.append(f"  {action}: {_short(path)}")

    def problem(self, text: str) -> None:
        self.problems.append(text)
        self.lines.append(f"  NOT DONE: {text}")


@dataclass(frozen=True)
class Assistant:
    """Where one assistant keeps its settings."""

    id: str
    name: str
    command: str
    server_file: Path
    hooks_file: Path
    skills_folder: Path
    events: tuple[str, ...]


def assistants() -> list[Assistant]:
    home = Path.home()
    claude = os.environ.get("CLAUDE_CONFIG_DIR")
    claude_folder = Path(claude) if claude else home / ".claude"
    codex_folder = Path(os.environ.get("CODEX_HOME") or home / ".codex")
    return [
        Assistant(
            id="claude-code",
            name="Claude Code",
            command="claude",
            server_file=(claude_folder if claude else home) / ".claude.json",
            hooks_file=claude_folder / "settings.json",
            skills_folder=claude_folder / "skills",
            events=("SessionStart", "UserPromptSubmit", "PostToolUse", "Stop", "StopFailure"),
        ),
        Assistant(
            id="codex",
            name="Codex",
            command="codex",
            server_file=codex_folder / "config.toml",
            hooks_file=codex_folder / "hooks.json",
            skills_folder=home / ".agents" / "skills",
            events=("SessionStart", "UserPromptSubmit", "Stop"),
        ),
    ]


def find_command(name: str) -> str | None:
    places = [str(Path(place).expanduser()) for place in _USUAL_PLACES]
    return shutil.which(name) or shutil.which(name, path=os.pathsep.join(places))


def install() -> Report:
    if os.environ.get("RECALL_HOME"):
        # Codex does not pass this on, so the two assistants would use different files.
        raise RecallError("RECALL_HOME is only for tests. Unset it, then install again.")
    found = [(each, find_command(each.command)) for each in assistants()]
    if not any(command for _, command in found):
        raise RecallError("Neither the claude nor the codex command was found. Install one first.")

    recall = _own_command()
    skills = _copy_skills()
    report = Report()
    for assistant, command in found:
        if command is None:
            report.lines.append(f"{assistant.name}: not found, skipped")
            continue
        report.lines.append(f"{assistant.name}:")
        before = len(report.lines)
        _connect_server(assistant, command, recall, report)
        _edit_json(assistant.hooks_file, report, lambda s, a=assistant: _add_ours(s, a, recall))
        _link_skills(assistant, skills, report)
        if len(report.lines) == before:
            report.lines.append("  already up to date")
    _download_model(report)
    return report


def _download_model(report: Report) -> None:
    """Get the model for searching by meaning. Everything else works without it."""
    report.lines.append("Search:")
    if not embedding.model_folder().is_dir():
        print("Downloading the search model (55 MB)...", file=sys.stderr, flush=True)
    try:
        downloaded = embedding.download()
    except (RecallError, OSError) as error:
        report.problem(f"{error}. Until you install again, search only compares words")
        return
    if downloaded:
        report.did("downloaded the model", embedding.model_folder())
    else:
        report.lines.append("  already up to date")


def uninstall() -> Report:
    """Remove Recall from both assistants. Your tasks and log are kept."""
    report = Report()
    for assistant in assistants():
        report.lines.append(f"{assistant.name}:")
        before = len(report.lines)
        _disconnect_server(assistant, report)
        _edit_json(assistant.hooks_file, report, _remove_ours)
        for name in SKILLS:
            link = assistant.skills_folder / name
            if _is_our_link(link):
                link.unlink()
                report.did("removed the skill", link)
        if len(report.lines) == before:
            report.lines.append("  nothing to remove")
    for name in ("skills", "models"):
        shutil.rmtree(_home() / name, ignore_errors=True)
    return report


def delete_data() -> None:
    """Delete every file Recall made, and its folder if nothing else is in there."""
    home = _home()
    shutil.rmtree(home / "backups", ignore_errors=True)
    for name in ("recall.db", "recall.db-wal", "recall.db-shm", "hook-errors.log"):
        (home / name).unlink(missing_ok=True)
    if home.is_dir() and not any(home.iterdir()):
        home.rmdir()


def remove_program() -> bool:
    """Uninstall the `recall` command itself, if uv installed it."""
    uv = find_command("uv")
    if uv is None or not (Path(sys.prefix) / "uv-receipt.toml").exists():
        return False
    return subprocess.run([uv, "tool", "uninstall", "recall"]).returncode == 0


# The connection to the tools. Each assistant's own command writes it, so that Recall does
# not depend on how those files are laid out.


def server_command(assistant: Assistant) -> list[str] | None:
    """How the assistant starts the server called "recall" now, or None if it has none."""
    try:
        text = assistant.server_file.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    try:
        if assistant.server_file.suffix == ".toml":
            import tomllib

            server = tomllib.loads(text).get("mcp_servers", {}).get(SERVER)
        else:
            server = json.loads(text).get("mcpServers", {}).get(SERVER)
    except ValueError as error:
        raise RecallError(f"{_short(assistant.server_file)} could not be read: {error}") from error
    if server is None:
        return None
    return [server.get("command", ""), *server.get("args", [])]


def _is_our_server(command: list[str]) -> bool:
    return Path(command[0]).name == "recall" and command[1:3] == ["mcp", "--assistant"]


def _connect_server(assistant: Assistant, command: str, recall: Path, report: Report) -> None:
    wanted = [str(recall), "mcp", "--assistant", assistant.id]
    try:
        current = server_command(assistant)
        if current == wanted:
            return
        if current is not None:
            if not _is_our_server(current):
                report.problem(
                    f"{assistant.name} already has another tool server called recall. "
                    "Rename or remove it, then install again."
                )
                return
            _run(command, "mcp", "remove", *_scope(assistant), SERVER)
        _run(command, "mcp", "add", *_scope(assistant), SERVER, "--", *wanted)
    except RecallError as error:
        report.problem(str(error))
    else:
        report.did("connected the tools", assistant.server_file)


def _disconnect_server(assistant: Assistant, report: Report) -> None:
    try:
        current = server_command(assistant)
        if current is None or not _is_our_server(current):
            return
        command = find_command(assistant.command)
        if command is None:
            raise RecallError(
                f"The {assistant.command} command was not found. Remove the recall server from "
                f"{_short(assistant.server_file)} yourself."
            )
        _run(command, "mcp", "remove", *_scope(assistant), SERVER)
    except RecallError as error:
        report.problem(str(error))
    else:
        report.did("disconnected the tools", assistant.server_file)


def _scope(assistant: Assistant) -> list[str]:
    # Without this, Claude Code connects Recall only in the current folder.
    return ["--scope", "user"] if assistant.id == "claude-code" else []


def _run(*command: str) -> None:
    try:
        result = subprocess.run(
            command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RecallError(f"{Path(command[0]).name} could not be run: {error}") from error
    if result.returncode != 0:
        problem = (result.stderr or result.stdout).strip()
        raise RecallError(f"{Path(command[0]).name} mcp {command[2]} failed: {problem}")


# Hooks and permissions. Neither assistant has a command for these, so the files are edited.


def _add_ours(settings: dict, assistant: Assistant, recall: Path) -> None:
    hook = {
        "type": "command",
        "command": f"{shlex.quote(str(recall))} hook --assistant {assistant.id}",
        "timeout": HOOK_TIMEOUT_SECONDS,
    }
    hooks = settings.setdefault("hooks", {})
    for event in assistant.events:
        groups = hooks.setdefault(event, [])
        # If the same hook is there already, leave it, because Codex asks you to trust a
        # changed hook again.
        ours = [(group, each) for group in groups for each in group["hooks"] if _is_our_hook(each)]
        wanted = {"matcher": MATCHERS[event]} if event in MATCHERS else {}
        if [each for _, each in ours] != [hook] or not wanted.items() <= ours[0][0].items():
            _remove_hooks(hooks, event)
            hooks.setdefault(event, []).append({**wanted, "hooks": [hook]})
    if assistant.id == "claude-code":
        permissions = settings.setdefault("permissions", {})
        # A tool that you moved to another list stays where you put it.
        _stop_asking_to_save(permissions)
        placed = [rule for kind in ("allow", "ask", "deny") for rule in permissions.get(kind, [])]
        for kind, tools in TOOL_PERMISSIONS.items():
            if new := [tool for tool in tools if tool not in placed]:
                permissions.setdefault(kind, []).extend(new)


def _stop_asking_to_save(permissions: dict) -> None:
    """Undo a rule of older versions, which asked before every new fact.

    Those versions had no change_fact. Once that has a rule, a save_fact under "ask" is your own
    choice, and stays.
    """
    if any(
        "mcp__recall__change_fact" in permissions.get(kind, []) for kind in ("allow", "ask", "deny")
    ):
        return
    if "mcp__recall__save_fact" in permissions.get("ask", []):
        permissions["ask"].remove("mcp__recall__save_fact")


def _remove_ours(settings: dict) -> None:
    hooks = settings.get("hooks", {})
    for event in list(hooks):
        _remove_hooks(hooks, event)
    if "hooks" in settings and not hooks:
        del settings["hooks"]
    permissions = settings.get("permissions", {})
    ours = {tool for tools in TOOL_PERMISSIONS.values() for tool in tools}
    for kind in ("allow", "ask", "deny"):
        rules = permissions.get(kind, [])
        kept = [tool for tool in rules if tool not in ours]
        if kept != rules:
            permissions[kind] = kept
            if not kept:
                del permissions[kind]
            if not permissions:
                del settings["permissions"]


def _remove_hooks(hooks: dict, event: str) -> None:
    """Take Recall's hooks out of one event, and drop whatever that leaves empty."""
    groups = hooks[event]
    if not any(_is_our_hook(each) for group in groups for each in group["hooks"]):
        return
    for group in groups:
        group["hooks"] = [each for each in group["hooks"] if not _is_our_hook(each)]
    hooks[event] = [group for group in groups if group["hooks"]]
    if not hooks[event]:
        del hooks[event]


def hook_programs(assistant: Assistant) -> dict[str, str]:
    """For each event with a Recall hook, the program that hook starts."""
    try:
        settings = json.loads(assistant.hooks_file.read_text(encoding="utf-8"))
        return {
            event: shlex.split(each["command"])[0]
            for event, groups in settings.get("hooks", {}).items()
            for group in groups
            for each in group["hooks"]
            if _is_our_hook(each)
        }
    except FileNotFoundError:
        return {}
    except (ValueError, TypeError, AttributeError, KeyError) as error:
        path = _short(assistant.hooks_file)
        raise RecallError(f"{path} could not be read: {error!r}") from error


def _is_our_hook(hook: dict) -> bool:
    return bool(_OUR_HOOK.search(hook.get("command", "")))


def _edit_json(path: Path, report: Report, change) -> None:
    """Apply `change` to a settings file, and write it only if something is different."""
    # Settings are often a link into a folder of dotfiles. Write to the real file.
    path = path.resolve()
    try:
        old = path.read_text(encoding="utf-8") if path.exists() else ""
        settings = json.loads(old) if old.strip() else {}
        before = json.dumps(settings)
        change(settings)
    except (ValueError, TypeError, AttributeError, KeyError, OSError) as error:
        report.problem(f"{_short(path)} was left alone, because it could not be read: {error!r}")
        return
    if json.dumps(settings) == before:
        return
    try:
        if old:
            _back_up(path)
        if settings:
            _replace(path, json.dumps(settings, indent=2, ensure_ascii=False) + "\n")
        else:
            path.unlink()
    except OSError as error:
        report.problem(f"{_short(path)} could not be changed: {error}")
        return
    report.did("updated the hooks", path)


def _back_up(path: Path) -> None:
    folder = _home() / "backups"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    stamp = re.sub(r"\D", "", now())[:20]
    shutil.copy2(path, folder / f"{stamp}-{path.parent.name.lstrip('.')}-{path.name}")


def _replace(path: Path, text: str) -> None:
    """Write a new file and swap it in, so a crash cannot leave half a settings file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    new = path.with_name(f"{path.name}.recall-new")
    new.write_text(text, encoding="utf-8")
    if path.exists():
        shutil.copymode(path, new)
    new.replace(path)


# Skills. Recall keeps one copy, and both assistants get links to it.


def _copy_skills() -> Path:
    target = _home() / "skills"
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with as_file(files("recall") / "skills") as source:
        shutil.copytree(source, target, dirs_exist_ok=True)
    return target


def _link_skills(assistant: Assistant, skills: Path, report: Report) -> None:
    for name in SKILLS:
        link, target = assistant.skills_folder / name, skills / name
        if link.is_symlink() and Path(os.readlink(link)) == target:
            continue
        if _is_our_link(link):
            link.unlink()
        elif link.is_symlink() or link.exists():
            report.problem(f"{_short(link)} already exists and is not Recall's, so it was kept")
            continue
        try:
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(target)
        except OSError as error:
            report.problem(f"{_short(link)} could not be made: {error}")
        else:
            report.did("added the skill", link)


def _is_our_link(link: Path) -> bool:
    """True for links made here, and for those made by hand from a copy of the repository."""
    if not link.is_symlink():
        return False
    target = Path(os.readlink(link))
    return target.parent in (_home() / "skills",) or target.parts[-3:-1] == ("recall", "skills")


def _home() -> Path:
    return default_path().parent


def _own_command() -> Path:
    """The full path of the running `recall` command, which both assistants will start."""
    command = Path(sys.argv[0]).absolute()
    if command.name != "recall" or not command.exists():
        raise RecallError("Run this as `recall install`.")
    return command


def _short(path: Path) -> str:
    text, home = str(path), str(Path.home())
    return "~" + text[len(home) :] if text.startswith(home + os.sep) else text
