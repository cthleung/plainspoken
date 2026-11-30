"""Check that the edit hooks stay silent outside configured repos and always fail open.

The plugin's hooks run before and after every edit in every repo on the account, so the important
case is the inert one: an edit in a repo with no `.readability.toml` has to exit 0 with nothing on
stdout or stderr, from the PreToolUse hook and the PostToolUse hook alike.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import types
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
GATE_SH = REPO_ROOT / "scripts" / "gate.sh"
GATE_HOOK = REPO_ROOT / "scripts" / "gate_hook.py"


def load_gate_hook() -> types.ModuleType:
    """Import scripts/gate_hook.py as a module, since scripts/ isn't a package."""
    spec = importlib.util.spec_from_file_location("plainspoken_gate_hook_under_test", GATE_HOOK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def make_payload(
    file_path: Path | str, cwd: Path | str | None = None, event: str = "PreToolUse"
) -> str:
    """Return the JSON Claude Code sends a hook around an Edit."""
    payload = {
        "session_id": "test",
        "hook_event_name": event,
        "tool_name": "Edit",
        "tool_input": {"file_path": str(file_path), "old_string": "a", "new_string": "b"},
    }
    if cwd is not None:
        payload["cwd"] = str(cwd)
    return json.dumps(payload)


def make_repo(root: Path) -> Path:
    """Make a folder that looks like a git checkout, without running git."""
    root.mkdir(parents=True, exist_ok=True)
    (root / ".git").mkdir(exist_ok=True)
    return root


def run_script(command: list[str], stdin_text: str, cwd: Path) -> subprocess.CompletedProcess:
    """Run a hook command the way Claude Code does, with the payload on stdin."""
    return subprocess.run(
        command, input=stdin_text.encode("utf-8"), capture_output=True, cwd=cwd, timeout=30
    )


def hook_commands() -> list[list[str]]:
    """Return the ways to run the hooks: straight through Python and through gate.sh, both events.

    The PostToolUse hook is the same launcher with `--when post` after it, as hooks.json runs it.
    """
    launchers = [[sys.executable, "-I", str(GATE_HOOK)]]
    if shutil.which("bash") and sys.platform != "win32":
        launchers.append(["bash", str(GATE_SH)])
    return [launcher + extra for launcher in launchers for extra in ([], ["--when", "post"])]


def name_command(command: list[str]) -> str:
    """Name a hook command for the test IDs, like "gate.sh-post"."""
    if command[-2:] == ["--when", "post"]:
        return f"{Path(command[-3]).name}-post"
    return f"{Path(command[-1]).name}-pre"


@pytest.fixture(params=hook_commands(), ids=name_command)
def hook_command(request):
    """Run each test through every way of starting the hooks, before and after an edit."""
    return request.param


def test_repo_without_config_is_silent(tmp_path, hook_command):
    repo = make_repo(tmp_path / "plain repo")
    target = repo / "src" / "module.py"
    target.parent.mkdir()
    target.write_text("x = 1\n", encoding="utf-8")
    result = run_script(hook_command, make_payload(target), cwd=tmp_path)
    assert (result.returncode, result.stdout, result.stderr) == (0, b"", b"")


def test_new_markdown_file_with_spaces_and_cwd_outside_the_repo_is_silent(tmp_path, hook_command):
    repo = make_repo(tmp_path / "My Book")
    target = repo / "Draft Chapters" / "chapter one (draft).md"
    elsewhere = tmp_path / "somewhere else"
    elsewhere.mkdir()
    result = run_script(hook_command, make_payload(target, cwd=elsewhere), cwd=elsewhere)
    assert (result.returncode, result.stdout, result.stderr) == (0, b"", b"")


@pytest.mark.parametrize(
    "stdin_text",
    [
        "",
        "not json at all",
        "[1, 2, 3]",
        json.dumps({"tool_input": "a string"}),
        json.dumps({"tool_input": {"file_path": 5}}),
        json.dumps({"tool_input": {"file_path": ""}}),
        json.dumps({"tool_name": "Edit"}),
    ],
    ids=["empty", "not-json", "list", "input-string", "path-number", "path-empty", "no-input"],
)
def test_malformed_payload_is_silent(tmp_path, hook_command, stdin_text):
    result = run_script(hook_command, stdin_text, cwd=tmp_path)
    assert (result.returncode, result.stdout, result.stderr) == (0, b"", b"")


def test_gate_turned_off_is_silent(tmp_path, hook_command):
    repo = make_repo(tmp_path / "repo")
    (repo / ".readability.toml").write_text("[gate]\nenabled = false\n", encoding="utf-8")
    result = run_script(hook_command, make_payload(repo / "a.py"), cwd=repo)
    assert (result.returncode, result.stdout, result.stderr) == (0, b"", b"")


def test_bad_config_lets_the_edit_through_with_one_line(tmp_path, hook_command):
    repo = make_repo(tmp_path / "repo")
    (repo / ".readability.toml").write_text("[gate\n", encoding="utf-8")
    result = run_script(hook_command, make_payload(repo / "a.py"), cwd=repo)
    assert result.returncode == 0
    assert result.stdout == b""
    assert len(result.stderr.decode("utf-8").strip().splitlines()) == 1
    assert b"isn't valid TOML" in result.stderr


@pytest.mark.parametrize("extra", [[], ["--when", "post"]], ids=["pre", "post"])
def test_inert_repo_never_imports_the_checker(tmp_path, extra):
    repo = make_repo(tmp_path / "repo")
    probe = (
        "import runpy, sys, io\n"
        f"sys.stdin = io.TextIOWrapper(io.BytesIO({make_payload(repo / 'a.py')!r}.encode()))\n"
        f"sys.argv = {[str(GATE_HOOK), *extra]!r}\n"
        "module = runpy.run_path(sys.argv[0])\n"
        "code = module['main']()\n"
        "loaded = sorted(name for name in sys.modules if name.startswith('plainspoken.'))\n"
        "print(code, loaded)\n"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-c", probe], capture_output=True, text=True, timeout=30
    )
    assert result.stderr == ""
    assert result.stdout.strip() == "0 ['plainspoken.config']"


UNKNOWN_KEY_CONFIG = '[code]\nfolders = ["src"]\nfolderz = ["lib"]\n'


def write_config(tmp_path: Path, text: str) -> Path:
    """Make a repo with the given `.readability.toml` and return the repo folder."""
    repo = make_repo(tmp_path / "repo")
    (repo / ".readability.toml").write_text(text, encoding="utf-8")
    return repo


@pytest.mark.parametrize(
    "config_text",
    [UNKNOWN_KEY_CONFIG, "[gate\n", '[prose]\nbanned_words = 5\n'],
    ids=["unknown-key", "broken-toml", "bad-value"],
)
def test_a_markdown_edit_in_a_configured_repo_is_silent(tmp_path, hook_command, config_text):
    """Never read the config for a file the gate doesn't check, so its problems print nothing."""
    repo = write_config(tmp_path, config_text)
    result = run_script(hook_command, make_payload(repo / "docs" / "guide.md"), cwd=repo)
    assert (result.returncode, result.stdout, result.stderr) == (0, b"", b"")


@pytest.mark.parametrize(
    "config_text",
    [
        '[gate]\nenabled = false\n[code]\nfolderz = ["lib"]\n',
        '[gate]\nenabled = false\n[prose]\nbanned_words = 5\n',
    ],
    ids=["unknown-key", "bad-value"],
)
def test_gate_turned_off_is_silent_even_when_the_rest_of_the_config_is_wrong(
    tmp_path, hook_command, config_text
):
    repo = write_config(tmp_path, config_text)
    result = run_script(hook_command, make_payload(repo / "src" / "a.py"), cwd=repo)
    assert (result.returncode, result.stdout, result.stderr) == (0, b"", b"")


def test_a_python_edit_with_the_gate_on_still_reports_an_unknown_key(tmp_path, monkeypatch, capsys):
    gate_hook = load_gate_hook()
    repo = write_config(tmp_path, UNKNOWN_KEY_CONFIG)
    calls = install_fake_gate(monkeypatch, lambda text, readability: 0)
    # The config module remembers which keys it already reported, so start this test clean.
    from plainspoken import config

    monkeypatch.setattr(config, "reported_unknown_keys", set())
    assert run_hook_in_process(monkeypatch, gate_hook, make_payload(repo / "src" / "a.py")) == 0
    assert [call[0] for call in calls] == ["check_hook"]
    assert "unknown key code.folderz" in capsys.readouterr().err


def test_a_link_named_like_markdown_that_points_at_python_is_checked(tmp_path, monkeypatch):
    """Follow links before the suffix test, as the code checker does, so the two agree."""
    gate_hook = load_gate_hook()
    repo = make_configured_repo(tmp_path)
    (repo / "src").mkdir()
    (repo / "src" / "real.py").write_text("x = 1\n", encoding="utf-8")
    try:
        (repo / "src" / "alias.md").symlink_to(repo / "src" / "real.py")
    except OSError:
        pytest.skip("this system can't make symbolic links")
    calls = install_fake_gate(monkeypatch, lambda text, readability: 0)
    run_hook_in_process(monkeypatch, gate_hook, make_payload(repo / "src" / "alias.md"))
    assert [call[0] for call in calls] == ["check_hook"]


@pytest.mark.parametrize("extra", [[], ["--when", "post"]], ids=["pre", "post"])
def test_a_markdown_edit_imports_nothing_from_plainspoken(tmp_path, extra):
    repo = write_config(tmp_path, UNKNOWN_KEY_CONFIG)
    probe = (
        "import runpy, sys, io\n"
        f"sys.stdin = io.TextIOWrapper(io.BytesIO({make_payload(repo / 'a.md')!r}.encode()))\n"
        f"sys.argv = {[str(GATE_HOOK), *extra]!r}\n"
        "module = runpy.run_path(sys.argv[0])\n"
        "code = module['main']()\n"
        "loaded = sorted(name for name in sys.modules if name.startswith('plainspoken'))\n"
        "print(code, loaded)\n"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-c", probe], capture_output=True, text=True, timeout=30
    )
    assert result.stderr == ""
    assert result.stdout.strip() == "0 []"


def test_relative_file_path_is_read_from_the_payload_cwd(tmp_path):
    gate_hook = load_gate_hook()
    repo = make_repo(tmp_path / "repo")
    edited = gate_hook.read_edited_path(make_payload("src/a.py", cwd=repo))
    assert edited == repo / "src" / "a.py"


def install_fake_gate(monkeypatch, check_hook) -> list:
    """Put a stand-in `plainspoken.codecheck.gate` module in place and record its calls.

    Both hook functions record which one ran, so a test can tell the events apart.
    """
    calls = []

    def record(name):
        def record_and_check(text, readability):
            calls.append((name, text, readability))
            return check_hook(text, readability)

        return record_and_check

    package = types.ModuleType("plainspoken.codecheck")
    gate = types.ModuleType("plainspoken.codecheck.gate")
    gate.check_hook = record("check_hook")
    gate.check_after_hook = record("check_after_hook")
    package.gate = gate
    monkeypatch.setitem(sys.modules, "plainspoken.codecheck", package)
    monkeypatch.setitem(sys.modules, "plainspoken.codecheck.gate", gate)
    return calls


def make_configured_repo(tmp_path: Path) -> Path:
    """Make a repo whose config turns the gate on for its `src` folder."""
    repo = make_repo(tmp_path / "repo")
    (repo / ".readability.toml").write_text('[code]\nfolders = ["src"]\n', encoding="utf-8")
    return repo


def run_hook_in_process(monkeypatch, gate_hook, stdin_text: str, *arguments: str) -> int:
    """Call the hook's main with the payload on a fake stdin, the way Claude Code feeds it."""
    fake_stdin = types.SimpleNamespace(buffer=types.SimpleNamespace(read=stdin_text.encode))
    monkeypatch.setattr(sys, "stdin", fake_stdin)
    return gate_hook.main(list(arguments))


def test_configured_repo_hands_the_payload_to_check_hook(tmp_path, monkeypatch):
    gate_hook = load_gate_hook()
    repo = make_configured_repo(tmp_path)
    calls = install_fake_gate(monkeypatch, lambda text, readability: 2)
    payload = make_payload(repo / "src" / "a.py")
    assert run_hook_in_process(monkeypatch, gate_hook, payload) == 2
    [(name, text, readability)] = calls
    assert name == "check_hook"
    assert text == payload
    assert readability.code.folders == ("src",)
    assert readability.root == repo.resolve()


@pytest.mark.parametrize("arguments", [["--when", "post"], ["--when=post"]])
def test_post_hands_the_payload_to_check_after_hook_and_never_blocks(
    tmp_path, monkeypatch, arguments
):
    gate_hook = load_gate_hook()
    repo = make_configured_repo(tmp_path)
    calls = install_fake_gate(monkeypatch, lambda text, readability: 2)
    payload = make_payload(repo / "src" / "a.py", event="PostToolUse")
    assert run_hook_in_process(monkeypatch, gate_hook, payload, *arguments) == 0
    [(name, text, readability)] = calls
    assert (name, text) == ("check_after_hook", payload)
    assert readability.root == repo.resolve()


@pytest.mark.parametrize("arguments", [[], ["--when"], ["--when", "commit"], ["--bogus"]])
def test_anything_but_when_post_is_the_check_before_the_edit(tmp_path, monkeypatch, arguments):
    gate_hook = load_gate_hook()
    repo = make_configured_repo(tmp_path)
    calls = install_fake_gate(monkeypatch, lambda text, readability: 0)
    run_hook_in_process(monkeypatch, gate_hook, make_payload(repo / "src" / "a.py"), *arguments)
    assert [call[0] for call in calls] == ["check_hook"]


@pytest.mark.parametrize("returned", [0, 1, 3, None, "2"])
def test_only_exit_two_blocks(tmp_path, monkeypatch, returned):
    gate_hook = load_gate_hook()
    repo = make_configured_repo(tmp_path)
    install_fake_gate(monkeypatch, lambda text, readability: returned)
    assert run_hook_in_process(monkeypatch, gate_hook, make_payload(repo / "src" / "a.py")) == 0


@pytest.mark.parametrize("arguments", [[], ["--when", "post"]], ids=["pre", "post"])
def test_a_crashing_checker_fails_open_with_one_line(tmp_path, monkeypatch, capsys, arguments):
    gate_hook = load_gate_hook()
    repo = make_configured_repo(tmp_path)

    def crash(text, readability):
        raise RuntimeError("boom")

    install_fake_gate(monkeypatch, crash)
    payload = make_payload(repo / "src" / "a.py")
    assert run_hook_in_process(monkeypatch, gate_hook, payload, *arguments) == 0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "boom" in captured.err
    assert len(captured.err.strip().splitlines()) == 1


def run_git(folder: Path, *arguments: str) -> None:
    """Run one git command in a test repo, with a made-up author so commits work anywhere."""
    environment = {
        **os.environ, "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.invalid",
        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
    }
    subprocess.run(["git", *arguments], cwd=folder, env=environment, check=True,
                   capture_output=True)


POST_COMMANDS = [command for command in hook_commands() if command[-2:] == ["--when", "post"]]


@pytest.mark.skipif(shutil.which("git") is None, reason="git isn't installed")
@pytest.mark.parametrize("hook_command", POST_COMMANDS, ids=name_command)
def test_post_hook_reports_an_edit_already_on_disk(tmp_path, hook_command):
    """Warn about a problem the edit left in the file, which is what PostToolUse sees."""
    repo = make_repo(tmp_path / "repo")
    (repo / ".readability.toml").write_text('[code]\nfolders = ["src"]\n', encoding="utf-8")
    module = repo / "src" / "rows.py"
    module.parent.mkdir()
    module.write_text('"""Count rows."""\n', encoding="utf-8")
    run_git(repo, "init", "-q")
    run_git(repo, "add", "-A")
    run_git(repo, "commit", "-q", "--no-verify", "-m", "Add rows.")
    old_text = '"""Count rows."""\n'
    new_text = old_text + "\n\ndef count(r):\n    \"\"\"Count them.\"\"\"\n    return len(r)\n"
    module.write_text(new_text, encoding="utf-8")
    payload = {
        "session_id": "test", "hook_event_name": "PostToolUse", "tool_name": "Edit",
        "cwd": str(repo),
        "tool_input": {"file_path": str(module), "old_string": old_text, "new_string": new_text},
    }
    result = run_script(hook_command, json.dumps(payload), cwd=repo)
    assert (result.returncode, result.stderr) == (0, b"")
    context = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
    assert "short-name" in context and "src/rows.py" in context


def test_hooks_json_runs_gate_sh_around_edits_and_nothing_at_session_start():
    hooks = json.loads((REPO_ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    # A session start hook would print into every session on the account, so there must be none.
    assert "SessionStart" not in hooks
    assert sorted(hooks) == ["PostToolUse", "PreToolUse"]
    [before] = hooks["PreToolUse"]
    [after] = hooks["PostToolUse"]
    for entry in (before, after):
        assert entry["matcher"] == "Edit|Write|MultiEdit"
    [before_command] = before["hooks"]
    [after_command] = after["hooks"]
    # bash runs the script, so a CRLF checkout's shebang line can't stop it with exit 126.
    assert before_command["command"] == 'bash "${CLAUDE_PLUGIN_ROOT}/scripts/gate.sh"'
    assert after_command["command"] == 'bash "${CLAUDE_PLUGIN_ROOT}/scripts/gate.sh" --when post'


needs_bash = pytest.mark.skipif(
    shutil.which("bash") is None or sys.platform == "win32", reason="needs bash outside Windows"
)
BLOCKED_SOURCE = '"""Count rows."""\n\n\ndef count(r):\n    """Count them."""\n    return len(r)\n'


def copy_plugin(folder: Path, line_ending: str = "\n") -> Path:
    """Copy the hook's files into a plugin folder, with gate.sh's lines ending as asked."""
    scripts = folder / "scripts"
    scripts.mkdir(parents=True)
    text = GATE_SH.read_text(encoding="utf-8").replace("\n", line_ending)
    (scripts / "gate.sh").write_bytes(text.encode("utf-8"))
    shutil.copy2(GATE_HOOK, scripts / "gate_hook.py")
    shutil.copytree(
        REPO_ROOT / "plainspoken", folder / "plainspoken",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    return folder


def run_hooks_json_command(plugin: Path, event: str, stdin_text: str, cwd: Path, **env: str):
    """Run the command hooks.json gives an event the way a shell would, from a plugin copy."""
    hooks = json.loads((REPO_ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    command = hooks[event][0]["hooks"][0]["command"]
    environment = {**os.environ, "CLAUDE_PLUGIN_ROOT": str(plugin), **env}
    return subprocess.run(
        ["bash", "-c", command], input=stdin_text.encode("utf-8"), capture_output=True, cwd=cwd,
        env=environment, timeout=30,
    )


def make_blocking_edit(root: Path) -> str:
    """Make a repo whose gate blocks a short name, and return an edit that adds one."""
    repo = make_repo(root)
    (repo / ".readability.toml").write_text('[code]\nfolders = ["app"]\n', encoding="utf-8")
    (repo / "app").mkdir()
    payload = {
        "tool_name": "Write",
        "cwd": str(repo),
        "tool_input": {"file_path": str(repo / "app" / "rows.py"), "content": BLOCKED_SOURCE},
    }
    return json.dumps(payload)


@needs_bash
@pytest.mark.parametrize("line_ending", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_the_hooks_json_command_works_with_either_line_ending(tmp_path, line_ending):
    """Run gate.sh the way hooks.json does, so a Windows checkout with CRLF lines still works."""
    plugin = copy_plugin(tmp_path / "plugin", line_ending)
    inert = make_repo(tmp_path / "plain repo")
    result = run_hooks_json_command(
        plugin, "PreToolUse", make_payload(inert / "a.py"), cwd=inert
    )
    assert (result.returncode, result.stdout, result.stderr) == (0, b"", b"")
    payload = make_blocking_edit(tmp_path / "repo")
    result = run_hooks_json_command(plugin, "PreToolUse", payload, cwd=tmp_path / "repo")
    assert result.returncode == 2, result.stderr
    assert b"short-name: r" in result.stderr


def test_gitattributes_keeps_every_launcher_on_lf():
    """Pin every shell script to LF, since bash reads a carriage return as part of each command."""
    if shutil.which("git") is None:
        pytest.skip("needs git")
    scripts = sorted(path for path in (REPO_ROOT / "scripts").iterdir() if path.suffix == ".sh")
    assert scripts
    for script in scripts:
        relative = script.relative_to(REPO_ROOT).as_posix()
        completed = subprocess.run(
            ["git", "check-attr", "eol", "--", relative], cwd=REPO_ROOT, capture_output=True,
            text=True, check=True,
        )
        assert completed.stdout.strip() == f"{relative}: eol: lf"


@needs_bash
def test_a_missing_gate_hook_lets_the_edit_through_silently(tmp_path):
    """Exit 0 when gate_hook.py is missing, since Python's own exit 2 would block the edit."""
    (tmp_path / "scripts").mkdir()
    shutil.copy2(GATE_SH, tmp_path / "scripts" / "gate.sh")
    payload = make_blocking_edit(tmp_path / "repo")
    result = run_script(["bash", str(tmp_path / "scripts" / "gate.sh")], payload, cwd=tmp_path)
    assert (result.returncode, result.stdout, result.stderr) == (0, b"", b"")


@needs_bash
@pytest.mark.parametrize("entry", ["", ".", "tools"], ids=["empty", "dot", "relative"])
def test_a_python3_in_a_relative_path_entry_never_runs(tmp_path, entry):
    """Skip PATH entries that point into the working folder, where a repo could plant python3."""
    repo = make_repo(tmp_path / "repo")
    planted_folder = repo / (entry or ".")
    planted_folder.mkdir(exist_ok=True)
    planted = planted_folder / "python3"
    planted.write_text(f"#!/bin/sh\ntouch '{repo}/planted-python-ran'\nexit 0\n", "utf-8")
    planted.chmod(0o755)
    path = f"{entry}:{os.environ['PATH']}" if entry else f":{os.environ['PATH']}"
    result = subprocess.run(
        ["bash", str(GATE_SH)], input=make_payload(repo / "a.py").encode("utf-8"),
        capture_output=True, cwd=repo, env={**os.environ, "PATH": path}, timeout=30,
    )
    assert not (repo / "planted-python-ran").exists()
    assert (result.returncode, result.stdout, result.stderr) == (0, b"", b"")


@needs_bash
def test_a_path_with_only_relative_entries_runs_nothing(tmp_path):
    """Exit 0 when no PATH entry is absolute, because an empty PATH means the working folder."""
    repo = make_repo(tmp_path / "repo")
    planted = repo / "python3"
    planted.write_text(f"#!/bin/sh\ntouch '{repo}/planted-python-ran'\nexit 0\n", "utf-8")
    planted.chmod(0o755)
    result = subprocess.run(
        ["/bin/bash", str(GATE_SH)], input=make_payload(repo / "a.py").encode("utf-8"),
        capture_output=True, cwd=repo, env={**os.environ, "PATH": "."}, timeout=30,
    )
    assert not (repo / "planted-python-ran").exists()
    assert (result.returncode, result.stdout, result.stderr) == (0, b"", b"")
