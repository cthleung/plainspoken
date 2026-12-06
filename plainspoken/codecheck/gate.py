"""Stop an agent's edit, or a commit, when it adds a code problem the repo's rules don't allow.

Claude Code reaches this through the plugin's hooks, which call `check_hook` before an edit and
`check_after_hook` after it, once they've found the repo's `.readability.toml`. The command line
covers the rest: `plainspoken-gate --tool claude|copilot|codex` reads a hook's JSON on stdin,
`--when post` shows warnings after an edit, and `--when commit` checks the staged files from a
git pre-commit hook. A file no config covers goes through without a word, and so does anything
the gate can't read or rebuild, because a hook that guesses wrong would stop good edits.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from plainspoken.codecheck.edits import (
    SettingsFinder,
    apply_tool_call,
    list_touched_paths,
    read_disk,
)
from plainspoken.codecheck.patching import PatchError
from plainspoken.codecheck.rules import BLOCK, WARN
from plainspoken.codecheck.repo_settings import CodeSettings, GlossaryError, read_code_settings
from plainspoken.codecheck.verdict import (
    SKIP,
    FileVersions,
    Problem,
    judge_file,
    write_block_message,
    write_report,
)
from plainspoken.config import ConfigError, ReadabilityConfig, load_config, read_config

CLAUDE = "claude"
COPILOT = "copilot"
CODEX = "codex"
PRE = "pre"
POST = "post"
COMMIT = "commit"

# Claude Code reads exit 2 as "block this tool call" and shows the stderr text to the model.
CLAUDE_BLOCK_EXIT = 2
# A plain git hook can tell this code apart from a crash (exit 1) and let a crashed check through.
# The pre-commit framework fails the commit on any code that isn't 0, so the commit check catches
# the errors it expects and returns 0 for them.
COMMIT_BLOCK_EXIT = 3
RENAME_PREFIX = "R"
# The errors a check can hit on a file it can't read, a config it can't use or git going wrong.
# Each one lets the change through with a single line, since a broken check must never stop work.
EXPECTED_ERRORS = (OSError, ValueError, SyntaxError, RuntimeError, PatchError)


@dataclass(frozen=True)
class GateRequest:
    """Hold who is asking and the config the hook already found for the edited file, if any.

    An edit is checked against the config of the repo its own file sits in, so `readability`
    only saves reading the same file twice.
    """

    tool: str
    readability: ReadabilityConfig | None = None


def read_tool_input(text: str) -> tuple[object, str] | None:
    """Return the tool input and the working folder from a hook's JSON, or None when unreadable.

    Claude Code and Codex send `tool_input`, and Copilot's own format sends `toolArgs`, often as a
    JSON string inside the JSON.
    """
    try:
        payload = json.loads(text or "{}")
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    tool_input = payload.get("tool_input", payload.get("toolArgs"))
    if isinstance(tool_input, str):
        try:
            tool_input = json.loads(tool_input)
        except ValueError:
            return None
    return tool_input, str(payload.get("cwd") or "")


def make_finder(request: GateRequest) -> SettingsFinder:
    """Return a settings finder that already knows the config the hook loaded."""
    finder = SettingsFinder()
    if request.readability is not None:
        finder.remember(request.readability)
    return finder


def collect_problems(versions_list: list[FileVersions], new_keeps: str) -> list[Problem]:
    """Judge each file and return every new problem, leaving out files that didn't parse."""
    problems = []
    for versions in versions_list:
        problems += judge_file(versions, new_keeps) or []
    return problems


def send_block(tool: str, reason: str) -> int:
    """Tell the tool to stop the edit, in the form that tool reads, and return the exit code.

    Copilot gets both its own top-level fields and the VS Code form, since its CLI and the VS
    Code extension each read one of them.
    """
    if tool == CLAUDE:
        print(reason, file=sys.stderr)
        return CLAUDE_BLOCK_EXIT
    decision = {"permissionDecision": "deny", "permissionDecisionReason": reason}
    output: dict = {"hookSpecificOutput": {"hookEventName": "PreToolUse", **decision}}
    if tool == COPILOT:
        output.update(decision)
    print(json.dumps(output))
    return 0


def send_context(tool: str, text: str) -> int:
    """Hand a note to the model after an edit, in the PostToolUse form, and return 0."""
    context = {"hookEventName": "PostToolUse", "additionalContext": text}
    output: dict = {"hookSpecificOutput": context}
    if tool == COPILOT:
        output["additionalContext"] = text
    print(json.dumps(output))
    return 0


def find_cwd(raw_cwd: str) -> Path:
    """Return the folder relative paths start from: the hook's cwd, or this process's folder."""
    return Path(raw_cwd) if raw_cwd else Path.cwd()


def check_edit(text: str, request: GateRequest) -> int:
    """Block a planned edit that adds a problem, judged on the files rebuilt in memory."""
    tool_call = read_tool_input(text)
    if tool_call is None:
        return 0
    tool_input, raw_cwd = tool_call
    rebuild = apply_tool_call(tool_input, find_cwd(raw_cwd), make_finder(request))
    versions_list = rebuild.list_versions()
    problems = collect_problems(versions_list, BLOCK)
    blocking = [problem for problem in problems if problem.blocks]
    if not blocking:
        return 0
    return send_block(request.tool, write_block_message(blocking, "edit"))


def read_git_file(root: Path, spec: str) -> str | None:
    """Return a file's text from git, like "HEAD:./app/main.py", or None when git has no such file.

    No file in HEAD means the whole file is new, so every problem in it counts. A path after "./"
    is read from the root, which keeps a config in a subfolder of the repo working.
    """
    try:
        completed = subprocess.run(
            ["git", "show", spec], cwd=root, capture_output=True, encoding="utf-8", check=False
        )
    except (OSError, UnicodeDecodeError):
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout.replace("\r\n", "\n")


def check_after_edit(text: str, request: GateRequest) -> int:
    """Show the model every problem an edit left in its files since the last commit.

    Claude Code only shows a PreToolUse hook's stderr when it blocks, so warnings need this second
    look once the edit has happened. Each file is compared with HEAD in its own repo.
    """
    tool_call = read_tool_input(text)
    if tool_call is None:
        return 0
    tool_input, raw_cwd = tool_call
    rebuild = apply_tool_call(tool_input, find_cwd(raw_cwd), make_finder(request))
    versions_list = []
    for touched, settings in list_touched_paths(rebuild):
        source = read_disk(touched.full_path())
        if source is not None:
            old_source = read_git_file(touched.root, f"HEAD:./{touched.path}")
            versions_list.append(FileVersions(touched.path, old_source, source, settings))
    problems = collect_problems(versions_list, WARN)
    if not problems:
        return 0
    return send_context(request.tool, write_report(problems))


def list_staged(root: Path) -> list[tuple[str, str]]:
    """Return each staged added, changed or renamed file under the root as (path now, path in HEAD).

    `--relative` gives paths from the root and leaves out files outside it, so a config in a
    subfolder only judges its own files.
    """
    command = [
        "git", "diff", "--cached", "--name-status", "-z", "-M", "--diff-filter=ACMR", "--relative",
    ]
    completed = subprocess.run(
        command, cwd=root, capture_output=True, encoding="utf-8", check=False
    )
    if completed.returncode != 0:
        raise RuntimeError(f"git diff failed: {completed.stderr.strip()}")
    fields = completed.stdout.split("\0")
    staged = []
    position = 0
    while position + 1 < len(fields):
        status = fields[position]
        if status.startswith(RENAME_PREFIX):
            staged.append((fields[position + 2], fields[position + 1]))
            position += 3
        else:
            staged.append((fields[position + 1], fields[position + 1]))
            position += 2
    return staged


def check_commit(settings: CodeSettings) -> int:
    """Block a commit whose staged Python files add problems compared with HEAD.

    New keeps go through, because a person adds them by hand, and the ratchet still counts them.
    """
    versions_list = []
    for path, head_path in list_staged(settings.root):
        if not settings.is_checked(path):
            continue
        staged_source = read_git_file(settings.root, f":./{path}")
        if staged_source is not None:
            old_source = read_git_file(settings.root, f"HEAD:./{head_path}")
            versions_list.append(FileVersions(path, old_source, staged_source, settings))
    problems = collect_problems(versions_list, SKIP)
    blocking = [problem for problem in problems if problem.blocks]
    if blocking:
        print(write_block_message(blocking, "commit"), file=sys.stderr)
        return COMMIT_BLOCK_EXIT
    if problems:
        print(write_report(problems), file=sys.stderr)
    return 0


def check_hook(text: str, readability: ReadabilityConfig) -> int:
    """Judge one Claude Code PreToolUse payload for the plugin's hook, returning 0 or 2.

    The hook found `readability` for the edited file and handles every error itself, so this
    only rebuilds the edit and writes the block message to stderr when it stops one.
    """
    return check_edit(text, GateRequest(CLAUDE, readability))


def check_after_hook(text: str, readability: ReadabilityConfig) -> int:
    """Judge one Claude Code PostToolUse payload, printing any warnings as JSON and returning 0."""
    return check_after_edit(text, GateRequest(CLAUDE, readability))


def load_commit_settings(config_path: str) -> CodeSettings | None:
    """Return the settings for a commit check, or None when no config covers the working folder.

    `[gate] enabled = false` only turns off the edit gate, so the commit check still runs then.
    """
    readability = read_config(config_path) if config_path else load_config(Path.cwd())
    if readability is None:
        return None
    return read_code_settings(readability)


def run_commit(config_path: str) -> int:
    """Check the staged files, and let the commit through with one line if the check breaks."""
    try:
        settings = load_commit_settings(config_path)
        if settings is None:
            return 0
        return check_commit(settings)
    except (ConfigError, GlossaryError, *EXPECTED_ERRORS) as error:
        print(f"plainspoken: the commit check failed and let this commit through: {error}",
              file=sys.stderr)
        return 0


def run_hook(options: argparse.Namespace) -> int:
    """Check one hook payload from stdin, and let the edit through with one line if that breaks."""
    # Windows reads stdin in its local code page, and the hook JSON is always UTF-8.
    text = sys.stdin.buffer.read().decode("utf-8", errors="replace")
    try:
        request = GateRequest(options.tool)
        if options.when == POST:
            return check_after_edit(text, request)
        return check_edit(text, request)
    except (ConfigError, GlossaryError, *EXPECTED_ERRORS) as error:
        print(f"plainspoken: the edit gate failed and let this edit through: {error}",
              file=sys.stderr)
        return 0


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line parser."""
    parser = argparse.ArgumentParser(prog="plainspoken-gate", description=__doc__)
    parser.add_argument("--tool", choices=(CLAUDE, COPILOT, CODEX), default=CLAUDE)
    parser.add_argument("--when", choices=(PRE, POST, COMMIT), default=PRE)
    parser.add_argument("--config", default="", help="a config file to use for the commit check")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the gate, and return the exit code the calling tool expects."""
    options = build_parser().parse_args(argv)
    if options.when == COMMIT:
        return run_commit(options.config)
    return run_hook(options)


if __name__ == "__main__":
    sys.exit(main())
