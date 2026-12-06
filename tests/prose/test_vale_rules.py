"""Check the Plainspoken Vale rules: their own cases, their coverage and two whole samples.

The samples have the same shape as the ones the original Python scanner was tested on, one line
per kind of shorthand and a spoken rewrite of each line, so the port can be checked rule by rule.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from plainspoken.prose import vale_runner

REPO_ROOT = Path(__file__).resolve().parents[2]
RULES_DIR = REPO_ROOT / "styles" / "Plainspoken"
RULE_FILES = sorted(RULES_DIR.glob("*.yml"))

# Each rule of the original line scanner and the Vale rule it became. Three rules were renamed
# when they were widened from one past sentence to the general pattern behind it, so the old name
# no longer described them.
PORTED_RULES = {
    "em-or-en-dash": "Dashes",
    "banned-word": "BannedWords",
    "changelog-verb": "ChangelogVerb",
    "telegraphic-is-new": "TelegraphicIsNew",
    "telegraphic-rename": "TelegraphicRename",
    "telegraphic-try": "TelegraphicKeyword",
    "telegraphic-fake": "MissingCan",
    "telegraphic-scan": "TelegraphicScan",
    "issue-ask-noun": "AskNoun",
    "post-posed-included": "PostPosedIncluded",
    "inverted-so-is": "InvertedSoIs",
    "fronted-on-purpose": "FrontedOnPurpose",
    "choppy-restart": "ChoppyRestart",
}

# Rules with no ancestor in the line scanner, added for tics the scanner never covered.
NEW_RULES = {
    "ContrastiveFraming",
    "StagedEmphasis",
    "TrailingBooster",
    "StockWords",
    "ClosingAphorism",
    "LongSentence",
}

ERROR_RULES = {"Dashes", "BannedWords"}
SUGGESTION_RULES = {"ChoppyRestart"}

# A sample line for each pattern of an older "Claudish shorthand" check, and the Vale rule that
# catches it now.
SHORTHAND_PARTS = {
    "`RETRY_LIMIT` gains a default.": "ChangelogVerb",
    "`--json` joins the other options.": "ChangelogVerb",
    "`--json` is new and prints data.": "TelegraphicIsNew",
    "Every check, the ones added after the review included, passes.": "PostPosedIncluded",
    "It has its own `try`, so a failure never stops the run.": "TelegraphicKeyword",
    "That matches #12's ask.": "AskNoun",
    "The new test file scans at 0.": "TelegraphicScan",
}

# Sentences the narrow rules used to miss, each with the widened rule that catches it now. Most
# come from the repo's own files.
WIDENED_PARTS = {
    "Read each changed file whole, every test file under tests included, so you see the context.": (
        "PostPosedIncluded"
    ),
    "Every function gets one, the private helper functions included, and every module gets one.": (
        "PostPosedIncluded"
    ),
    "The scan reads every folder, the hidden ones included.": "PostPosedIncluded",
    "Every existing config file carries `version:` at the top.": "ChangelogVerb",
    "A test holds `NAMES` and `LABELS` equal across releases.": "ChangelogVerb",
    "This branch builds option B from the review.": "ChangelogVerb",
    "Every doc in the repo lints clean.": "TelegraphicScan",
    "The client is passed in, so tests mock it.": "MissingCan",
    "The file is opened inside a `with` before the loop.": "TelegraphicKeyword",
    "The reviewer's ask was a shorter docstring.": "AskNoun",
    "The parser skips empty files. So does `scan_tree`.": "InvertedSoIs",
    "Deliberately, the scan leaves vendored code alone.": "FrontedOnPurpose",
    "You get a blind gold-set file. Its header says so.": "ChoppyRestart",
    "The hook checks the config first. This saves an import on every edit.": "ChoppyRestart",
}

# One line for each new family, and the rule that catches it.
NEW_FAMILY_PARTS = {
    "This module isn't a general-purpose linter, but a focused gate.": "ContrastiveFraming",
    "The runner doesn't just invoke Vale; it writes its own settings folder.": (
        "ContrastiveFraming"
    ),
    "It's worth noting that the hook exits quietly with no config.": "StagedEmphasis",
    "At its core, the scanner is a list of AST visitors.": "StagedEmphasis",
    "The parser caches the tokens, ensuring consistent performance.": "TrailingBooster",
    "Each finding names its rule, making it easy to turn one off.": "TrailingBooster",
    "This change surfaces the error, and the workflow landed last week.": "StockWords",
    "We leverage the AST for a robust and seamless scan.": "StockWords",
    "The gate counts per file. That distinction matters.": "ClosingAphorism",
    "The hook checks the config before importing anything else. This keeps every edit fast.": (
        "ClosingAphorism"
    ),
}

CLAUDISH_SAMPLE = """Closes #12.

- `ALIAS_TABLE` gains `"beta": "Beta"`.
- `RETRY_LIMIT = 3` is new.
- `load_rows` is `read_rows`, and the test helper is `make_row`.
- Every saved snippet carries `owner:` in its header.
- It has its own `try`, so the tests fake it.
- That matches #12's ask, and the new test file scans at 0.
- Every check, the ones added after the reviews included, also passes.
- So is `--help` for `python -m client`.
- On purpose, the weekly build doesn't flag a single empty folder.
- It only reads files. It never opens or moves a ticket.
- The runner isn't a linter, but a gate, and it's worth noting that it never writes.
- The cache is read once, ensuring the second call is free. This keeps the happy path fast.
- The fix landed, and the new check surfaces the error in the first line.
"""

SPOKEN_SAMPLE = """Closes #12.

- `ALIAS_TABLE` now maps `beta` to "Beta".
- Adds `RETRY_LIMIT = 3` to `client/run.py`.
- `load_rows` was renamed to `read_rows`, and the helper is now `make_row`.
- Every saved snippet has an `owner:` key in its header.
- Because it runs in its own `try` block, it never fails the weekly build, and tests can fake it.
- That matches what #12 asked for, and the new test file has 0 findings.
- Every check, including the ones added after review, also passes on the old tree.
- `--help` for `python -m client` is also byte-identical.
- The weekly build deliberately ignores one empty folder, since a folder can be empty for a while.
- It only reads files and never opens or moves a ticket.
- The runner only checks the lines a change adds, and it never writes a file.
- The cache is read once, so the second call costs nothing.
- The fix was merged, and the new check shows the error in the first line.
"""

# The line each rule fires on in the Claudish sample, counting from 1.
CLAUDISH_HITS = {
    (3, "ChangelogVerb"),
    (4, "TelegraphicIsNew"),
    (5, "TelegraphicRename"),
    (6, "ChangelogVerb"),
    (7, "TelegraphicKeyword"),
    (7, "MissingCan"),
    (8, "AskNoun"),
    (8, "TelegraphicScan"),
    (9, "PostPosedIncluded"),
    (10, "InvertedSoIs"),
    (11, "FrontedOnPurpose"),
    (12, "ChoppyRestart"),
    (13, "ContrastiveFraming"),
    (13, "StagedEmphasis"),
    (14, "TrailingBooster"),
    (14, "ClosingAphorism"),
    (15, "StockWords"),
}

needs_vale = pytest.mark.skipif(shutil.which("vale") is None, reason="Vale isn't installed")


def read_rule(path: Path) -> dict:
    """Return one rule file's YAML as a dict."""
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def list_hits(text: str) -> set[tuple[int, str]]:
    """Return the (line, rule) pairs the Vale rules find in a Markdown string."""
    findings = vale_runner.lint_text(text).findings
    return {(finding.line, finding.rule.removeprefix("Plainspoken.")) for finding in findings}


def test_every_rule_file_is_a_ported_rule_or_a_new_one():
    rule_names = {path.stem for path in RULE_FILES}
    assert set(PORTED_RULES.values()) | NEW_RULES == rule_names
    assert not set(PORTED_RULES.values()) & NEW_RULES


@pytest.mark.parametrize("path", RULE_FILES, ids=lambda path: path.stem)
def test_every_rule_has_a_case_that_fires_and_one_that_stays_quiet(path):
    cases = read_rule(path).get("tests") or []
    firing = [case for case in cases if case.get("contains")]
    quiet = [case for case in cases if case.get("want") == ""]
    assert firing, f"{path.name} has no case that fires"
    assert quiet, f"{path.name} has no case that stays quiet"


@pytest.mark.parametrize("path", RULE_FILES, ids=lambda path: path.stem)
def test_every_rule_fires_on_python_as_well(path):
    cases = read_rule(path).get("tests") or []
    assert any(case.get("format") == "py" and case.get("contains") for case in cases)


@pytest.mark.parametrize("path", RULE_FILES, ids=lambda path: path.stem)
def test_hard_rules_are_errors_and_check_rules_are_warnings_or_suggestions(path):
    expected = "warning"
    if path.stem in ERROR_RULES:
        expected = "error"
    elif path.stem in SUGGESTION_RULES:
        expected = "suggestion"
    assert read_rule(path)["level"] == expected


def test_rule_files_hold_no_literal_dashes():
    for path in RULE_FILES:
        text = path.read_text(encoding="utf-8")
        assert chr(0x2013) not in text and chr(0x2014) not in text, path.name


@needs_vale
def test_vale_test_passes_with_coverage():
    result = subprocess.run(
        ["vale", "test", "--coverage", str(RULES_DIR)],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@needs_vale
def test_claudish_sample_fires_every_rule_on_its_line():
    assert list_hits(CLAUDISH_SAMPLE) == CLAUDISH_HITS


@needs_vale
def test_spoken_sample_has_no_findings():
    assert list_hits(SPOKEN_SAMPLE) == set()


@needs_vale
@pytest.mark.parametrize("line", sorted(SHORTHAND_PARTS))
def test_every_shorthand_part_is_caught(line):
    rules = {rule for _, rule in list_hits(f"- {line}\n")}
    assert SHORTHAND_PARTS[line] in rules


@needs_vale
@pytest.mark.parametrize("line", sorted(WIDENED_PARTS))
def test_every_widened_part_is_caught(line):
    rules = {rule for _, rule in list_hits(f"{line}\n")}
    assert WIDENED_PARTS[line] in rules


@needs_vale
@pytest.mark.parametrize("line", sorted(NEW_FAMILY_PARTS))
def test_every_new_family_part_is_caught(line):
    rules = {rule for _, rule in list_hits(f"{line}\n")}
    assert NEW_FAMILY_PARTS[line] in rules


@needs_vale
def test_a_closing_aphorism_gets_one_alert_and_not_two():
    hits = list_hits("The hook checks the config first. This keeps every edit fast.\n")
    assert hits == {(1, "ClosingAphorism")}


@needs_vale
def test_code_fences_headings_and_tables_are_left_alone():
    text = (
        "# Why `RETRY_LIMIT = 3` is new\n\n"
        "```python\n# `RETRY_LIMIT = 3` is new. It never runs.\n```\n\n"
        "| Name | Note |\n|---|---|\n| `RETRY_LIMIT` | `RETRY_LIMIT = 3` is new. |\n"
    )
    assert list_hits(text) == set()


@needs_vale
def test_python_docstrings_and_comments_are_linted(tmp_path):
    source = tmp_path / "sample.py"
    source.write_text(
        '"""Read the rows.\n\n`RETRY_LIMIT = 3` is new.\n"""\n\n'
        "# It only reads files. It never writes a note.\n"
        'NOTE = "`load_rows` is `read_rows`."\n',
        encoding="utf-8",
    )
    findings = vale_runner.lint_paths([source]).findings
    rules = {finding.rule.removeprefix("Plainspoken.") for finding in findings}
    assert rules == {"TelegraphicIsNew", "ChoppyRestart"}
