"""Check the keeps that sit on their own comment lines just above a docstring.

No comment can go inside a docstring, so a keep for a finding in one goes on the lines above the
opening quotes. The one-line cases in scanner_cases.txt cover which docstrings take such a keep,
and these tests cover what needs more than one line: the long-function count, the line numbers
and the ruff rules.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from plainspoken.codecheck import ruff_bridge, scan
from plainspoken.codecheck.parsing import parse_file
from plainspoken.codecheck.repo_settings import CodeSettings

DASH_KEEP = "        # style: keep dash - the text is a fixed schema\n"
STOP_KEEP = "        # style: keep missing-terminal-punctuation - the text is a fixed schema\n"
MADE_UP_KEEP = "        # style: keep made-up-rule - the text is a fixed schema\n"
# With the two keep lines left out, the outer function's body is exactly 40 lines long.
FILLER_LINES = 36


def make_outer_function(keep_lines: str, closing: str = '"""') -> str:
    """Return a function at the length limit that holds a nested function with keeps above it."""
    filler = "".join("    total += 1\n" for _ in range(FILLER_LINES))
    return (
        '"""Hold a test."""\n\n\ndef outer() -> int:\n    """Count up."""\n    total = 0\n\n'
        f"    def inner() -> None:\n{keep_lines}"
        f'        """Say it — now{closing}\n\n{filler}    return total\n'
    )


def list_rules(source: str) -> list[str]:
    """Return the rule labels the custom rules give for a piece of source."""
    return [finding.rule for finding in scan.scan_source(source)]


def test_keep_lines_above_a_docstring_do_not_make_a_function_longer() -> None:
    """Leave the keep lines above a nested docstring out of the outer function's length."""
    rules = list_rules(make_outer_function(DASH_KEEP + STOP_KEEP))
    assert "long-function" not in rules
    assert "kept:dash" in rules


def test_a_keep_for_an_unknown_rule_still_counts_toward_the_length() -> None:
    """Count a keep line with a made-up rule, so it can't hide a line from long-function."""
    assert "long-function" in list_rules(make_outer_function(DASH_KEEP + MADE_UP_KEEP))


def test_keep_lines_above_a_docstring_that_takes_no_keeps_still_count() -> None:
    """Count the keep lines when code after the closing quotes stops them from covering it."""
    rules = list_rules(make_outer_function(DASH_KEEP + STOP_KEEP, closing='"""; return None'))
    assert "long-function" in rules
    assert "dash" in rules


def test_lines_are_split_only_where_python_ends_a_line() -> None:
    """Keep line numbers right after a string that holds a line separator character."""
    source = (
        '"""Hold a test."""\nNOTE = "one two"\n\n\ndef run() -> None:\n'
        '    # style: keep dash - the text is a fixed schema\n    """Run it — now."""\n'
    )
    parsed = parse_file(source, "case.py")
    assert parsed.lines[5] == "    # style: keep dash - the text is a fixed schema"
    assert parsed.find_comment_lines() == {6}
    findings = scan.scan_source(source)
    assert [(finding.rule, finding.line) for finding in findings] == [("kept:dash", 7)]


@pytest.mark.skipif(ruff_bridge.find_ruff() is None, reason="ruff isn't installed")
def test_a_keep_above_a_docstring_covers_ruff_docstring_rules(tmp_path: Path) -> None:
    """Relabel ruff's docstring findings when a keep for their rule sits above the docstring."""
    source = (
        '"""Hold a test."""\n\n\ndef run() -> None:\n'
        "    # style: keep non-imperative-mood - the text is a fixed schema\n"
        '    """Runs it."""\n\n\ndef walk() -> None:\n    """Walks it."""\n'
    )
    (tmp_path / "case.py").write_text(source, encoding="utf-8")
    result = scan.scan_paths(["case.py"], CodeSettings(root=tmp_path))
    labels = {(finding.rule, finding.scope) for finding in result.findings}
    assert ("kept:non-imperative-mood", "run") in labels
    assert ("non-imperative-mood", "walk") in labels
    assert ("non-imperative-mood", "run") not in labels
