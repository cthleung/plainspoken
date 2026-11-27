"""Compare a file before and after a change, and decide which new code problems stop the change.

The edit hook and the pre-commit hook both end up here. A finding is only new when the old version
didn't already have it, and findings are matched by rule, scope and detail, never by line number,
so moving code around doesn't make its old problems look new. A keep comment the old version had
no finding for is new too, since only a person adds those.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass

from plainspoken.codecheck.file_rules import check_file
from plainspoken.codecheck.name_rules import check_names
from plainspoken.codecheck.parsing import Finding, ParsedFile, parse_file
from plainspoken.codecheck.rules import BLOCK, CI_ONLY, KEPT_PREFIX, RULES, base_label
from plainspoken.codecheck.scan import apply_keeps
from plainspoken.codecheck.repo_settings import CodeSettings

# These rules measure a whole function, and their detail holds the measurement ("45 lines", "4 deep
# at line 120"). Matching on it would call a long function new every time it grew by a line or code
# above it moved, so they match on the rule and the function alone.
SIZE_RULES = frozenset({"long-function", "many-params", "deep-nesting"})

FIX_LINE = (
    "Fix each one. A finding that really has to stay gets `# style: keep <rule> - <reason>` on its"
    " line, and only a person adds a new one: ask whoever owns the repo to type it in themselves."
)

# The gate's own label for a keep comment that covers no finding the old version had. Models fake
# keeps to get past a warning, with reasons like `required by task specification`, so agents can
# turn an old problem into a keep but can't keep a new one.
NEW_KEEP = "new-keep"
NEW_KEEP_NOTE = "only a person adds new keeps: ask whoever owns the repo to type it in themselves"
# What judge_file does with a new keep: the edit hook blocks it, the look after an edit warns about
# it, and the pre-commit hook skips it, because a person commits their own keeps by hand.
SKIP = "skip"

MatchKey = tuple[str, str, str]


@dataclass(frozen=True)
class FileVersions:
    """Hold one file's path and its source before and after a change, None before for a new file.

    The settings are the ones for the repo the file sits in, which can differ between the files
    of one patch.
    """

    path: str
    old_source: str | None
    new_source: str
    settings: CodeSettings


@dataclass(frozen=True)
class Problem:
    """Pair a new finding with whether it stops the change or only gets a warning."""

    finding: Finding
    blocks: bool


def scan_parsed(parsed: ParsedFile) -> list[Finding]:
    """Run the custom per-file rules over one parsed file, keeps applied.

    The repo-wide rules are left out, because they're `ci` rules the hooks ignore and they're the
    slow part of a scan. Ruff is left out too, since a hook can run on a Python without it.
    """
    return apply_keeps(check_names(parsed) + check_file(parsed), [parsed])


def is_open(finding: Finding) -> bool:
    """Say whether a finding is a real problem, which every finding but a kept one is."""
    return not finding.rule.startswith(KEPT_PREFIX)


def make_match_key(finding: Finding) -> MatchKey:
    """Return the key a finding is matched on: its rule, its scope and its detail."""
    detail = "" if finding.rule in SIZE_RULES else finding.detail
    return (finding.rule, finding.scope, detail)


def make_loose_key(key: MatchKey) -> MatchKey:
    """Return a match key with its scope blanked, for the second round of matching."""
    return (key[0], "", key[2])


def take_matches(
    findings: list[Finding], counts: Counter, key_of: Callable[[Finding], MatchKey]
) -> list[Finding]:
    """Use up one count per finding whose key is still in counts, and return the ones left over."""
    leftover = []
    for finding in findings:
        key = key_of(finding)
        if counts[key] > 0:
            counts[key] -= 1
        else:
            leftover.append(finding)
    return leftover


def take_loose_match(counts: Counter, loose_key: MatchKey) -> bool:
    """Use up one count whose key matches with the scope ignored, and say whether there was one."""
    for key, count in counts.items():
        if count > 0 and make_loose_key(key) == loose_key:
            counts[key] -= 1
            return True
    return False


def take_unmatched(findings: list[Finding], counts: Counter) -> list[Finding]:
    """Return the findings counts doesn't account for, using up one old finding per match.

    A second round matches what's left with the scope ignored, so renaming a function doesn't make
    the problems it already had count as new ones.
    """
    leftover = take_matches(findings, counts, make_match_key)
    unmatched = []
    for finding in leftover:
        if not take_loose_match(counts, find_loose_key(finding)):
            unmatched.append(finding)
    return unmatched


def find_loose_key(finding: Finding) -> MatchKey:
    """Return a finding's match key with the scope blanked."""
    return make_loose_key(make_match_key(finding))


def unkeep(finding: Finding) -> Finding:
    """Return a kept finding under its plain rule label, so it matches like the problem it keeps."""
    rule = base_label(finding.rule)
    return Finding(rule, finding.path, finding.scope, finding.detail, finding.line)


@dataclass(frozen=True)
class NewFindings:
    """Hold what a new version adds: open problems, and keeps no old finding accounts for."""

    problems: list[Finding]
    keeps: list[Finding]


def find_new_findings(old: list[Finding], new: list[Finding]) -> NewFindings:
    """Return the findings and keeps in new that old doesn't account for, copies one by one.

    New problems match only old problems. New keeps match old keeps and whatever old problems the
    new problems left unused, from one shared pool, so turning an old problem into a keep is fine
    while a new copy with a keep on it is not.
    """
    counts = Counter(make_match_key(finding) for finding in old if is_open(finding))
    problems = take_unmatched([finding for finding in new if is_open(finding)], counts)
    counts.update(make_match_key(unkeep(finding)) for finding in old if not is_open(finding))
    kept = [unkeep(finding) for finding in new if not is_open(finding)]
    return NewFindings(problems, take_unmatched(kept, counts))


def make_new_keep(finding: Finding) -> Finding:
    """Return the gate's new-keep finding for a keep comment that has no old finding behind it."""
    detail = f"{finding.rule}: {finding.detail} ({NEW_KEEP_NOTE})"
    return Finding(NEW_KEEP, finding.path, finding.scope, detail, finding.line)


def judge_file(versions: FileVersions, new_keeps: str) -> list[Problem] | None:
    """Return the new problems a change brings into one file, or None when either side won't parse.

    A `block` rule always blocks. A `warn` rule blocks when the file's folder is done, or when the
    old version had none of that rule, so a clean file stays clean. Otherwise it only warns, and
    `ci` rules never count, since they need the whole repo. A new keep blocks, warns or is left
    out as new_keeps says, whatever its rule's severity.
    """
    settings = versions.settings
    try:
        old = []
        if versions.old_source:
            old = scan_parsed(parse_file(versions.old_source, versions.path, settings))
        new = scan_parsed(parse_file(versions.new_source, versions.path, settings))
    except (SyntaxError, ValueError):
        return None
    old_rules = Counter(finding.rule for finding in old)
    folder_done = settings.is_done(versions.path)
    found = find_new_findings(old, new)
    problems = []
    for finding in found.problems:
        rule = RULES.get(finding.rule)
        if rule is None or rule.severity == CI_ONLY:
            continue
        blocks = rule.severity == BLOCK or folder_done or old_rules[finding.rule] == 0
        problems.append(Problem(finding, blocks))
    if new_keeps != SKIP:
        problems += [Problem(make_new_keep(finding), new_keeps == BLOCK) for finding in found.keeps]
    return problems


def describe_problem(problem: Problem) -> str:
    """Return one problem as "path:line rule: detail"."""
    finding = problem.finding
    return f"{finding.path}:{finding.line} {finding.rule}: {finding.detail}"


def write_block_message(problems: list[Problem], action: str) -> str:
    """Explain why an edit or a commit was stopped, one problem per line, then how to fix it."""
    heading = f"plainspoken's code gate stopped this {action}, because it adds problems the repo's"
    lines = [f"{heading} code rules don't allow:"]
    lines += [describe_problem(problem) for problem in problems]
    lines.append(FIX_LINE)
    return "\n".join(lines)


def write_report(problems: list[Problem]) -> str:
    """Describe what a finished edit added since the last commit, the blocking problems first."""
    blocking = [problem for problem in problems if problem.blocks]
    warnings = [problem for problem in problems if not problem.blocks]
    lines = []
    if blocking:
        lines.append("Code problems since the last commit that will stop the commit:")
        lines += [describe_problem(problem) for problem in blocking]
    if warnings:
        lines.append("Code warnings since the last commit (fix them while you're in there):")
        lines += [describe_problem(problem) for problem in warnings]
    lines.append(FIX_LINE)
    return "\n".join(lines)
