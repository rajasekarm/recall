"""Both assistants only load a skill whose file is laid out correctly."""

import re
from importlib.resources import files

import pytest

from recall import server
from recall.install import SKILLS as NAMES

SKILLS = files("recall") / "skills"


def test_all_skills_are_in_the_package():
    assert {skill.name for skill in SKILLS.iterdir()} == set(NAMES)


@pytest.mark.parametrize("name", NAMES)
def test_skill_is_valid(name):
    text = (SKILLS / name / "SKILL.md").read_text()
    header = re.match(r"---\nname: (.+)\ndescription: (.+)\n---\n", text)
    assert header, "SKILL.md must start with a name and a description"
    assert header[1] == name
    assert len(header[2]) <= 1024
    assert ": " not in header[2], "a colon would break the YAML"


@pytest.mark.parametrize("name", NAMES)
def test_skill_only_names_things_that_exist(name):
    text = (SKILLS / name / "SKILL.md").read_text()
    source = files("recall").joinpath("server.py").read_text()
    assert server.build_server("codex")
    for word in re.findall(r"`([a-z]+(?:_[a-z]+)*)`", text):
        assert re.search(rf"\b{word}\b", source), f"{word} is not a tool or a field"
