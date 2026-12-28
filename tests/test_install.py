"""Installing into a pretend home folder, with stand-ins for claude and codex."""

import json
import re
import sys
import tomllib

import pytest

from recall import install
from recall.cli import main
from recall.store import RecallError, Store


def read(path):
    return json.loads(path.read_text())


def everything(home):
    """All files and links except our own folder, and the record of calls."""
    return {
        str(path.relative_to(home)): path.read_text() if path.is_file() else ""
        for path in home.rglob("*")
        if not path.is_dir() and ".recall" not in path.parts and path.name != "calls"
    }


def test_both_assistants_are_connected(home):
    report = install.install()
    assert report.problems == []
    recall = str(home / "bin" / "recall")

    server = read(home / ".claude.json")["mcpServers"]["recall"]
    assert [server["command"], *server["args"]] == [recall, "mcp", "--assistant", "claude-code"]
    server = tomllib.loads((home / ".codex/config.toml").read_text())["mcp_servers"]["recall"]
    assert [server["command"], *server["args"]] == [recall, "mcp", "--assistant", "codex"]

    settings = read(home / ".claude/settings.json")
    assert set(settings["hooks"]) == {
        "SessionStart",
        "UserPromptSubmit",
        "PostToolUse",
        "Stop",
        "StopFailure",
    }
    [group] = settings["hooks"]["PostToolUse"]
    # With only these characters, Claude Code compares whole names instead of a pattern.
    assert re.fullmatch(r"[\w|]+", group["matcher"])
    assert {"Edit", "Bash", "mcp__recall__save_task"} <= set(group["matcher"].split("|"))
    assert settings["permissions"] == {
        "allow": [
            "mcp__recall__save_task",
            "mcp__recall__resume_task",
            "mcp__recall__task_versions",
            "mcp__recall__undo_task",
            "mcp__recall__search_history",
            "mcp__recall__search_facts",
            "mcp__recall__save_fact",
            "mcp__recall__find_howtos",
        ],
        "ask": [
            "mcp__recall__change_fact",
            "mcp__recall__end_fact",
            "mcp__recall__forget_fact",
            "mcp__recall__save_howto",
            "mcp__recall__change_howto",
            "mcp__recall__forget_howto",
        ],
    }
    hooks = read(home / ".codex/hooks.json")
    assert set(hooks["hooks"]) == {"SessionStart", "UserPromptSubmit", "Stop"}
    # The space in the path must not split the command in two.
    [group] = hooks["hooks"]["Stop"]
    assert group["hooks"][0]["command"] == f"'{recall}' hook --assistant codex"

    for folder in (".claude/skills", ".agents/skills"):
        for skill in install.SKILLS:
            assert (home / folder / skill / "SKILL.md").read_text().startswith("---\nname: ")


def test_installing_again_changes_nothing(home):
    install.install()
    before, calls = everything(home), (home / "calls").read_text()

    report = install.install()

    assert everything(home) == before
    assert (home / "calls").read_text() == calls
    assert report.lines.count("  already up to date") == 3


def test_uninstall_restores_what_was_there(home):
    mine = {
        "model": "opus",
        "permissions": {"allow": ["Bash(ls)"], "deny": ["Read(.env)"]},
        "hooks": {
            "Stop": [{"hooks": [{"type": "command", "command": "say done é"}]}],
            "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "x"}]}],
        },
    }
    settings = home / ".claude/settings.json"
    settings.parent.mkdir()
    settings.write_text(json.dumps(mine))
    settings.chmod(0o600)
    other_skill = home / ".agents/skills/other/SKILL.md"
    other_skill.parent.mkdir(parents=True)
    other_skill.write_text("mine")

    install.install()
    installed = read(settings)
    assert installed["hooks"]["Stop"][0] == mine["hooks"]["Stop"][0]
    assert len(installed["hooks"]["Stop"]) == 2
    assert settings.stat().st_mode & 0o777 == 0o600
    [copy] = (home / ".recall/backups").iterdir()
    assert read(copy) == mine

    assert install.uninstall().problems == []
    assert read(settings) == mine
    assert other_skill.read_text() == "mine"
    assert not (home / ".codex/hooks.json").exists()
    assert list((home / ".claude/skills").iterdir()) == []


def test_hook_from_an_old_place_is_replaced(home):
    old = {"type": "command", "command": "/old/recall hook --assistant codex", "timeout": 10}
    path = home / ".codex/hooks.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [old]}]}}))
    install.install()
    [group] = read(path)["hooks"]["Stop"]
    assert "/old/" not in group["hooks"][0]["command"]


def test_update_adds_the_new_hook_and_leaves_the_trusted_ones(home):
    """Codex asks again about a changed hook, so the hooks from before must stay the same."""
    install.install()
    path = home / ".codex/hooks.json"
    current = read(path)
    before = {"hooks": {k: v for k, v in current["hooks"].items() if k != "SessionStart"}}
    path.write_text(json.dumps(before))
    install.install()
    assert read(path) == current


def test_update_corrects_the_list_of_watched_tools(home):
    install.install()
    path = home / ".claude/settings.json"
    current = read(path)
    before = read(path)
    before["hooks"]["PostToolUse"][0]["matcher"] = "Edit"
    path.write_text(json.dumps(before))
    install.install()
    assert read(path) == current


def test_a_permission_you_moved_stays_moved(home):
    install.install()
    path = home / ".claude/settings.json"
    settings = read(path)
    settings["permissions"]["ask"].remove("mcp__recall__change_fact")
    settings["permissions"]["allow"].append("mcp__recall__change_fact")
    path.write_text(json.dumps(settings))
    install.install()
    assert read(path) == settings
    install.uninstall()
    assert not path.exists()


def test_update_stops_asking_before_a_new_fact_once(home):
    install.install()
    path = home / ".claude/settings.json"
    current = read(path)
    older = read(path)
    older["permissions"]["allow"].remove("mcp__recall__save_fact")
    older["permissions"]["ask"] = ["mcp__recall__save_fact", "mcp__recall__forget_fact"]
    path.write_text(json.dumps(older))
    install.install()
    for kind in ("allow", "ask"):
        assert set(read(path)["permissions"][kind]) == set(current["permissions"][kind])

    # From here on, asking before a new fact is what you chose.
    chosen = read(path)
    chosen["permissions"]["allow"].remove("mcp__recall__save_fact")
    chosen["permissions"]["ask"].append("mcp__recall__save_fact")
    path.write_text(json.dumps(chosen))
    install.install()
    assert read(path) == chosen


def test_moved_command_is_connected_again(home, monkeypatch):
    install.install()
    moved = home / "new" / "recall"
    moved.parent.mkdir()
    moved.touch()
    monkeypatch.setattr(sys, "argv", [str(moved)])
    assert install.install().problems == []
    assert read(home / ".claude.json")["mcpServers"]["recall"]["command"] == str(moved)


def test_only_one_assistant(home):
    (home / "bin/codex").unlink()
    report = install.install()
    assert "Codex: not found, skipped" in report.lines
    assert not (home / ".codex").exists()


def test_no_assistant_at_all(home):
    (home / "bin/codex").unlink()
    (home / "bin/claude").unlink()
    with pytest.raises(RecallError, match="Neither"):
        install.install()
    assert not (home / ".recall").exists()


@pytest.mark.parametrize("text", ["{ // a comment\n}", "[]", '{"hooks": {"Stop": "odd"}}'])
def test_unreadable_settings_are_left_alone(home, text):
    settings = home / ".claude/settings.json"
    settings.parent.mkdir()
    settings.write_text(text)

    report = install.install()

    assert settings.read_text() == text
    assert "left alone" in report.problems[0]
    assert (home / ".codex/hooks.json").exists(), "the other assistant is still connected"


def test_someone_elses_things_called_recall_are_kept(home):
    (home / ".claude.json").write_text('{"mcpServers": {"recall": {"command": "other-recall"}}}')
    skill = home / ".claude/skills/recall-resume"
    skill.mkdir(parents=True)

    report = install.install()

    assert len(report.problems) == 2
    assert read(home / ".claude.json")["mcpServers"]["recall"]["command"] == "other-recall"
    install.uninstall()
    assert read(home / ".claude.json")["mcpServers"]["recall"]["command"] == "other-recall"
    assert skill.is_dir()


def test_linked_settings_stay_linked(home):
    real = home / "dotfiles/settings.json"
    real.parent.mkdir()
    real.write_text('{"model": "opus"}')
    link = home / ".claude/settings.json"
    link.parent.mkdir()
    link.symlink_to(real)
    install.install()
    assert link.is_symlink()
    assert "hooks" in read(real)


def test_failed_command_is_reported(home):
    (home / "bin/codex").write_text("#!/bin/sh\necho broken >&2\nexit 1\n")
    assert install.install().problems == ["codex mcp add failed: broken"]


def test_test_setting_is_refused(home, monkeypatch):
    monkeypatch.setenv("RECALL_HOME", "/somewhere")
    with pytest.raises(RecallError, match="only for tests"):
        install.install()


def test_uninstall_keeps_tasks_unless_told_otherwise(home, monkeypatch, capsys):
    assert main(["install"]) == 0
    assert "/hooks" in capsys.readouterr().out
    Store().close()

    assert main(["uninstall"]) == 0
    assert (home / ".recall/recall.db").exists()

    monkeypatch.setattr("builtins.input", lambda _: "n")
    main(["uninstall", "--delete-data"])
    assert (home / ".recall/recall.db").exists()

    main(["uninstall", "--delete-data", "--yes"])
    assert not (home / ".recall").exists()


def test_no_network_only_costs_the_search_by_meaning(home, fetch, capsys):
    fetch.files = None
    assert main(["install"]) == 1
    output = capsys.readouterr().out
    assert "NOT DONE: no network in tests. Until you install again, search only" in output
    assert "connected the tools" in output

    install.uninstall()
    assert not (home / ".recall" / "models").exists()
