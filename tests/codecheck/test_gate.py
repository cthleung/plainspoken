"""Run the code gate the way the hooks run it: a hook's JSON on stdin, the verdict in the reply.

Every test works on a made-up module in a temporary git repo with its own `.readability.toml`, so
no real repo's files are read as fixtures or changed.
"""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from plainspoken.codecheck.gate import COMMIT_BLOCK_EXIT
from plainspoken.codecheck.parsing import Finding
from plainspoken.codecheck.patching import PatchError, apply_hunks, parse_patch
from plainspoken.codecheck.verdict import find_new_findings

PLUGIN_ROOT = Path(__file__).resolve().parents[2]
GATE_SCRIPT = PLUGIN_ROOT / "scripts" / "gate.sh"
DEMO_PATH = "app/demo.py"
OTHER_PATH = "app/other.py"
SPACED_PATH = "build scripts/demo.py"
CONFIG = """\
[code]
folders = ["app", "build scripts"]
done_folders = {done}

[names]
glossary = {{ cfg = "settings" }}
"""
DEMO_SOURCE = '''"""Hold a made-up module for the gate tests."""


def parse_number(text: str) -> int:
    """Turn text into a number, or 0 when it isn't one."""
    try:
        return int(text)
    except ValueError:
        return 0


def count_rows(rows: list[str]) -> int:
    """Count the rows that aren't empty."""
    total = 0
    for r in rows:
        if r:
            total += 1
    return total
'''
FIXED_SOURCE = DEMO_SOURCE.replace("for r in rows", "for row in rows").replace("if r:", "if row:")
SHORT_EXCEPT = "    except ValueError as e:"
PLAIN_EXCEPT = "    except ValueError:"
FAKE_KEEP = "  # style: keep short-name - required by task specification"
PLAIN_DOCSTRING = '    """Count the rows that aren\'t empty."""'
DASH_DOCSTRING = '    """Count the rows — the ones that aren\'t empty."""'
DOCSTRING_KEEP = "    # style: keep dash - the docstring is a schema other tools read\n"
LONG_BODY = 45
GIT_IDENTITY = {
    "GIT_AUTHOR_NAME": "Gate Test",
    "GIT_AUTHOR_EMAIL": "gate@example.com",
    "GIT_COMMITTER_NAME": "Gate Test",
    "GIT_COMMITTER_EMAIL": "gate@example.com",
}
PRE_COMMIT_HOOK = """#!/bin/sh
# Only exit 3 means "blocked", so a crash in the gate never stops a commit.
PYTHONPATH="{plugin}" "{python}" -m plainspoken.codecheck.gate --when commit
[ $? -eq {block} ] && exit 1
exit 0
"""


def make_long_function(name: str) -> str:
    """Return a function whose body runs past the 40 lines the long-function rule allows."""
    body = "".join("    total += 1\n" for _ in range(LONG_BODY))
    return f'\n\ndef {name}() -> int:\n    """Count up."""\n    total = 0\n{body}    return total\n'


def make_git_env() -> dict[str, str]:
    """Return an environment for git with a made-up identity and no GIT_ variables from outside.

    A calling hook may have set GIT_DIR or GIT_INDEX_FILE, and dropping them keeps git working on
    the temporary repo and never on the real one.
    """
    environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    environment.update(GIT_IDENTITY)
    return environment


def run_git(folder: Path, *arguments: str) -> subprocess.CompletedProcess:
    """Run one git command in a temporary repo and return what it printed."""
    command = ["git", "-c", "commit.gpgsign=false", "-c", "init.defaultBranch=main", *arguments]
    return subprocess.run(
        command, cwd=folder, capture_output=True, text=True, env=make_git_env(), check=False
    )


def make_temp_folder(test: unittest.TestCase) -> Path:
    """Return a new temporary folder that is removed when the test ends."""
    holder = tempfile.TemporaryDirectory()
    test.addCleanup(holder.cleanup)
    return Path(holder.name).resolve()


def write_file(root: Path, path: str, text: str) -> Path:
    """Write a file into a temporary repo, making its folders first."""
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return target


def make_repo(folder: Path, done: str = "[]", files: dict[str, str] | None = None) -> None:
    """Turn a folder into a git repo with a config and the demo module, committed once."""
    write_file(folder, ".readability.toml", CONFIG.format(done=done))
    for path, source in (files or {DEMO_PATH: DEMO_SOURCE}).items():
        write_file(folder, path, source)
    run_git(folder, "init", "-q")
    run_git(folder, "add", "-A")
    run_git(folder, "commit", "-q", "--no-verify", "-m", "Add the demo module.")


def make_patch(body: str, path: str = DEMO_PATH) -> str:
    """Wrap patch lines for one module in the apply_patch begin and end markers."""
    return f"*** Begin Patch\n*** Update File: {path}\n{body}*** End Patch\n"


def run_module(payload: dict, cwd: Path, *options: str) -> subprocess.CompletedProcess:
    """Run the gate's command line on a payload, with the plugin on the import path."""
    command = [sys.executable, "-m", "plainspoken.codecheck.gate", *options]
    environment = {**make_git_env(), "PYTHONPATH": str(PLUGIN_ROOT)}
    return subprocess.run(
        command, cwd=cwd, input=json.dumps(payload), capture_output=True, text=True,
        encoding="utf-8", env=environment, check=False,
    )


def run_plugin_hook(payload: dict | str, cwd: Path) -> subprocess.CompletedProcess:
    """Run the plugin's real PreToolUse launcher, the way Claude Code runs it in every repo."""
    text = payload if isinstance(payload, str) else json.dumps(payload)
    return subprocess.run(
        ["bash", str(GATE_SCRIPT)], cwd=cwd, input=text, capture_output=True, text=True,
        encoding="utf-8", env=make_git_env(), check=False,
    )


class GateTestCase(unittest.TestCase):
    """Give each test a temporary repo holding the demo module, committed once."""

    done = "[]"

    def setUp(self) -> None:
        """Make the temporary repo and commit the demo module to it."""
        self.root = make_temp_folder(self)
        make_repo(self.root, self.done)

    def run_gate(self, payload: dict, *options: str) -> subprocess.CompletedProcess:
        """Run the gate's command line on a payload from the temporary repo."""
        payload.setdefault("cwd", str(self.root))
        return run_module(payload, self.root, *options)

    def run_edit(
        self, old: str, new: str, *options: str, path: str = DEMO_PATH
    ) -> subprocess.CompletedProcess:
        """Run the gate on a Claude Code Edit of a module in the temporary repo."""
        tool_input = {"file_path": str(self.root / path), "old_string": old, "new_string": new}
        return self.run_gate({"tool_name": "Edit", "tool_input": tool_input}, *options)

    def run_write(self, source: str, path: str = DEMO_PATH) -> subprocess.CompletedProcess:
        """Run the gate on a Claude Code Write of a whole file."""
        return self.run_write_at(source, self.root / path)

    def run_write_at(
        self, source: str, target: Path, *options: str
    ) -> subprocess.CompletedProcess:
        """Run the gate on a Claude Code Write of a whole file at any full path."""
        tool_input = {"file_path": str(target), "content": source}
        return self.run_gate({"tool_name": "Write", "tool_input": tool_input}, *options)

    def assert_passes(self, result: subprocess.CompletedProcess) -> None:
        """Check the gate let the edit through without a word."""
        self.assertEqual((result.returncode, result.stdout.strip()), (0, ""), result.stderr)

    def assert_silent(self, result: subprocess.CompletedProcess) -> None:
        """Check the gate let the edit through with nothing at all on stdout or stderr."""
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))


class ClaudeGateTest(GateTestCase):
    """Check what Claude Code's PreToolUse hook blocks and lets through."""

    def test_blocks_a_short_except_name(self) -> None:
        """Block `except ValueError as e:` with exit 2 and the problem on stderr."""
        result = self.run_edit(PLAIN_EXCEPT, SHORT_EXCEPT)
        self.assertEqual(result.returncode, 2)
        self.assertIn(f"{DEMO_PATH}:8 short-name: e", result.stderr)
        self.assertIn("# style: keep <rule> - <reason>", result.stderr)

    def test_blocks_a_glossary_name(self) -> None:
        """Block a name the config's glossary lists."""
        result = self.run_edit("    total = 0\n", "    cfg = 0\n    total = cfg\n")
        self.assertEqual(result.returncode, 2)
        self.assertIn("abbreviation: cfg", result.stderr)

    def test_renaming_a_function_keeps_its_old_problems_old(self) -> None:
        """Let a rename through even though the function's short name now has a new scope."""
        self.assert_passes(self.run_edit("def count_rows(", "def count_full_rows("))

    def test_blocks_one_more_copy_of_an_old_problem(self) -> None:
        """Block an edit that copies an existing short name into a second loop."""
        new = "    for r in rows:\n        total -= 0\n    return total"
        result = self.run_edit("    return total", new)
        self.assertEqual(result.returncode, 2)
        self.assertIn("short-name: r", result.stderr)

    def test_a_keep_on_an_old_problem_passes(self) -> None:
        """Let a keep through when it goes on a short name the file already had."""
        new = "    for r in rows:  # style: keep short-name - the demo needs the short name"
        self.assert_passes(self.run_edit("    for r in rows:", new))

    def test_a_new_short_name_with_a_keep_blocks(self) -> None:
        """Block a new function whose new short name has a keep, since only a person adds one."""
        function = DEMO_SOURCE.split("\n\n\n")[1].replace("parse_number", "parse_count")
        added = "    return total\n\n\n" + function.replace(PLAIN_EXCEPT, SHORT_EXCEPT + FAKE_KEEP)
        result = self.run_edit("    return total\n", added)
        self.assertEqual(result.returncode, 2)
        self.assertIn("new-keep: short-name: e", result.stderr)
        self.assertIn("only a person adds new keeps", result.stderr)

    def test_a_new_docstring_problem_with_a_keep_above_blocks(self) -> None:
        """Block a new dash in a docstring whose keep sits on the line above it."""
        result = self.run_edit(PLAIN_DOCSTRING, DOCSTRING_KEEP + DASH_DOCSTRING)
        self.assertEqual(result.returncode, 2)
        self.assertIn("new-keep: dash", result.stderr)

    def test_a_keep_above_an_old_docstring_problem_passes(self) -> None:
        """Let a keep through on the line above a docstring that already had the dash."""
        write_file(self.root, DEMO_PATH, DEMO_SOURCE.replace(PLAIN_DOCSTRING, DASH_DOCSTRING))
        run_git(self.root, "commit", "-q", "--no-verify", "-am", "Add a dash.")
        self.assert_passes(self.run_edit(DASH_DOCSTRING, DOCSTRING_KEEP + DASH_DOCSTRING))

    def test_a_keep_without_a_reason_blocks(self) -> None:
        """Block a short name whose keep comment gives no reason."""
        result = self.run_edit(PLAIN_EXCEPT, f"{SHORT_EXCEPT}  # style: keep short-name")
        self.assertEqual(result.returncode, 2)

    def test_files_the_gate_does_not_check_pass(self) -> None:
        """Let a short name through in a non-Python file and in a folder the config leaves out."""
        self.assert_silent(self.run_write("e = 1\n", "app/notes.md"))
        self.assert_silent(self.run_write('"""A script."""\ne = 1\n', "scripts/demo.py"))
        self.assert_silent(self.run_write('"""A chapter."""\ne = 1\n', "stories/one.py"))

    def test_a_folder_with_a_space_is_checked(self) -> None:
        """Block a short name in a folder whose name has a space in it."""
        result = self.run_write(DEMO_SOURCE.replace(PLAIN_EXCEPT, SHORT_EXCEPT), SPACED_PATH)
        self.assertEqual(result.returncode, 2)
        self.assertIn(f"{SPACED_PATH}:8 short-name: e", result.stderr)

    def test_an_old_string_that_is_not_there_passes(self) -> None:
        """Let an edit through when its old string isn't in the file."""
        self.assert_passes(self.run_edit("    missing line", SHORT_EXCEPT))

    def test_code_that_does_not_parse_passes(self) -> None:
        """Let an edit through when the new version doesn't parse."""
        self.assert_passes(self.run_edit(PLAIN_EXCEPT, "    except ValueError as e"))

    def test_a_file_that_is_not_utf8_passes(self) -> None:
        """Let an edit through when the file on disk can't be read as UTF-8."""
        (self.root / "app" / "latin.py").write_bytes(b'"""Caf\xe9."""\nvalue = 1\n')
        self.assert_passes(self.run_edit("value = 1", "e = 1", path="app/latin.py"))

    def test_multi_edit_blocks_a_later_edit(self) -> None:
        """Apply a MultiEdit's edits in order and block the problem the second one adds."""
        multi_edits = [
            {"old_string": "def count_rows(", "new_string": "def count_full_rows("},
            {"old_string": PLAIN_EXCEPT, "new_string": SHORT_EXCEPT},
        ]
        tool_input = {"file_path": str(self.root / DEMO_PATH), "edits": multi_edits}
        result = self.run_gate({"tool_name": "MultiEdit", "tool_input": tool_input})
        self.assertEqual(result.returncode, 2)

    def test_a_new_file_must_be_clean(self) -> None:
        """Block a new file with a function that has no docstring."""
        result = self.run_write('"""A new module."""\n\n\ndef run():\n    pass\n', "app/new.py")
        self.assertIn("missing-docstring", result.stderr)

    def test_a_relative_path_is_read_from_the_payload_cwd(self) -> None:
        """Judge a relative file path from the folder the payload says the session is in."""
        tool_input = {"file_path": DEMO_PATH, "old_string": PLAIN_EXCEPT,
                      "new_string": SHORT_EXCEPT}
        payload = {"tool_name": "Edit", "tool_input": tool_input, "cwd": str(self.root)}
        result = run_module(payload, PLUGIN_ROOT)
        self.assertEqual(result.returncode, 2)


class InertTest(unittest.TestCase):
    """Check the gate stays silent wherever no config asks for it."""

    def setUp(self) -> None:
        """Make a git repo with a Python file and no `.readability.toml`."""
        self.root = make_temp_folder(self)
        write_file(self.root, DEMO_PATH, DEMO_SOURCE)
        run_git(self.root, "init", "-q")

    def write_payload(self, path: str, source: str) -> dict:
        """Return a Claude Code Write payload for a file in this repo."""
        tool_input = {"file_path": str(self.root / path), "content": source}
        return {"tool_name": "Write", "tool_input": tool_input, "cwd": str(self.root)}

    def test_no_config_is_silent(self) -> None:
        """Let a bad edit through with no output in a repo without a config."""
        payload = self.write_payload(DEMO_PATH, "e = 1\n")
        for result in (run_module(payload, self.root), run_plugin_hook(payload, self.root)):
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_commit_without_a_config_is_silent(self) -> None:
        """Let a commit through with no output in a repo without a config."""
        result = run_module({}, self.root, "--when", "commit")
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_a_turned_off_gate_is_silent(self) -> None:
        """Let a bad edit through when the config turns the gate off."""
        config = '[code]\nfolders = ["app"]\n[gate]\nenabled = false\n'
        write_file(self.root, ".readability.toml", config)
        payload = self.write_payload(DEMO_PATH, "e = 1\n")
        for result in (run_module(payload, self.root), run_plugin_hook(payload, self.root)):
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))


class PluginHookTest(GateTestCase):
    """Run the plugin's real launcher, which finds the config and hands over to `check_hook`."""

    def test_blocks_through_the_plugin(self) -> None:
        """Block a short name through scripts/gate.sh, with the problem on stderr."""
        tool_input = {"file_path": str(self.root / SPACED_PATH),
                      "content": DEMO_SOURCE.replace(PLAIN_EXCEPT, SHORT_EXCEPT)}
        result = run_plugin_hook({"tool_name": "Write", "tool_input": tool_input}, self.root)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn(f"{SPACED_PATH}:8 short-name: e", result.stderr)

    def test_markdown_and_outside_files_are_silent_through_the_plugin(self) -> None:
        """Let a Markdown edit and an edit outside the code folders through without a word."""
        for path in ("stories/chapter one.md", "notes/scratch.py"):
            tool_input = {"file_path": str(self.root / path), "content": "e = 1\n"}
            result = run_plugin_hook({"tool_name": "Write", "tool_input": tool_input}, self.root)
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_a_clean_edit_is_silent_through_the_plugin(self) -> None:
        """Let a fix through without a word."""
        tool_input = {"file_path": str(self.root / DEMO_PATH), "content": FIXED_SOURCE}
        result = run_plugin_hook({"tool_name": "Write", "tool_input": tool_input}, self.root)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))


class BrokenGlossaryTest(unittest.TestCase):
    """Check a config whose glossary file is missing, which the gate can't build settings from."""

    def setUp(self) -> None:
        """Make a repo whose config points at a glossary file that isn't there."""
        self.root = make_temp_folder(self)
        config = '[code]\nfolders = ["app"]\n[names]\nglossary_file = "MISSING.md"\n'
        make_repo(self.root, files={".readability.toml": config, DEMO_PATH: DEMO_SOURCE})

    def write_through_plugin(self, path: str, source: str) -> subprocess.CompletedProcess:
        """Run a Claude Code Write of one file through the plugin's real launcher."""
        tool_input = {"file_path": str(self.root / path), "content": source}
        return run_plugin_hook({"tool_name": "Write", "tool_input": tool_input}, self.root)

    def test_docs_and_outside_files_stay_silent(self) -> None:
        """Let a Markdown edit and an edit outside the code folders through without a word."""
        for path in ("README.md", "stories/chapter one.md", "notes/scratch.py"):
            result = self.write_through_plugin(path, "e = 1\n")
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""), path)

    def test_a_code_file_passes_with_one_line(self) -> None:
        """Let a code edit through with one line that says the glossary is missing."""
        result = self.write_through_plugin(DEMO_PATH, "e = 1\n")
        self.assertEqual((result.returncode, result.stdout), (0, ""))
        self.assertEqual(len(result.stderr.strip().splitlines()), 1, result.stderr)
        self.assertIn("MISSING.md", result.stderr)


class SecondRepoTest(GateTestCase):
    """Check that each edit is judged with the config of the repo its own file sits in."""

    def test_blocks_an_edit_in_a_second_repo(self) -> None:
        """Block a short name added in another repo, then warn about it after the edit.

        The module lives only in the second repo's HEAD, so comparing with the first one's would
        find no old version and report its old short name as new.
        """
        second = make_temp_folder(self)
        make_repo(second, files={OTHER_PATH: DEMO_SOURCE})
        source = DEMO_SOURCE.replace(PLAIN_EXCEPT, SHORT_EXCEPT)
        result = self.run_write_at(source, second / OTHER_PATH)
        self.assertEqual(result.returncode, 2)
        self.assertIn(f"{OTHER_PATH}:8 short-name: e", result.stderr)
        write_file(second, OTHER_PATH, source)
        result = self.run_write_at(source, second / OTHER_PATH, "--when", "post")
        context = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn(f"{OTHER_PATH}:8 short-name: e", context)
        self.assertNotIn("short-name: r", context)

    def test_a_file_outside_any_config_passes(self) -> None:
        """Let a short name through in a file no config covers."""
        outside = make_temp_folder(self)
        (outside / ".git").mkdir()
        source = DEMO_SOURCE.replace(PLAIN_EXCEPT, SHORT_EXCEPT)
        self.assert_silent(self.run_write_at(source, outside / DEMO_PATH))

    def test_a_new_keep_only_warns_after_the_edit(self) -> None:
        """Report a new keep as a warning after the edit, since the edit itself was blocked."""
        source = DEMO_SOURCE.replace(PLAIN_EXCEPT, SHORT_EXCEPT + FAKE_KEEP)
        write_file(self.root, DEMO_PATH, source)
        result = self.run_write_at(source, self.root / DEMO_PATH, "--when", "post")
        context = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Code warnings", context)
        self.assertNotIn("stop the commit", context)
        self.assertIn("new-keep: short-name: e", context)


class CopilotGateTest(GateTestCase):
    """Check Copilot's deny JSON, its JSON-string arguments and its field names."""

    def test_denies_in_json(self) -> None:
        """Deny the short except name in JSON on stdout, in both of Copilot's forms."""
        result = self.run_edit(PLAIN_EXCEPT, SHORT_EXCEPT, "--tool", "copilot")
        output = json.loads(result.stdout)
        self.assertEqual(output["permissionDecision"], "deny")
        self.assertEqual(output["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_reads_tool_args_as_a_json_string(self) -> None:
        """Read Copilot's own `toolArgs` string with its `path`, `old_str` and `new_str` names."""
        arguments = {"path": str(self.root / DEMO_PATH), "old_str": PLAIN_EXCEPT,
                     "new_str": SHORT_EXCEPT}
        payload = {"toolName": "edit", "toolArgs": json.dumps(arguments)}
        result = self.run_gate(payload, "--tool", "copilot")
        self.assertIn("short-name: e", result.stdout)


class PatchGateTest(GateTestCase):
    """Check apply_patch edits, the way Codex and Copilot send them."""

    def test_blocks_a_short_name_in_a_patch(self) -> None:
        """Block a Codex patch that binds a one-letter name."""
        body = "@@ def parse_number(text: str) -> int:\n     try:\n-        return int(text)\n"
        body += "+        n = int(text)\n+        return n\n"
        payload = {"tool_name": "apply_patch", "tool_input": {"command": make_patch(body)}}
        result = self.run_gate(payload, "--tool", "codex")
        output = json.loads(result.stdout)
        self.assertEqual(output["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_a_hunk_that_does_not_apply_passes(self) -> None:
        """Let a patch through when its context isn't in the file."""
        body = "@@\n     not in the file\n-        return int(text)\n+        n = int(text)\n"
        payload = {"tool_name": "apply_patch", "tool_input": {"input": make_patch(body)}}
        self.assert_passes(self.run_gate(payload, "--tool", "codex"))


class WarningTest(GateTestCase):
    """Check warn rules: a warning after the edit, and a block in a done folder."""

    def setUp(self) -> None:
        """Commit a demo module that already has one long function, so the rule only warns."""
        super().setUp()
        write_file(self.root, DEMO_PATH, DEMO_SOURCE + make_long_function("count_up"))
        run_git(self.root, "commit", "-q", "-a", "--no-verify", "-m", "Add a long function.")
        self.grown = DEMO_SOURCE + make_long_function("count_up") + make_long_function("count_on")

    def test_a_grown_function_passes_with_a_warning_after_the_edit(self) -> None:
        """Let a second long function through, then warn about it in the PostToolUse reply."""
        self.assert_passes(self.run_write(self.grown))
        write_file(self.root, DEMO_PATH, self.grown)
        tool_input = {"file_path": str(self.root / DEMO_PATH), "content": self.grown}
        result = self.run_gate({"tool_name": "Write", "tool_input": tool_input}, "--when", "post")
        context = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Code warnings", context)
        self.assertIn("long-function", context)

    def test_a_done_folder_blocks_a_warning(self) -> None:
        """Block the same long function once the config lists the folder as done."""
        write_file(self.root, ".readability.toml", CONFIG.format(done='["app"]'))
        old = DEMO_SOURCE + make_long_function("count_up")
        result = self.run_edit(old, self.grown)
        self.assertEqual(result.returncode, 2)
        self.assertIn("long-function", result.stderr)

    def test_a_first_long_function_in_a_file_blocks(self) -> None:
        """Block a warn rule's first finding in a file that had none of it."""
        source = DEMO_SOURCE + make_long_function("count_up")
        result = self.run_write(source, "app/clean.py")
        self.assertEqual(result.returncode, 2)


class PreCommitTest(unittest.TestCase):
    """Run the commit check from a real git pre-commit hook in a temporary repo."""

    def setUp(self) -> None:
        """Make a repo with a config and turn on a pre-commit hook that runs the gate."""
        self.root = make_temp_folder(self)
        make_repo(self.root, files={"README.md": "A test repo.\n"})
        hook = self.root / ".git" / "hooks" / "pre-commit"
        hook.parent.mkdir(parents=True, exist_ok=True)
        script = PRE_COMMIT_HOOK.format(
            plugin=PLUGIN_ROOT, python=sys.executable, block=COMMIT_BLOCK_EXIT
        )
        hook.write_text(script, encoding="utf-8")
        hook.chmod(hook.stat().st_mode | stat.S_IEXEC)

    def commit_file(self, path: str, source: str) -> subprocess.CompletedProcess:
        """Stage a module with this source and try to commit it through the hook."""
        write_file(self.root, path, source)
        run_git(self.root, "add", path)
        return run_git(self.root, "commit", "-q", "-m", "Change the demo module.")

    def test_blocks_a_staged_short_name(self) -> None:
        """Stop the commit of a module with a one-letter name, and let the fixed one through."""
        result = self.commit_file(DEMO_PATH, DEMO_SOURCE.replace(PLAIN_EXCEPT, SHORT_EXCEPT))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("short-name: e", result.stderr)
        self.assertEqual(self.commit_file(DEMO_PATH, FIXED_SOURCE).returncode, 0)

    def test_blocks_a_staged_short_name_in_a_spaced_folder(self) -> None:
        """Stop a commit in a folder with a space in its name, and compare it with HEAD there."""
        self.assertEqual(self.commit_file(SPACED_PATH, FIXED_SOURCE).returncode, 0)
        result = self.commit_file(SPACED_PATH, FIXED_SOURCE.replace(PLAIN_EXCEPT, SHORT_EXCEPT))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"{SPACED_PATH}:8 short-name: e", result.stderr)

    def test_lets_a_new_keep_through(self) -> None:
        """Let a person commit a keep they typed themselves, which the edit hook would stop."""
        kept = f"{SHORT_EXCEPT}  # style: keep short-name - the owner wants it short"
        result = self.commit_file(DEMO_PATH, FIXED_SOURCE.replace(PLAIN_EXCEPT, kept))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("new-keep", result.stderr)

    def test_lets_a_new_keep_above_a_docstring_through(self) -> None:
        """Let a person commit a keep they typed above a docstring, the same as one on a line."""
        kept = FIXED_SOURCE.replace(PLAIN_DOCSTRING, DOCSTRING_KEEP + DASH_DOCSTRING)
        result = self.commit_file(DEMO_PATH, kept)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("new-keep", result.stderr)

    def test_turning_off_the_edit_gate_keeps_the_commit_check(self) -> None:
        """Still stop a bad commit when the config turns off only the edit gate."""
        config = CONFIG.format(done="[]") + "\n[gate]\nenabled = false\n"
        write_file(self.root, ".readability.toml", config)
        result = self.commit_file(DEMO_PATH, DEMO_SOURCE.replace(PLAIN_EXCEPT, SHORT_EXCEPT))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("short-name: e", result.stderr)

    def test_files_outside_the_folders_commit(self) -> None:
        """Let a short name through in a folder the config leaves out."""
        result = self.commit_file("notes/scratch.py", "e = 1\n")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_broken_config_lets_the_commit_through(self) -> None:
        """Let the commit through with one line when the config can't be read."""
        write_file(self.root, ".readability.toml", "[code\n")
        result = self.commit_file(DEMO_PATH, "e = 1\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("let this commit through", result.stderr)


class SubfolderConfigTest(unittest.TestCase):
    """Check a config that sits in a subfolder of the repo, as in a monorepo."""

    def test_commit_check_reads_paths_from_the_config_folder(self) -> None:
        """Judge only the files under the config's folder, compared with HEAD at the right path."""
        root = make_temp_folder(self)
        write_file(root, "service/.readability.toml", CONFIG.format(done="[]"))
        write_file(root, f"service/{DEMO_PATH}", DEMO_SOURCE)
        run_git(root, "init", "-q")
        run_git(root, "add", "-A")
        run_git(root, "commit", "-q", "--no-verify", "-m", "Add the service.")
        write_file(root, f"service/{DEMO_PATH}", DEMO_SOURCE.replace(PLAIN_EXCEPT, SHORT_EXCEPT))
        write_file(root, f"{DEMO_PATH}", "e = 1\n")
        run_git(root, "add", "-A")
        result = run_module({}, root / "service", "--when", "commit")
        self.assertEqual(result.returncode, COMMIT_BLOCK_EXIT, result.stderr)
        self.assertIn(f"{DEMO_PATH}:8 short-name: e", result.stderr)
        self.assertNotIn("short-name: r", result.stderr)
        self.assertEqual(result.stderr.count("short-name"), 1)


class NewKeepMatchTest(unittest.TestCase):
    """Check how new keeps are matched against the old version's findings."""

    def test_a_kept_copy_of_an_old_problem_is_new(self) -> None:
        """Count a kept second copy as new, since the open copy already uses up the old one."""
        old = [Finding("short-name", DEMO_PATH, "count_rows", "r", 3)]
        new = [*old, Finding("kept:short-name", DEMO_PATH, "count_rows", "r", 5)]
        self.assertEqual(len(find_new_findings(old, new).keeps), 1)

    def test_a_kept_long_function_that_grows_is_old(self) -> None:
        """Match a kept long function by its function alone, so growing it keeps the keep old."""
        old = [Finding("kept:long-function", DEMO_PATH, "count_up", "45 lines", 3)]
        new = [Finding("kept:long-function", DEMO_PATH, "count_up", "46 lines", 3)]
        self.assertEqual(find_new_findings(old, new).keeps, [])


class PatchSpliceTest(unittest.TestCase):
    """Check the patch splicer on its own."""

    def test_splices_under_the_hunk_header(self) -> None:
        """Splice a hunk under its @@ line, skipping an identical line earlier in the file."""
        source = "def first():\n    return 1\n\ndef second():\n    return 1\n"
        patch = "*** Begin Patch\n*** Update File: x.py\n@@ def second():\n-    return 1\n"
        patch += "+    return 2\n*** End Patch"
        patch_file = parse_patch(patch)[0]
        expected = "def first():\n    return 1\n\ndef second():\n    return 2\n"
        self.assertEqual(apply_hunks(source, patch_file.hunks), expected)

    def test_reads_add_and_move(self) -> None:
        """Read an added file's content and a moved file's new path."""
        patch = "*** Begin Patch\n*** Add File: new.py\n+one\n+two\n*** Update File: old.py\n"
        patch += "*** Move to: moved.py\n@@\n-one\n+uno\n*** End Patch"
        added, moved = parse_patch(patch)
        self.assertEqual(added.added_text(), "one\ntwo\n")
        self.assertEqual(moved.move_to, "moved.py")

    def test_a_missing_context_raises(self) -> None:
        """Raise PatchError when a hunk's lines aren't in the file."""
        patch_file = parse_patch("*** Begin Patch\n*** Update File: x.py\n@@\n-gone\n+here\n")[0]
        with self.assertRaises(PatchError):
            apply_hunks("something else\n", patch_file.hunks)


class ExitCodeTest(unittest.TestCase):
    """Check the commit block code a plain git hook listens for."""

    def test_commit_block_code_differs_from_a_crash(self) -> None:
        """Keep the commit block code apart from 1, which is what a crash exits with."""
        self.assertNotIn(COMMIT_BLOCK_EXIT, (0, 1, 2))
