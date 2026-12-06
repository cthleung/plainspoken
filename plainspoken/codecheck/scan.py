"""Scan a repo's code for the readability rules and report what comes up.

Run `plainspoken-scan --all` for counts per rule and per folder, `plainspoken-scan PATH` for the
findings in some files or folders, and `--json` for every finding as JSON. `--check` holds the
counts to the ratchet's baseline, and `--update-baseline` lowers the baseline once problems are
fixed.
The repo's `.readability.toml` is found from the working folder, or given with `--config`.
Reporting always exits 0, and only `--check` and a refused `--update-baseline` exit 1. A file
that doesn't parse is skipped with one line naming it, and the ratchet keeps its old counts.
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from plainspoken.codecheck import baseline_file, ruff_bridge
from plainspoken.codecheck.file_rules import check_file, list_docstring_keeps
from plainspoken.codecheck.name_rules import check_names
from plainspoken.codecheck.parsing import (
    Finding,
    ParsedFile,
    parse_file,
    read_keeps,
    sort_key,
    to_repo_path,
)
from plainspoken.codecheck.repo_rules import check_repo
from plainspoken.codecheck.rules import CUSTOM, KEPT_PREFIX, RUFF, RULES, base_label
from plainspoken.codecheck.repo_settings import (
    CodeSettings,
    GlossaryError,
    clean_entry,
    read_code_settings,
    has_glob,
)
from plainspoken.config import (
    SKIPPED_FOLDERS,
    ConfigError,
    ReadabilityConfig,
    load_config,
    read_config,
    relative_posix,
)

CASE_PATH = "case.py"
FLAGS = (
    ("--all", "scan every configured folder and print counts per rule and per folder"),
    ("--json", "print every finding as JSON"),
    ("--check", "exit 1 when any count differs from the baseline, up or down"),
    ("--update-baseline", "write today's counts to the baseline, lowering only"),
    ("--allow-raise", "let --update-baseline raise any count, as the first baseline needs"),
)
FIX_HINT = "Run `plainspoken-scan --update-baseline` and commit the lowered baseline with the fix."
FIRST_BASELINE_HINT = (
    "Run `plainspoken-scan --update-baseline --allow-raise` once to write the first baseline, "
    "and commit it."
)
STALE_HINT = (
    "Run `plainspoken-scan --update-baseline` to remove the old file, and commit the change."
)
SOURCE_NAMES = {CUSTOM: "plainspoken's own rules", RUFF: "the ruff rules"}


@dataclass
class ScanResult:
    """Hold a scan's findings and whether ruff ran as part of it."""

    findings: list[Finding] = field(default_factory=list)
    ruff_ran: bool = False
    ruff_note: str = ""
    skipped: frozenset[str] = frozenset()
    counts: baseline_file.Counts = field(default_factory=dict)
    scanned: frozenset[str] = frozenset()

    @property
    def sources(self) -> tuple[str, ...]:
        """Return the rule sources this scan counted."""
        return (CUSTOM, RUFF) if self.ruff_ran else (CUSTOM,)


def is_skipped(path: Path, root: Path) -> bool:
    """Say whether a path sits inside a cache, a virtual environment or a git folder."""
    try:
        parts = path.relative_to(root).parts
    except ValueError:
        parts = path.parts
    return bool(SKIPPED_FOLDERS.intersection(parts))


def expand_folder(folder: Path, root: Path) -> list[str]:
    """Return the Python files under a folder as root-relative posix paths, caches skipped."""
    if folder.is_file():
        return [to_repo_path(folder, root)] if folder.suffix == ".py" else []
    return sorted(
        to_repo_path(path, root)
        for path in folder.rglob("*.py")
        if path.is_file() and not is_skipped(path, root)
    )


def list_scanned_files(settings: CodeSettings) -> list[str]:
    """Return every Python file the ratchet covers, as sorted root-relative posix paths.

    A folder entry is walked directly, and a glob entry is matched from the root, so a config
    like `["mypackage", "*.py"]` covers a package plus the scripts at the top of the repo.
    """
    root = settings.root
    paths: set[str] = set()
    for entry in settings.folders:
        cleaned = clean_entry(entry)
        if not cleaned:
            continue
        matches = sorted(root.glob(cleaned)) if has_glob(cleaned) else [root / cleaned]
        for match in matches:
            if match.exists():
                paths.update(expand_folder(match, root))
    return sorted(path for path in paths if settings.is_checked(path))


def expand_paths(arguments: list[str], root: Path) -> list[str]:
    """Turn the paths given on the command line into the Python files they name or hold."""
    paths = []
    for argument in arguments:
        paths += expand_folder(Path(argument), root)
    return sorted(set(paths))


def read_parsed(paths: list[str], settings: CodeSettings) -> list[ParsedFile]:
    """Read and parse each file, with paths taken from the repo root.

    A file that can't be read or doesn't parse is left out with one line on stderr naming it, so
    one broken file doesn't stop the scan of every other one.
    """
    parsed_files = []
    for path in paths:
        try:
            source = (settings.root / path).read_text(encoding="utf-8")
            parsed_files.append(parse_file(source, path, settings))
        except (OSError, UnicodeDecodeError, SyntaxError, ValueError) as error:
            print(f"plainspoken: skipped {path}, because it doesn't parse: {error}",
                  file=sys.stderr)
    return parsed_files


def check_custom(parsed_files: list[ParsedFile]) -> list[Finding]:
    """Run every custom rule over the files, the repo-wide ones across all of them together."""
    findings = []
    for parsed in parsed_files:
        findings += check_names(parsed)
        findings += check_file(parsed)
    findings += check_repo(parsed_files)
    return findings


def read_file_keeps(parsed: ParsedFile) -> dict[int, set[str]]:
    """Map each line to the rules kept there, by a keep on the line or just above its docstring.

    A keep on its own comment line just above a docstring covers every line of that docstring,
    since no comment can go inside one.
    """
    keeps = read_keeps(parsed.comments)
    for docstring, keeps_above in list_docstring_keeps(parsed):
        kept_rules = set().union(*keeps_above.values())
        last_line = docstring.end_lineno or docstring.lineno
        for docstring_line in range(docstring.lineno, last_line + 1):
            keeps.setdefault(docstring_line, set()).update(kept_rules)
    return keeps


def apply_keeps(findings: list[Finding], parsed_files: list[ParsedFile]) -> list[Finding]:
    """Relabel each finding with a keep comment for its rule as "kept:<rule>"."""
    keeps_of = {parsed.path: read_file_keeps(parsed) for parsed in parsed_files}
    relabeled = []
    for finding in findings:
        kept_rules = keeps_of.get(finding.path, {}).get(finding.line, set())
        if finding.rule in kept_rules:
            finding = Finding(
                KEPT_PREFIX + finding.rule, finding.path, finding.scope, finding.detail,
                finding.line,
            )
        relabeled.append(finding)
    return sorted(relabeled, key=sort_key)


def scan_source(
    source: str, path: str = CASE_PATH, settings: CodeSettings | None = None
) -> list[Finding]:
    """Run the custom rules over one piece of source held in memory, keeps applied."""
    parsed = parse_file(source, path, settings)
    return apply_keeps(check_custom([parsed]), [parsed])


def scan_paths(paths: list[str], settings: CodeSettings, use_ruff: bool = True) -> ScanResult:
    """Scan root-relative files with the custom rules, and with ruff when it's installed."""
    parsed_files = read_parsed(paths, settings)
    findings = check_custom(parsed_files)
    sources = {parsed.path: parsed.source for parsed in parsed_files}
    result = ScanResult(skipped=frozenset(paths) - sources.keys(), scanned=frozenset(paths))
    if use_ruff:
        report = ruff_bridge.check_paths(list(sources), settings, sources)
        findings += report.findings
        result.ruff_ran = not report.missing_note
        result.ruff_note = report.missing_note
    result.findings = apply_keeps(findings, parsed_files)
    return result


def scan_repo(settings: CodeSettings, use_ruff: bool = True) -> ScanResult:
    """Scan every file the ratchet covers."""
    return scan_paths(list_scanned_files(settings), settings, use_ruff)


def print_findings(findings: list[Finding]) -> None:
    """Print one line per finding, as path:line, rule, scope and detail."""
    for finding in findings:
        print(f"{finding.path}:{finding.line}: {finding.rule} [{finding.scope}] {finding.detail}")


def print_counts(findings: list[Finding], settings: CodeSettings) -> None:
    """Print how many findings each rule and each folder has, biggest first."""
    by_rule = Counter(finding.rule for finding in findings)
    by_folder = Counter(
        settings.folder_of(finding.path) or baseline_file.ROOT_FOLDER for finding in findings
    )
    print("By rule:")
    for label, count in sorted(by_rule.items(), key=rank_count):
        severity = RULES[base_label(label)].severity
        print(f"  {count:6d}  {label} ({severity})")
    print("By folder:")
    for folder, count in sorted(by_folder.items(), key=rank_count):
        print(f"  {count:6d}  {folder}")
    print(f"Total: {len(findings)}")


def rank_count(name_and_count: tuple[str, int]) -> tuple[int, str]:
    """Sort counts biggest first, then by name."""
    name, count = name_and_count
    return (-count, name)


def measure(settings: CodeSettings, baseline: baseline_file.Baseline) -> ScanResult:
    """Scan the repo, and put back the old counts of any file that didn't parse."""
    result = scan_repo(settings)
    counts = baseline_file.count_findings(result.findings)
    result.counts = baseline_file.keep_skipped_counts(counts, baseline.counts, result.skipped)
    return result


def describe_sources(measured: tuple[str, ...], counted: tuple[str, ...] | None) -> str:
    """Return the one line saying which rules were compared, or "" when both sides agree."""
    if counted is None or measured == counted:
        return ""
    shared = baseline_file.shared_sources(measured, counted)
    if RUFF in measured:
        reason = "the baseline was written without ruff"
    else:
        reason = "ruff isn't installed here and the baseline counted it"
    compared = " and ".join(SOURCE_NAMES[source] for source in shared)
    return f"Note: {reason}, so only {compared} were compared."


def update_baseline(settings: CodeSettings, allow_raise: bool) -> int:
    """Lower the baseline to today's counts, and refuse to raise any count without --allow-raise.

    It returns 0 when the baseline was written and 1 when a raise was refused. A repo with no
    baseline yet gets the command for its first one, since there's no code to fix there.
    """
    baseline = baseline_file.load_baseline(settings.baseline_dir, settings)
    result = measure(settings, baseline)
    plan = baseline_file.plan_update(result.counts, baseline, result.ruff_ran, result.scanned)
    if plan.raised and not allow_raise:
        if baseline.sources is None:
            print(f"There's no baseline yet, so every count is new. {FIRST_BASELINE_HINT}")
        else:
            print("Refusing to raise these counts (fix the code instead):")
            print("\n".join(f"  {line}" for line in plan.raised))
        return 1
    baseline_file.write_baseline(plan.counts, settings, plan.sources)
    if result.ruff_note and RUFF in plan.sources:
        print("Note: ruff isn't installed, so the old ruff counts were kept as they were.")
    elif result.ruff_note:
        print("Note: ruff isn't installed, so the baseline only counts plainspoken's own rules.")
    print(f"Wrote the baseline to {describe_folder(settings.baseline_dir, settings.root)}")
    return 0


def describe_folder(folder: Path, root: Path) -> str:
    """Return a folder relative to the root when it's inside it, and in full when it isn't."""
    inside = relative_posix(folder, root)
    return folder.as_posix() if inside is None else inside


def describe_moves(raised: list[str], lowered: list[str]) -> str:
    """Explain what moved against the baseline, and what to do about each kind of move."""
    parts = []
    if raised:
        parts.append("These counts went up, so fix the new problems:\n" + "\n".join(raised))
    if lowered:
        heading = "These counts went down, or moved to a kept label or a new path:\n"
        parts.append(heading + "\n".join(lowered) + "\n" + FIX_HINT)
    return "\n\n".join(parts)


@dataclass(frozen=True)
class BaselineCheck:
    """Hold what a check against the baseline found, and a note on which rules it compared.

    `note` is "" when the scan and the baseline counted the same rules, and `has_baseline` is
    false in a repo that hasn't written its first baseline yet. `conflicts` names the paths that
    two baseline files gave different counts.
    """

    raised: list[str]
    lowered: list[str]
    note: str
    has_baseline: bool
    conflicts: tuple[str, ...] = ()


def compare_with_baseline(settings: CodeSettings) -> BaselineCheck:
    """Compare today's counts with the baseline, using the rule sources both sides counted.

    Only comparing the shared sources lets a computer with ruff and one without share a baseline.
    """
    baseline = baseline_file.load_baseline(settings.baseline_dir, settings)
    result = measure(settings, baseline)
    shared = baseline_file.shared_sources(result.sources, baseline.sources)
    raised, lowered = baseline_file.compare(result.counts, baseline.counts, shared, result.scanned)
    note = describe_sources(result.sources, baseline.sources)
    if not note and result.ruff_note:
        note = f"Note: {result.ruff_note}."
    return BaselineCheck(raised, lowered, note, baseline.sources is not None, baseline.conflicts)


def check_baseline(settings: CodeSettings) -> int:
    """Return 1 and say why when any count differs from the baseline, and 0 when none does.

    In a repo with no baseline yet, it says how to write the first one instead of listing every
    count as a problem to fix.
    """
    check = compare_with_baseline(settings)
    if check.note:
        print(check.note, file=sys.stderr)
    if check.conflicts:
        print("Two baseline files give these paths different counts:", file=sys.stderr)
        print("\n".join(f"  {line}" for line in check.conflicts), file=sys.stderr)
        print(STALE_HINT, file=sys.stderr)
    if check.raised and not check.has_baseline:
        print(f"There's no baseline yet, so every count is new. {FIRST_BASELINE_HINT}",
              file=sys.stderr)
        return 1
    if check.raised or check.lowered:
        print(describe_moves(check.raised, check.lowered))
        return 1
    if check.conflicts:
        return 1
    where = describe_folder(settings.baseline_dir, settings.root)
    print(f"Every count matches the baseline in {where}.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line parser."""
    parser = argparse.ArgumentParser(prog="plainspoken-scan", description=__doc__)
    parser.add_argument("paths", nargs="*", help="files or folders to scan")
    for flag, help_text in FLAGS:
        parser.add_argument(flag, action="store_true", help=help_text)
    parser.add_argument("--config", help="a config file to use instead of the nearest one")
    parser.add_argument("--root", help="the folder the config's paths start from")
    parser.add_argument("--baseline", help="the baseline folder, instead of the config's")
    return parser


def load_settings(options: argparse.Namespace) -> CodeSettings | None:
    """Return the settings the command line asks for, or None when no config covers the folder.

    `--config` reads that file whatever it's called, and `--root` moves the folder its paths
    start from, so a config kept outside a repo can still check it.
    """
    readability: ReadabilityConfig | None
    if options.config:
        readability = read_config(options.config)
    else:
        readability = load_config(Path(options.root or ".").resolve())
    if readability is None:
        return None
    if options.root:
        readability = dataclasses.replace(readability, root=Path(options.root).resolve())
    settings = read_code_settings(readability)
    if options.baseline:
        settings = dataclasses.replace(settings, baseline_dir=Path(options.baseline).resolve())
    return settings


def run(options: argparse.Namespace, settings: CodeSettings) -> int:
    """Run the scan the options ask for with the repo's settings, and return the exit code."""
    if options.update_baseline:
        return update_baseline(settings, options.allow_raise)
    if options.check:
        return check_baseline(settings)
    whole_repo = options.all or not options.paths
    if whole_repo:
        result = scan_repo(settings)
    else:
        result = scan_paths(expand_paths(options.paths, settings.root), settings)
    if result.ruff_note:
        print(f"Note: {result.ruff_note}.", file=sys.stderr)
    if options.json:
        print(json.dumps([finding.to_json() for finding in result.findings], indent=2))
        return 0
    if not whole_repo:
        print_findings(result.findings)
    print_counts(result.findings, settings)
    return 0


def main(argv: list[str] | None = None) -> int:
    """Run the command line, and return the exit code."""
    options = build_parser().parse_args(argv)
    try:
        settings = load_settings(options)
    except (ConfigError, GlossaryError) as error:
        print(error, file=sys.stderr)
        return 2
    if settings is None:
        print("plainspoken: no .readability.toml covers this folder, so there's nothing to scan.",
              file=sys.stderr)
        return 0
    try:
        return run(options, settings)
    except baseline_file.BaselineError as error:
        print(error, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
