"""Check plainspoken in a repo shaped like a fiction project: stories next to a few helper scripts.

These tests copy the setup a writer's repo would have, with made-up text: a script folder whose
name has a space in it, story folders full of prose that breaks the rules on purpose, and a short
allowlist of technical docs. The stories must never be linted or gated, with or without a config,
and the scripts must still get the code gate once the repo opts in.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from plainspoken.config import read_config
from plainspoken.prose import vale_runner

REPO_ROOT = Path(__file__).resolve().parents[2]
GATE_SH = REPO_ROOT / "scripts" / "gate.sh"
EN_DASH = "\u2013"

STORY_TEXT = f"She waited by the door. It was late {EN_DASH} too late. They left.\n"
SCRIPT_TEXT = '"""Count the words in a story, so the writer can see how long a scene runs."""\n'
CONFIG_TEXT = """
[code]
folders = ["tool scripts"]

[names.glossary]
e = "error"

[prose]
paths = ["INSTALL.md", "tests/README.md"]
exclude = ["Stories", "Outlines", "reading list.md"]
"""

needs_vale = pytest.mark.skipif(shutil.which("vale") is None, reason="Vale isn't installed")


def make_story_repo(root: Path, with_config: bool) -> Path:
    """Build the made-up repo, with a `.git` folder so the config search stops at its root."""
    (root / ".git").mkdir(parents=True)
    for folder in ("tool scripts", "Stories", "Outlines", "tests"):
        (root / folder).mkdir()
    (root / "tool scripts" / "count_words.py").write_text(SCRIPT_TEXT, encoding="utf-8")
    (root / "Stories" / "chapter one.md").write_text(STORY_TEXT, encoding="utf-8")
    (root / "Stories" / "helper.py").write_text(SCRIPT_TEXT, encoding="utf-8")
    (root / "Outlines" / "plan.md").write_text(STORY_TEXT, encoding="utf-8")
    (root / "reading list.md").write_text(STORY_TEXT, encoding="utf-8")
    (root / "INSTALL.md").write_text("Install the tools before the first run.\n", encoding="utf-8")
    readme_text = "Run the tests from the repo root.\n"
    (root / "tests" / "README.md").write_text(readme_text, encoding="utf-8")
    if with_config:
        (root / ".readability.toml").write_text(CONFIG_TEXT, encoding="utf-8")
    return root


def run_gate(
    root: Path, tool_name: str, tool_input: dict, event: str = "PreToolUse"
) -> subprocess.CompletedProcess:
    """Send one hook payload to the plugin's hook launcher, the way Claude Code does.

    The PostToolUse hook is the same launcher with `--when post`, as hooks.json runs it.
    """
    payload = {
        "session_id": "test",
        "cwd": str(root),
        "hook_event_name": event,
        "tool_name": tool_name,
        "tool_input": tool_input,
    }
    arguments = ["--when", "post"] if event == "PostToolUse" else []
    return subprocess.run(
        [str(GATE_SH), *arguments], input=json.dumps(payload), capture_output=True, text=True,
        cwd=root, timeout=60,
    )


def story_edits(root: Path) -> list[tuple[str, dict]]:
    """Return edits a writing session makes every day: prose, a plan, a new note and a script."""
    return [
        ("Edit", {"file_path": str(root / "Stories" / "chapter one.md"),
                  "old_string": "They left.", "new_string": f"They left {EN_DASH} fast."}),
        ("Write", {"file_path": str(root / "Outlines" / "new plan.md"), "content": STORY_TEXT}),
        ("Edit", {"file_path": str(root / "Stories" / "helper.py"),
                  "old_string": SCRIPT_TEXT, "new_string": SCRIPT_TEXT + "e = 1\n"}),
        ("Write", {"file_path": str(root / "tool scripts" / "new_tool.py"),
                   "content": "def run(a):\n    return a\n"}),
    ]


def test_gate_is_silent_in_a_story_repo_without_a_config(tmp_path: Path) -> None:
    """Let every edit through without a word, because the repo never asked for plainspoken."""
    root = make_story_repo(tmp_path / "repo", with_config=False)
    for tool_name, tool_input in story_edits(root):
        result = run_gate(root, tool_name, tool_input)
        assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert not (root / "tool scripts" / "new_tool.py").exists()


def test_gate_leaves_stories_alone_once_the_repo_opts_in(tmp_path: Path) -> None:
    """Gate only the script folder, so story edits and stray scripts elsewhere stay silent."""
    root = make_story_repo(tmp_path / "repo", with_config=True)
    story_edit, plan_write, outside_script, new_script = story_edits(root)
    for tool_name, tool_input in (story_edit, plan_write, outside_script):
        result = run_gate(root, tool_name, tool_input)
        assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    blocked = run_gate(root, *new_script)
    assert blocked.returncode == 2
    assert "tool scripts/new_tool.py" in blocked.stderr


@pytest.mark.parametrize("with_config", [False, True], ids=["no-config", "opted-in"])
def test_post_hook_is_silent_on_story_edits(tmp_path: Path, with_config: bool) -> None:
    """Stay silent after a story edit too, with or without a config."""
    root = make_story_repo(tmp_path / "repo", with_config=with_config)
    story_edit, plan_write, outside_script, _ = story_edits(root)
    for tool_name, tool_input in (story_edit, plan_write, outside_script):
        result = run_gate(root, tool_name, tool_input, event="PostToolUse")
        assert (result.returncode, result.stdout, result.stderr) == (0, "", "")


def test_excluded_story_folders_never_reach_vale(tmp_path: Path) -> None:
    """Hand Vale only the allowlisted docs and the scripts, even when story files are named."""
    root = make_story_repo(tmp_path / "repo", with_config=True)
    settings = read_config(root / ".readability.toml")
    listed = vale_runner.list_repo_files(settings)
    linted = sorted(path.relative_to(root).as_posix() for path in listed)
    assert linted == ["INSTALL.md", "tests/README.md", "tool scripts/count_words.py"]
    story_files = [root / "Stories" / "chapter one.md", root / "Outlines" / "plan.md",
                   root / "reading list.md", root / "Stories" / "helper.py"]
    named = vale_runner.filter_named_files(story_files, configured_only=True)
    assert named.kept == []
    assert named.left_out == len(story_files)


def test_exclude_alone_keeps_stories_out_of_a_wide_glob(tmp_path: Path) -> None:
    """Keep the story folders out through `exclude` alone, even when `paths` takes every file."""
    root = make_story_repo(tmp_path / "repo", with_config=True)
    wide = CONFIG_TEXT.replace('paths = ["INSTALL.md", "tests/README.md"]', 'paths = ["**/*.md"]')
    (root / ".readability.toml").write_text(wide, encoding="utf-8")
    settings = read_config(root / ".readability.toml")
    listed = vale_runner.list_repo_files(settings)
    linted = sorted(path.relative_to(root).as_posix() for path in listed)
    assert linted == ["INSTALL.md", "tests/README.md", "tool scripts/count_words.py"]


@needs_vale
def test_one_bad_front_matter_file_does_not_sink_the_batch(tmp_path: Path) -> None:
    """Still report the good file's findings when another file's front matter won't parse."""
    good = tmp_path / "good.md"
    good.write_text("The loader skips empty rows. It logs each one.\n", encoding="utf-8")
    broken = tmp_path / "broken.md"
    broken.write_text('---\nname: note\ndescription: "Quoted" and then more words\n---\n\nText.\n',
                      encoding="utf-8")
    run = vale_runner.lint_paths([good, broken])
    assert any(finding.path.endswith("good.md") for finding in run.findings)
    [note] = [note for note in run.notes if "broken.md" in note]
    assert "\n" not in note and "skipped" in note
