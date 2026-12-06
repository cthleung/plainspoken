"""Lint docs, docstrings, comments and PR bodies with the Plainspoken Vale rules.

Run `plainspoken-prose FILE...` to lint those files, `plainspoken-prose --stdin` to lint text
piped in (a PR body, say), or `plainspoken-prose` with no arguments to lint every file the repo's
`.readability.toml` lists under `[prose]`, plus the Python files in its `[code]` folders. Named
files inside a repo with a config go through the same filter, so excluded folders stay out.
It prints one line per finding and a tally, and exits 1 when a finding is an error, so CI can
fail on it. A named file the config leaves out is skipped with a count on stderr, so a check that
never ran doesn't look clean. With `--configured-only`, a file no config covers is skipped
without a word, which keeps a pre-commit hook silent in a repo that never opted in.

The runner writes its own Vale settings into a temporary folder for each run, pointing Vale at
the rules that ship with the plugin, so the results are the same in every repo whatever `.vale.ini`
it has. A repo's `[prose] banned_words` become one more error-level rule in that folder. Vale is
an optional tool: when it isn't installed, the runner prints one line and exits 0.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path

from plainspoken.config import (
    SKIPPED_FOLDERS,
    ConfigError,
    ReadabilityConfig,
    load_config,
    relative_posix,
)
from plainspoken.resources import find_styles_dir

STYLE_NAME = "Plainspoken"
# The rules sit in the checkout's styles/ folder, or under plainspoken/shipped/ in a wheel.
STYLES_DIR = find_styles_dir()
# Vale gets the file names on its command line, so a long list goes in batches that stay well
# under the command line limit on every system.
FILES_PER_RUN = 200
VALE_TIMEOUT_SECONDS = 300
MISSING_GRAMMAR_CODE = "W101"
# The style that holds a repo's own banned words, written fresh into the temporary folder.
REPO_STYLE = "PlainspokenRepo"
REPO_RULE = "BannedWords"
GRAMMARS_FOLDER = Path("config") / "grammars"
REPO_RULE_MESSAGE = "'%s' is banned in this repo, so name the real thing instead."
# The same scope as the shipped banned-word rule, so a repo's words are checked in the same places.
REPO_RULE_SCOPE = "~heading & ~table.header & ~table.cell"


@dataclass(frozen=True)
class ValeFinding:
    """Hold one alert from Vale: where it is, how serious it is, which rule and what it matched."""

    path: str
    line: int
    column: int
    level: str
    rule: str
    message: str
    matched: str


@dataclass(frozen=True)
class ValeRun:
    """Hold what one lint run found, plus any one-line notes worth showing the person."""

    findings: tuple[ValeFinding, ...]
    notes: tuple[str, ...] = ()


class ValeError(RuntimeError):
    """Say that Vale is installed but a run failed, for example on a rule that won't load."""


@dataclass(frozen=True)
class ValeSetup:
    """Hold the `vale` program to run and the extra words the repo bans, which every run needs."""

    program: str
    banned_words: tuple[str, ...] = ()


class NothingToLint(Exception):
    """Say in one line why a bare run has no files to lint, which is the message."""


@dataclass
class NamedFiles:
    """Sort the files named on the command line by what their repo's config says about them.

    The files to lint are grouped by their repo's banned words, since each group needs its own
    rule. `left_out` counts the files a config covers but leaves out of the lint, and
    `unconfigured` counts the files skipped because no config covers them.
    """

    by_banned_words: dict[tuple[str, ...], list[Path]] = field(default_factory=dict)
    left_out: int = 0
    unconfigured: int = 0

    @property
    def kept(self) -> list[Path]:
        """Return every file to lint, in the order they were named."""
        return [path for paths in self.by_banned_words.values() for path in paths]

    def add(self, path: Path, banned_words: tuple[str, ...]) -> None:
        """Put a file to lint into the group for its repo's banned words."""
        self.by_banned_words.setdefault(banned_words, []).append(path)


def find_vale() -> str | None:
    """Return the path to the `vale` program, or None when it isn't installed."""
    return shutil.which("vale")


def build_vale_settings(styles_dir: Path = STYLES_DIR, extra_styles: tuple[str, ...] = ()) -> str:
    """Return the text of a `.vale.ini` that turns on the Plainspoken rules for `.md` and `.py`."""
    # Vale reads the ini format with forward slashes on every system, including Windows.
    styles_path = styles_dir.resolve().as_posix()
    styles = ", ".join((STYLE_NAME, *extra_styles))
    return (
        f"StylesPath = {styles_path}\n"
        "MinAlertLevel = suggestion\n"
        "# Listing the grammar lets `vale sync` download it for reading Python docstrings.\n"
        "Grammars = python\n"
        "\n"
        "[*.{md,py}]\n"
        f"BasedOnStyles = {styles}\n"
    )


def build_banned_words_rule(banned_words: tuple[str, ...]) -> str:
    """Return a Vale rule that reports each of a repo's banned words as an error.

    Each word or phrase is matched literally as a whole word in any case, with any run of spaces
    allowed between the words of a phrase. JSON is valid YAML, so the rule is written without a
    YAML library.
    """
    tokens = []
    for word in banned_words:
        literal = r"\s+".join(re.escape(part) for part in word.split())
        tokens.append(rf"(?<!\w)(?:{literal})(?!\w)")
    rule = {
        "extends": "existence",
        "message": REPO_RULE_MESSAGE,
        "level": "error",
        "ignorecase": True,
        "nonword": True,
        "scope": REPO_RULE_SCOPE,
        "tokens": tokens,
    }
    return json.dumps(rule, indent=2) + "\n"


def link_or_copy(source: str, destination: str) -> str:
    """Hard-link a file into place, or copy it when the two folders can't share a link."""
    try:
        os.link(source, destination)
    except OSError:
        shutil.copy2(source, destination)
    return destination


def write_repo_styles(styles_dir: Path, banned_words: tuple[str, ...]) -> None:
    """Fill a fresh StylesPath with the shipped rules, the Python grammar and the repo's rule.

    Vale reads every style from one folder, so the shipped rules are copied in next to the repo's
    banned words. The grammar is linked when it can be, because it's a large file.
    """
    shutil.copytree(STYLES_DIR / STYLE_NAME, styles_dir / STYLE_NAME)
    grammars = STYLES_DIR / GRAMMARS_FOLDER
    if grammars.is_dir():
        shutil.copytree(grammars, styles_dir / GRAMMARS_FOLDER, copy_function=link_or_copy)
    repo_style = styles_dir / REPO_STYLE
    repo_style.mkdir()
    rule_text = build_banned_words_rule(banned_words)
    (repo_style / f"{REPO_RULE}.yml").write_text(rule_text, encoding="utf-8")


@contextmanager
def write_settings(banned_words: tuple[str, ...] = ()) -> Iterator[Path]:
    """Write a temporary `.vale.ini` for one run, give its path, and delete it afterwards.

    Without banned words it points Vale straight at the shipped rules. With them, the temporary
    folder gets its own StylesPath that adds the repo's rule.
    """
    with tempfile.TemporaryDirectory(prefix="plainspoken-vale-") as folder:
        styles_dir = STYLES_DIR
        extra_styles: tuple[str, ...] = ()
        if banned_words:
            styles_dir = Path(folder) / "styles"
            write_repo_styles(styles_dir, banned_words)
            extra_styles = (REPO_STYLE,)
        settings_path = Path(folder) / ".vale.ini"
        settings_path.write_text(build_vale_settings(styles_dir, extra_styles), encoding="utf-8")
        yield settings_path


def read_findings(vale_output: str, path_labels: dict[str, str]) -> list[ValeFinding]:
    """Turn Vale's JSON output into findings, naming each file the way the caller passed it in."""
    try:
        alerts_by_file = json.loads(vale_output or "{}")
    except json.JSONDecodeError as error:
        raise ValeError(f"Vale printed something that isn't JSON: {error}") from error
    findings = []
    for vale_path, alerts in alerts_by_file.items():
        label = path_labels.get(vale_path, vale_path)
        for alert in alerts:
            findings.append(
                ValeFinding(
                    path=label,
                    line=int(alert.get("Line", 0)),
                    column=int(alert.get("Span", [0])[0]),
                    level=str(alert.get("Severity", "")),
                    rule=str(alert.get("Check", "")),
                    message=str(alert.get("Message", "")),
                    matched=str(alert.get("Match", "")),
                )
            )
    return sorted(findings, key=lambda finding: (finding.path, finding.line, finding.column))


def run_vale_once(
    setup: ValeSetup, arguments: list[str], stdin_text: str | None = None
) -> tuple[str, str]:
    """Run Vale once with the Plainspoken settings and return its output and its error text."""
    with write_settings(setup.banned_words) as settings_path:
        command = [
            setup.program, f"--config={settings_path}", "--no-global", "--output=JSON", "--no-exit",
        ]
        try:
            completed = subprocess.run(
                command + arguments,
                input=stdin_text,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=VALE_TIMEOUT_SECONDS,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise ValeError(f"Vale didn't finish: {error}") from error
    # --no-exit makes Vale exit 0 on findings, so any other exit code means the run itself failed.
    if completed.returncode != 0:
        reason = read_vale_error(completed.stderr) or read_vale_error(completed.stdout)
        raise ValeError(f"Vale exited with {completed.returncode}: {reason or 'no error text'}")
    return completed.stdout, completed.stderr


def read_vale_error(error_text: str) -> str:
    """Return the reason from Vale's error output, which is JSON with `--output=JSON`."""
    text = error_text.strip()
    if not text:
        return ""
    try:
        error = json.loads(text)
    except json.JSONDecodeError:
        return text.splitlines()[-1]
    if isinstance(error, dict) and error.get("Text"):
        return f"{error.get('Code', '')} {error['Text']}".strip()
    return text.splitlines()[-1]


def list_notes(error_text: str, linted_python: bool) -> tuple[str, ...]:
    """Return the one-line notes to show about a run, such as a missing Python grammar."""
    if linted_python and MISSING_GRAMMAR_CODE in error_text:
        return (
            "plainspoken-prose: Vale's Python grammar isn't installed, so it reads comments by "
            "their delimiters and can miss a one-line docstring. Run `plainspoken-prose --sync` "
            "once to download it.",
        )
    return ()


def show_path(path: Path) -> str:
    """Return a path relative to the current folder when it can, to keep the output short."""
    inside = relative_posix(path, Path.cwd())
    return str(path) if inside is None else inside


def add_new_notes(notes: list[str], more: Iterable[str]) -> None:
    """Add each note to the list unless it's already there, so a repeated note shows once."""
    notes.extend(note for note in more if note not in notes)


def make_setup(vale: str | None, banned_words: tuple[str, ...]) -> ValeSetup:
    """Return the setup for a run, finding Vale when the caller didn't pass it."""
    program = vale or find_vale()
    if program is None:
        raise ValeError("Vale isn't installed")
    return ValeSetup(program, tuple(banned_words))


def lint_batch(setup: ValeSetup, batch: list[Path]) -> ValeRun:
    """Lint one batch of files in a single Vale run."""
    path_labels = {str(path.resolve()): show_path(path) for path in batch}
    output, error_text = run_vale_once(setup, list(path_labels))
    linted_python = any(path.suffix == ".py" for path in batch)
    return ValeRun(tuple(read_findings(output, path_labels)), list_notes(error_text, linted_python))


@dataclass
class Refusals:
    """Count the files Vale refused in a run, and keep the first error to raise if all were."""

    count: int = 0
    first_error: ValeError | None = None

    def add(self, error: ValeError) -> None:
        """Count one more refused file."""
        self.count += 1
        self.first_error = self.first_error or error


def describe_refusal(path: Path, error: ValeError) -> str:
    """Return the note for a file Vale refused, which the run skips."""
    return f"plainspoken-prose: Vale couldn't read {show_path(path)}, so it was skipped ({error})"


def lint_one_by_one(setup: ValeSetup, batch: list[Path], refusals: Refusals) -> ValeRun:
    """Lint a refused batch again file by file, skipping each file Vale refuses with one line.

    Vale gives up on a whole batch when one file's front matter won't parse, so this keeps the
    other files' findings. Each refused file is counted in `refusals`.
    """
    findings: list[ValeFinding] = []
    notes: list[str] = []
    for path in batch:
        try:
            single = lint_batch(setup, [path])
        except ValeError as error:
            refusals.add(error)
            notes.append(describe_refusal(path, error))
            continue
        findings.extend(single.findings)
        add_new_notes(notes, single.notes)
    return ValeRun(tuple(findings), tuple(notes))


def lint_paths(
    paths: list[str | Path],
    vale: str | None = None,
    banned_words: tuple[str, ...] = (),
    refusals: Refusals | None = None,
) -> ValeRun:
    """Lint Markdown and Python files with the Plainspoken rules and return what Vale found.

    `banned_words` are the repo's own banned words, which Vale reports as errors. A file Vale
    refuses is skipped with one note, even when it was alone in its batch. When Vale refuses every
    file in the run, the problem isn't one file (a rule that won't load, say), so the first error
    is raised. A caller that lints several groups passes its own `refusals` instead, and this
    leaves the raising to it.
    """
    if not paths:
        return ValeRun(())
    setup = make_setup(vale, banned_words)
    # Vale lints an argument that isn't a file as if it were the text itself, so a mistyped path
    # would quietly pass. Checking first turns it into a clear error.
    missing = [str(path) for path in paths if not Path(path).is_file()]
    if missing:
        raise ValeError(f"can't find {', '.join(missing)}")
    findings: list[ValeFinding] = []
    notes: list[str] = []
    counted = refusals or Refusals()
    for start in range(0, len(paths), FILES_PER_RUN):
        batch = [Path(path) for path in paths[start : start + FILES_PER_RUN]]
        try:
            batch_run = lint_batch(setup, batch)
        except ValeError as error:
            if len(batch) == 1:
                counted.add(error)
                batch_run = ValeRun((), (describe_refusal(batch[0], error),))
            else:
                batch_run = lint_one_by_one(setup, batch, counted)
        findings.extend(batch_run.findings)
        add_new_notes(notes, batch_run.notes)
    if refusals is None and counted.first_error is not None and counted.count == len(paths):
        raise counted.first_error
    return ValeRun(tuple(findings), tuple(notes))


def lint_text(
    text: str,
    suffix: str = ".md",
    label: str = "<stdin>",
    vale: str | None = None,
    banned_words: tuple[str, ...] = (),
) -> ValeRun:
    """Lint a string, such as a PR body, read as a file with the given suffix."""
    setup = make_setup(vale, banned_words)
    suffix = suffix if suffix.startswith(".") else f".{suffix}"
    output, error_text = run_vale_once(setup, [f"--ext={suffix}"], stdin_text=text)
    findings = read_findings(output, {f"stdin{suffix}": label})
    return ValeRun(tuple(findings), list_notes(error_text, suffix == ".py"))


def list_repo_files(settings: ReadabilityConfig) -> list[Path]:
    """Return every file a bare run lints, walking the repo from the settings's folder."""
    found = []
    for folder, child_folders, file_names in os.walk(settings.root):
        child_folders[:] = sorted(name for name in child_folders if name not in SKIPPED_FOLDERS)
        for file_name in sorted(file_names):
            path = Path(folder) / file_name
            if settings.is_linted_path(path):
                found.append(path)
    return found


def filter_named_files(paths: list[Path], configured_only: bool) -> NamedFiles:
    """Sort the named files into the ones their repo's config says to lint and the ones it skips.

    A file in a repo with a `.readability.toml` goes through the same filter as a bare run, so a
    pre-commit hook that passes every staged file still leaves excluded folders alone. A file
    with no config above it is linted as given, unless `configured_only` is set, which is how a
    hook stays quiet in a repo that never turned plainspoken on.
    """
    named = NamedFiles()
    for path in paths:
        # A relative name is relative to the working folder, while the config reads relative
        # paths from its own folder, so the config gets asked about the absolute path.
        absolute = Path.cwd() / path
        settings = load_config(absolute)
        if settings is None:
            if configured_only:
                named.unconfigured += 1
            else:
                named.add(path, ())
        elif settings.prose.vale and settings.is_linted_path(absolute):
            named.add(path, settings.prose.banned_words)
        else:
            named.left_out += 1
    return named


def describe_left_out(named: NamedFiles) -> str:
    """Return the line that says how many named files the config left out, or "" for none."""
    if not named.left_out:
        return ""
    files = "file" if named.left_out == 1 else "files"
    return f"plainspoken-prose: skipped {named.left_out} {files} that .readability.toml leaves out."


def sync_grammar(vale: str) -> int:
    """Download Vale's Python grammar next to the rules and return Vale's exit code."""
    with write_settings() as settings_path:
        completed = subprocess.run(
            [vale, f"--config={settings_path}", "--no-global", "sync"], check=False
        )
    return completed.returncode


def format_finding(finding: ValeFinding) -> str:
    """Format one finding as `path:line:column | level | rule | message`."""
    location = f"{finding.path}:{finding.line}:{finding.column}"
    return f"{location} | {finding.level} | {finding.rule} | {finding.message}"


def summarize_findings(findings: tuple[ValeFinding, ...]) -> str:
    """Return a one-line tally of the findings by level and by rule.

    Suggestions get their own count only when there are some, so a run with none prints the same
    line it always did.
    """
    if not findings:
        return "plainspoken-prose: 0 findings."
    error_count = sum(finding.level == "error" for finding in findings)
    suggestion_count = sum(finding.level == "suggestion" for finding in findings)
    warning_count = len(findings) - error_count - suggestion_count
    rule_counts: dict[str, int] = {}
    for finding in findings:
        short_rule = finding.rule.removeprefix(f"{STYLE_NAME}.")
        rule_counts[short_rule] = rule_counts.get(short_rule, 0) + 1
    breakdown = ", ".join(f"{rule} {count}" for rule, count in sorted(rule_counts.items()))
    tally = f"{error_count} error, {warning_count} warning"
    if suggestion_count:
        tally += f", {suggestion_count} suggestion"
    return f"plainspoken-prose: {tally} ({breakdown})."


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line parser for `plainspoken-prose`."""
    parser = argparse.ArgumentParser(prog="plainspoken-prose", description=__doc__.split("\n")[0])
    parser.add_argument("files", nargs="*", type=Path, help="Markdown or Python files to lint")
    parser.add_argument("--stdin", action="store_true", help="lint text piped in, like a PR body")
    parser.add_argument("--ext", default=".md", help="how to read --stdin text (default: .md)")
    parser.add_argument("--json", action="store_true", help="print the findings as JSON")
    parser.add_argument(
        "--strict", action="store_true", help="exit 1 on warnings too, but never on suggestions"
    )
    parser.add_argument("--sync", action="store_true", help="download Vale's Python grammar")
    parser.add_argument(
        "--configured-only",
        action="store_true",
        help="skip named files that have no .readability.toml above them",
    )
    return parser


def choose_repo_files(start: Path) -> NamedFiles:
    """Return the files a bare run lints, or raise `NothingToLint` with the reason there are none.

    A broken `.readability.toml` raises `ConfigError`, because that's a mistake to fix, while a
    repo with no config at all just has nothing to lint.
    """
    settings = load_config(start)
    if settings is None:
        raise NothingToLint(
            "plainspoken-prose: no .readability.toml here, so there's nothing to lint.")
    if not settings.prose.vale:
        raise NothingToLint(
            "plainspoken-prose: [prose] vale is false in .readability.toml, so Vale was skipped.")
    named = NamedFiles()
    named.by_banned_words[settings.prose.banned_words] = list_repo_files(settings)
    return named


def print_run(vale_run: ValeRun, as_json: bool) -> None:
    """Print the findings, as lines and a tally or as JSON, and the notes on stderr."""
    for note in vale_run.notes:
        print(note, file=sys.stderr)
    if as_json:
        print(json.dumps([asdict(finding) for finding in vale_run.findings], indent=2))
        return
    for finding in vale_run.findings:
        print(format_finding(finding))
    print(summarize_findings(vale_run.findings))


def report_missing_vale() -> int:
    """Say in one line that Vale isn't installed, and return 0 so nothing fails over it."""
    print("plainspoken-prose: Vale isn't installed, so the prose rules were skipped.")
    return 0


def lint_stdin(options: argparse.Namespace) -> ValeRun | None:
    """Lint the text piped in, with the banned words of the config above the working folder.

    It returns None when Vale isn't installed, after saying so.
    """
    vale = find_vale()
    if vale is None:
        report_missing_vale()
        return None
    settings = load_config(Path.cwd())
    banned_words = settings.prose.banned_words if settings else ()
    return lint_text(sys.stdin.read(), options.ext, vale=vale, banned_words=banned_words)


def lint_named(options: argparse.Namespace) -> ValeRun | None:
    """Lint the named files, or the whole repo for a bare run, group by group.

    It returns None when there's nothing to report: a reason was printed, Vale isn't installed,
    or every file was skipped for having no config under `--configured-only`. A file Vale refuses
    is skipped with a note whichever group it's in, and only a run where Vale refused every file
    raises.
    """
    try:
        if options.files:
            named = filter_named_files(options.files, options.configured_only)
        else:
            named = choose_repo_files(Path.cwd())
    except NothingToLint as reason:
        print(reason)
        return None
    if not named.kept and not named.left_out:
        return None
    vale = find_vale()
    if vale is None:
        report_missing_vale()
        return None
    left_out_note = describe_left_out(named)
    findings: list[ValeFinding] = []
    notes = [left_out_note] if left_out_note else []
    refusals = Refusals()
    for banned_words, paths in named.by_banned_words.items():
        group_run = lint_paths(paths, vale=vale, banned_words=banned_words, refusals=refusals)
        findings.extend(group_run.findings)
        add_new_notes(notes, group_run.notes)
    if refusals.first_error is not None and refusals.count == len(named.kept):
        raise refusals.first_error
    return ValeRun(tuple(findings), tuple(notes))


def main(argv: list[str] | None = None) -> int:
    """Run the Plainspoken Vale rules on the chosen files or text and return the exit code."""
    options = build_parser().parse_args(argv)
    if options.sync:
        vale = find_vale()
        return sync_grammar(vale) if vale else report_missing_vale()
    try:
        vale_run = lint_stdin(options) if options.stdin else lint_named(options)
    except ConfigError as error:
        print(error, file=sys.stderr)
        return 2
    except ValeError as error:
        print(f"plainspoken-prose: {error}", file=sys.stderr)
        return 2
    if vale_run is None:
        return 0
    print_run(vale_run, options.json)
    has_error = any(finding.level == "error" for finding in vale_run.findings)
    # A suggestion never fails a run, even with --strict, because it marks wording that is
    # sometimes fine.
    has_warning = any(finding.level == "warning" for finding in vale_run.findings)
    if has_error or (options.strict and has_warning):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
