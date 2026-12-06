"""Run the edit pass through its real launcher with a stand-in `claude` command on the path.

This covers what the unit tests can't: the shell launcher, Python's isolated mode, the import
path, and the exact command line and folder the editor is started with.
"""
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent.parent
LAUNCHER = REPO / "scripts" / "plain_edit.sh"

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the stand-in is a shell-style script")

FAKE_CLAUDE = """#!/usr/bin/env python3
import json, os, sys
prompt = sys.stdin.read()
body = prompt.split("<body>\\n", 1)[1].rsplit("\\n</body>", 1)[0]
record = {"argv": sys.argv[1:], "cwd": os.getcwd(), "entries": sorted(os.listdir("."))}
with open(os.environ["FAKE_CLAUDE_LOG"], "w") as handle:
    json.dump(record, handle)
print(json.dumps({"type": "result", "result": body.replace("gains", "adds")}))
"""


@pytest.fixture
def workspace(tmp_path):
    bin_folder = tmp_path / "bin"
    bin_folder.mkdir()
    fake = bin_folder / "claude"
    fake.write_text(FAKE_CLAUDE, encoding="utf-8")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".git").mkdir()
    environment = dict(os.environ)
    environment["PATH"] = f"{bin_folder}{os.pathsep}{environment['PATH']}"
    environment["FAKE_CLAUDE_LOG"] = str(tmp_path / "log.json")
    return repo, environment, tmp_path / "log.json"


def run_launcher(repo, environment, *arguments):
    return subprocess.run([str(LAUNCHER), *arguments], cwd=repo, env=environment,
                          capture_output=True, text=True, check=False)


def test_the_launcher_edits_a_draft_and_starts_claude_the_documented_way(workspace):
    repo, environment, log = workspace
    draft = repo / "draft.md"
    draft.write_text(
        "Closes #8\n\nThe change gains a flag, `--fast`, used 3 times.\n", encoding="utf-8")
    done = run_launcher(repo, environment, str(draft))
    assert done.returncode == 0, done.stdout + done.stderr
    assert (repo / "draft.edited.md").read_text(encoding="utf-8") == (
        "Closes #8\n\nThe change adds a flag, `--fast`, used 3 times.\n")
    record = json.loads(log.read_text(encoding="utf-8"))
    assert record["argv"] == [
        "-p", "--model", "opus", "--strict-mcp-config", "--no-session-persistence",
        "--setting-sources", "project",
        "--output-format", "json", "--tools", ""]
    assert record["entries"] == [], "the editor starts in an empty folder"
    assert Path(record["cwd"]).resolve() != repo.resolve()


def test_a_config_keep_pattern_reaches_the_launcher_run(workspace):
    repo, environment, _ = workspace
    (repo / ".readability.toml").write_text(
        '[prose]\nkeep_patterns = ["^Ticket: "]\n', encoding="utf-8")
    draft = repo / "draft.md"
    draft.write_text("Ticket: AB-12 gains nothing.\n", encoding="utf-8")
    done = run_launcher(repo, environment, str(draft))
    assert done.returncode == 0, done.stdout + done.stderr
    edited = (repo / "draft.edited.md").read_text(encoding="utf-8")
    assert edited == "Ticket: AB-12 gains nothing.\n"


def test_the_exit_code_2_comes_through_the_launcher(workspace):
    repo, environment, _ = workspace
    draft = repo / "draft.md"
    draft.write_text("It uses `gains` here.\n", encoding="utf-8")
    done = run_launcher(repo, environment, str(draft))
    assert done.returncode == 2
    assert "lost these names: gains" in done.stdout


def test_exit_code_1_when_claude_is_not_installed(workspace):
    repo, environment, _ = workspace
    environment["PATH"] = os.pathsep.join([os.path.dirname(sys.executable), "/usr/bin", "/bin"])
    draft = repo / "draft.md"
    draft.write_text("Text.\n", encoding="utf-8")
    done = run_launcher(repo, environment, str(draft))
    assert done.returncode == 1
    assert "no edit was written" in done.stdout
