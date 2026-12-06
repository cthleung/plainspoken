"""Run plainspoken's edit gate around each Claude Code edit, and stay silent in other repos.

The plugin is installed for the whole account, so this script runs before and after every Edit,
Write and MultiEdit in every repo. The gate only checks Python, so an edit to any other kind of
file gets exit 0 and no output before this script even looks for a config. For a Python file it
looks for a `.readability.toml` above the edited file before it imports any checker, and a repo
without one gets the same silence. So does a payload it can't read, because it can't tell which
repo the edit is in.

When the config says `[gate] enabled = false`, the script stops there too, before the full config
is read. That full read is the step that warns about a bad value or an unknown key, so a repo with
the gate turned off only hears from it when the file won't parse as TOML at all.

In a repo with the gate on, the script hands the hook's JSON to the code checker through one of
two calls:

    plainspoken.codecheck.gate.check_hook(text: str, readability: ReadabilityConfig) -> int
    plainspoken.codecheck.gate.check_after_hook(text: str, readability: ReadabilityConfig) -> int

`text` is the hook's raw stdin, and `readability` is the repo's loaded config. Before an edit,
`check_hook` returns 0 to let it through or 2 to block it, and writes its own block message to
stderr. After an edit (`--when post` on the command line), `check_after_hook` prints any warnings
as JSON on stdout for Claude to read. The hook then always exits 0, since the edit has already
happened. Neither function calls `sys.exit`, and any return value other than 2 counts as 0.

Every error lets the edit through, because a crashing hook would stop good edits in every repo on
the account.
"""
from __future__ import annotations

import json
import sys
import tomllib
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent

ALLOW = 0
# Claude Code reads exit 2 from a PreToolUse hook as "block this tool call" and shows stderr.
BLOCK = 2
PRE = "pre"
POST = "post"
WHEN_FLAG = "--when"
# The code checker only reads Python files, the same test `plainspoken.codecheck.edits` makes.
PYTHON_SUFFIX = ".py"


def read_when(arguments: list[str]) -> str:
    """Return "post" when the command line says `--when post`, and "pre" for anything else.

    The arguments are read by hand, because argparse exits with code 2 on a bad one, and Claude
    Code would read that as a block.
    """
    for position, argument in enumerate(arguments):
        if argument == f"{WHEN_FLAG}={POST}":
            return POST
        if argument == WHEN_FLAG and arguments[position + 1 : position + 2] == [POST]:
            return POST
    return PRE


def read_edited_path(text: str) -> Path | None:
    """Return the absolute path of the file an edit touches, or None when the JSON has none.

    Claude Code sends `tool_input.file_path` for Edit, Write and MultiEdit. A relative path is
    read from the payload's `cwd`, since that's the folder the session was working in.
    """
    try:
        payload = json.loads(text)
    except ValueError:
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("tool_input"), dict):
        return None
    file_path = payload["tool_input"].get("file_path")
    if not isinstance(file_path, str) or not file_path.strip():
        return None
    path = Path(file_path)
    if path.is_absolute():
        return path
    cwd = payload.get("cwd")
    base = Path(cwd) if isinstance(cwd, str) and cwd else Path.cwd()
    return base / path


def is_python_edit(edited: Path) -> bool:
    """Say whether the edited file is Python, following links first as the code checker does."""
    return edited.resolve().suffix == PYTHON_SUFFIX


def find_repo_config(edited: Path) -> Path | None:
    """Return the `.readability.toml` that covers the edited file, or None for an inert repo."""
    # Python runs this script with -I, which leaves the plugin's own folder off the import path.
    if str(PLUGIN_ROOT) not in sys.path:
        sys.path.insert(0, str(PLUGIN_ROOT))
    from plainspoken.config import find_config

    return find_config(edited)


def is_gate_turned_off(config_path: Path) -> bool:
    """Say whether the config sets `[gate] enabled = false`, reading only that one key.

    This runs before the full read, which checks every table and prints a line for each unknown
    key. A file that won't read or parse gives False, so the full read can name the problem.
    """
    try:
        tables = tomllib.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return False
    gate_table = tables.get("gate")
    return isinstance(gate_table, dict) and gate_table.get("enabled") is False


def check_with_config(text: str, config_path: Path, when: str = PRE) -> int:
    """Load the repo's config and run the code checker, returning 0 or 2.

    Only the check before an edit can return 2, since after the edit there's nothing to stop.
    """
    from plainspoken.config import ConfigError, read_config

    try:
        readability = read_config(config_path)
    except ConfigError as error:
        print(f"{error} (the edit gate let this edit through)", file=sys.stderr)
        return ALLOW
    if not readability.gate.enabled:
        return ALLOW
    # The checker loads only here, so repos without a config never pay for importing it.
    from plainspoken.codecheck import gate

    if when == POST:
        gate.check_after_hook(text, readability)
        return ALLOW
    exit_code = gate.check_hook(text, readability)
    return BLOCK if exit_code == BLOCK else ALLOW


def main(arguments: list[str] | None = None) -> int:
    """Read the hook's JSON from stdin and return the exit code Claude Code expects."""
    # Any error before a config turns up stays silent, since the edit may be in a repo that never
    # asked for plainspoken and a stray line there would be noise.
    try:
        when = read_when(sys.argv[1:] if arguments is None else arguments)
        # Windows reads stdin in its local code page, and the hook's JSON is always UTF-8.
        text = sys.stdin.buffer.read().decode("utf-8", errors="replace")
        edited = read_edited_path(text)
        # The cheap checks come first, so a Markdown edit never even reads a config.
        if edited is None or not is_python_edit(edited):
            return ALLOW
        config_path = find_repo_config(edited)
        if config_path is None or is_gate_turned_off(config_path):
            return ALLOW
    except Exception:
        return ALLOW
    # This repo asked for the gate, so an error here gets one line, and the edit still goes through.
    try:
        return check_with_config(text, config_path, when)
    except Exception as error:
        print(f"plainspoken: the edit gate failed and let this edit through: {error!r}",
              file=sys.stderr)
        return ALLOW


if __name__ == "__main__":
    sys.exit(main())
