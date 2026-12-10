"""Check which values count as constants when the duplicate-code rule skips a run of declarations.

A block of module constants often holds a few values that aren't bare literals, like a compiled
pattern or a dict. Each one has to count as a constant, or four exempt lines plus that one become a
five-statement copy of every other block of constants. A run that holds real code is still compared.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from plainspoken.codecheck.parsing import parse_file
from plainspoken.codecheck.repo_rules import check_repo
from plainspoken.codecheck.repo_settings import CodeSettings

# One value of each kind that counts as a constant. Each is written twice with different names and
# contents, so the two blocks have the same shape and only the kind of value decides the result.
KINDS = {
    "dict": ('{"a": 1, "b": (2, 3)}', '{"x": 9, "y": (8, 6)}'),
    "plain call": ('frozenset({"a", "b"})', 'frozenset({"c", "d"})'),
    "dotted call": ('re.compile("a+")', 're.compile("b*")'),
    "call with keyword": ('Path("a", mode=1)', 'Path("b", mode=2)'),
    "arithmetic": ("1024 ** 3", "512 ** 2"),
    "string join": ('"a" + "b"', '"c" + "d"'),
    "f-string": ('f"{1}-{2:>3}"', 'f"{5}-{6:>9}"'),
}
NAMES = ("ONE", "TWO", "THREE", "FOUR", "FIVE")
OTHER_NAMES = ("ALPHA", "BETA", "GAMMA", "DELTA", "EPSILON")


def make_settings() -> CodeSettings:
    """Return settings for a made-up repo that scans its app folder."""
    root = Path.cwd()
    baseline_dir = root / ".readability" / "baseline"
    return CodeSettings(root=root, folders=("app",), baseline_dir=baseline_dir)


def count_copies(sources: dict[str, str]) -> int:
    """Return how many duplicate-code findings the repo-wide checks give for some sources."""
    settings = make_settings()
    parsed = [parse_file(source, path, settings) for path, source in sources.items()]
    return sum(finding.rule == "duplicate-code" for finding in check_repo(parsed))


def constants_module(names: tuple[str, ...], values: list[str]) -> str:
    """Return a module that assigns each value to the matching name, one line each."""
    lines = [f"{name} = {value}" for name, value in zip(names, values)]
    return '"""Hold some constants."""\nimport re\n\n' + "\n".join(lines) + "\n"


@pytest.mark.parametrize("kind", sorted(KINDS))
def test_a_constant_of_each_kind_among_literals_is_no_copy(kind: str) -> None:
    """Find no copy when four literals and one value of this kind sit in two files."""
    first, second = KINDS[kind]
    sources = {
        "app/first.py": constants_module(NAMES, ["1", '"a"', "-2", '("b", "c")', first]),
        "app/second.py": constants_module(OTHER_NAMES, ["3", '"d"', "-4", '("e", "f")', second]),
    }
    assert count_copies(sources) == 0


def test_a_run_made_only_of_constants_of_every_kind_is_no_copy() -> None:
    """Find no copy when two files each hold five of the kinds and two more hold the other ones."""
    kinds = sorted(KINDS)
    sources = {}
    for label, names, chosen in (("first", NAMES, kinds[:5]), ("third", NAMES, kinds[2:])):
        for index, file_label in enumerate((label, f"{label}_again")):
            values = [KINDS[kind][index] for kind in chosen]
            sources[f"app/{file_label}.py"] = constants_module(names, values)
    assert count_copies(sources) == 0


def function_body(names: tuple[str, ...], numbers: tuple[int, int]) -> str:
    """Return a module with a function that has five real statements."""
    first, second, third, fourth, fifth = names
    return (
        '"""Hold one function."""\n\n\n'
        "def tally(rows):\n"
        '    """Add up the rows."""\n'
        f"    {first} = len(rows)\n"
        f"    {second} = rows[0] + {numbers[0]}\n"
        f"    {third} = rows[-1] + {numbers[1]}\n"
        f"    {fourth} = {first} + {second}\n"
        f"    return {fourth} + {third} + {fifth}\n"
    )


def test_two_copies_of_a_function_body_are_still_a_copy() -> None:
    """Flag each of two functions that repeat the same five statements."""
    sources = {
        "app/first.py": function_body(NAMES, (1, 2)),
        "app/second.py": function_body(OTHER_NAMES, (3, 5)),
    }
    assert count_copies(sources) == 2


def test_four_constants_and_one_statement_are_still_a_copy() -> None:
    """Flag two runs that hold four constants and the same real statement."""
    lines = ["ONE = 1", 'TWO = re.compile("a")', "THREE = {}", 'FOUR = "x"', "register(ONE)"]
    other = ["FIVE = 2", 'SIX = re.compile("b")', "SEVEN = {}", 'EIGHT = "y"', "register(FIVE)"]
    sources = {
        "app/first.py": '"""Hold one run."""\nimport re\n\n' + "\n".join(lines) + "\n",
        "app/second.py": '"""Hold one run."""\nimport re\n\n' + "\n".join(other) + "\n",
    }
    assert count_copies(sources) == 2


@pytest.mark.parametrize(
    "value",
    ["compile(pattern)", "re.compile(PATTERN)", 're.compile("a", flags=FLAGS)', "load().build('a')",
     "OTHER", "SETTINGS.limit", 'TABLE["a"]', 'f"{name}-1"', 'f"{1:{WIDTH}}"', "LIMIT * 2",
     "2 * LIMIT", '{"a": value}', "{KEY: 1}", '{"a": 1, **EXTRA}'],
)
def test_a_value_that_is_not_all_constants_is_still_compared(value: str) -> None:
    """Flag two runs when one line holds a name, a lookup or a call that takes a name."""
    sources = {
        "app/first.py": constants_module(NAMES, ["1", '"a"', "-2", '("b", "c")', value]),
        "app/second.py": constants_module(OTHER_NAMES, ["3", '"d"', "-4", '("e", "f")', value]),
    }
    assert count_copies(sources) == 2
