"""Tests for the skill and the slash command, which are the only always-loaded text.

The skill's name and description sit in every session on the account, so they have a budget.
"""
import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
SKILL = REPO / "skills" / "plainspoken" / "SKILL.md"
COMMAND = REPO / "commands" / "plain-edit.md"
ALWAYS_ON_BUDGET = 200


def front_matter(path):
    """Return the front matter of a markdown file as a dict of its one-line values."""
    block = re.match(r"---\n(.*?)\n---\n", path.read_text(encoding="utf-8"), re.DOTALL)
    assert block, f"{path.name} has no front matter"
    pairs = (line.split(": ", 1) for line in block.group(1).split("\n"))
    return {key: value for key, value in pairs}


def test_the_skill_name_matches_its_folder():
    assert front_matter(SKILL)["name"] == "plainspoken"


def test_the_always_on_text_stays_short():
    fields = front_matter(SKILL)
    assert len(fields["name"]) + len(fields["description"]) <= ALWAYS_ON_BUDGET


def test_the_description_says_when_to_use_it_and_names_the_config():
    description = front_matter(SKILL)["description"]
    assert description.count(". ") <= 1, "one or two sentences"
    for trigger in ("PR body", "README", "docstring", "comment", ".readability.toml"):
        assert trigger in description


def test_the_skill_tells_the_model_to_skip_repos_without_a_config():
    assert "only in a repo that has a `.readability.toml`" in SKILL.read_text(encoding="utf-8")


def test_the_skill_names_the_three_commands():
    text = SKILL.read_text(encoding="utf-8")
    for module in ("plainspoken.prose.vale_runner", "plainspoken.codecheck.scan"):
        assert module in text
    assert "/plainspoken:plain-edit" in text


def test_the_command_runs_the_launcher_and_may_only_run_that():
    fields = front_matter(COMMAND)
    assert fields["allowed-tools"] == 'Bash("${CLAUDE_PLUGIN_ROOT}/scripts/plain_edit.sh":*)'
    assert '"${CLAUDE_PLUGIN_ROOT}/scripts/plain_edit.sh" $ARGUMENTS' in COMMAND.read_text(
        encoding="utf-8")


def test_nothing_is_injected_into_a_session():
    assert "SessionStart" not in (REPO / "hooks" / "hooks.json").read_text(encoding="utf-8")


def test_the_skill_keeps_to_the_files_the_config_lists():
    """Say that files the config leaves out follow the repo's own guides, not these rules."""
    text = SKILL.read_text(encoding="utf-8")
    assert "only the files the config's `[prose]` paths list" in text
    assert "follow the repo's own guides" in text
