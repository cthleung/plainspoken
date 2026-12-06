"""Run ruff with the repo's settings and hand its problems back as code findings.

Ruff covers the hygiene rules the custom scanner doesn't (unused imports, bare excepts, line length
and the pydocstyle checks). Ruff is optional, so a scan without it skips these rules and says so in
one line instead of failing.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import sysconfig
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from plainspoken.codecheck.parsing import Finding, ParsedFile, parse_file, to_repo_path
from plainspoken.codecheck.rules import RUFF_CODES, RUFF_LABELS
from plainspoken.codecheck.repo_settings import CodeSettings

MISSING_NOTE = "ruff isn't installed, so the ruff rules were skipped"
# Ruff reports a file it can't parse under this code, and the custom scanner already fails on it.
SYNTAX_CODE = "invalid-syntax"
BASE_ARGUMENTS = ["check", "--output-format", "json", "--no-fix", "--no-cache"]
# The line-too-long rule says 100 characters, and ruff's own default is 88, so a repo that never
# set a line length gets the rule's number instead of ruff's.
DEFAULT_LINE_LENGTH = "100"
RUFF_CONFIG_FILES = ("ruff.toml", ".ruff.toml")


@dataclass
class RuffReport:
    """Hold ruff's findings, and a note saying why there are none when ruff couldn't run."""

    findings: list[Finding] = field(default_factory=list)
    missing_note: str = ""


def find_ruff() -> list[str] | None:
    """Return the command that starts ruff, or None when ruff isn't installed.

    Ruff runs as its own program, never as `python -m ruff`, because that form would import a
    ruff.py from the scanned repo's root before the real one. The folder of the running Python
    comes first, since a venv's python often runs without its bin folder on PATH, and a PATH-only
    lookup would drop ruff from the scan without a word.
    """
    for folder in (Path(sys.executable).parent, Path(sysconfig.get_path("scripts"))):
        program = find_program(folder, "ruff")
        if program:
            return [program]
    on_path = find_on_path("ruff")
    return [on_path] if on_path else None


def find_program(folder: Path, name: str) -> str | None:
    """Return the program called `name` in a folder, with Windows' .exe added there, or None."""
    for file_name in (name, f"{name}.exe") if sys.platform == "win32" else (name,):
        candidate = folder / file_name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def find_on_path(name: str) -> str | None:
    """Return the first program called `name` in an absolute PATH folder, or None.

    An empty, "." or other relative entry points into whatever folder the scan runs from, which
    is the scanned repo, so those entries are left out. The lookup is done by hand because
    `shutil.which` on Windows tries the working folder first.
    """
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if not entry or not Path(entry).is_absolute():
            continue
        program = find_program(Path(entry), name)
        if program:
            return program
    return None


def has_ruff_config(root: Path) -> bool:
    """Say whether the repo root has a ruff config of its own, in a ruff file or pyproject.toml."""
    if any((root / name).is_file() for name in RUFF_CONFIG_FILES):
        return True
    try:
        pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return False
    return "ruff" in pyproject.get("tool", {})


def build_arguments(root: Path) -> list[str]:
    """Return the ruff check arguments that select exactly the rules the rule table maps."""
    arguments = [*BASE_ARGUMENTS, "--select", ",".join(RUFF_CODES)]
    if not has_ruff_config(root):
        arguments += ["--line-length", DEFAULT_LINE_LENGTH]
    return arguments


def run_ruff(
    arguments: list[str], root: Path, stdin_text: str | None = None
) -> list[dict] | None:
    """Run ruff check from the repo root and return its JSON entries, or None without ruff."""
    command = find_ruff()
    if command is None:
        return None
    completed = subprocess.run(
        [*command, *build_arguments(root), *arguments],
        cwd=root,
        input=stdin_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if completed.returncode not in (0, 1):
        raise RuntimeError(f"ruff failed with code {completed.returncode}: {completed.stderr}")
    return json.loads(completed.stdout or "[]")


def to_findings(
    entries: list[dict], sources: dict[str, str], settings: CodeSettings
) -> list[Finding]:
    """Turn ruff's JSON entries into findings, working out each one's scope from the source."""
    parsed_files = {}
    findings = []
    for entry in entries:
        code = entry.get("code")
        if code is None or code == SYNTAX_CODE or code not in RUFF_LABELS:
            continue
        path = to_repo_path(Path(entry["filename"]), settings.root)
        if path not in parsed_files:
            source = read_source(sources, path, settings.root)
            parsed_files[path] = parse_file(source, path, settings)
        line = entry["location"]["row"]
        detail = f"{code} {entry['message']}"
        findings.append(parsed_files[path].make_finding(RUFF_LABELS[code], line, detail))
    return findings


def read_source(sources: dict[str, str], path: str, root: Path) -> str:
    """Return a file's source from the ones already read, or read it from disk."""
    if path in sources:
        return sources[path]
    return (root / path).read_text(encoding="utf-8")


def check_paths(
    paths: list[str], settings: CodeSettings, sources: dict[str, str] | None = None
) -> RuffReport:
    """Run ruff over root-relative paths and return what it found."""
    if not paths:
        return RuffReport()
    entries = run_ruff(paths, settings.root)
    if entries is None:
        return RuffReport(missing_note=MISSING_NOTE)
    return RuffReport(to_findings(entries, sources or {}, settings))


def check_parsed(parsed: ParsedFile) -> RuffReport:
    """Run ruff over a file held in memory, as if it were saved at its root-relative path."""
    root = parsed.settings.root
    entries = run_ruff(["--stdin-filename", parsed.path, "-"], root, stdin_text=parsed.source)
    if entries is None:
        return RuffReport(missing_note=MISSING_NOTE)
    return RuffReport(to_findings(entries, {parsed.path: parsed.source}, parsed.settings))
