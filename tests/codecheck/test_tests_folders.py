"""Check what `[code] tests` changes: test functions, comparing code and tests, and the baseline.

Without the setting, every scanned file is code, so a repo that never sets it scans and writes
its baseline as before.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from plainspoken.codecheck import baseline_file, scan
from plainspoken.codecheck.parsing import parse_file
from plainspoken.codecheck.repo_rules import check_repo
from plainspoken.codecheck.repo_settings import CodeSettings
from plainspoken.codecheck.rules import CUSTOM

CLUMP_TESTS = '''"""Hold tests that take the same fixtures."""


def test_one(alpha, beta, gamma):
    """Check one."""


def test_two(alpha, beta, gamma):
    """Check two."""

    def make(alpha, beta, gamma):
        """Make the thing this test needs."""


def build(alpha, beta, gamma):
    """Build the thing the tests share."""
'''
REPEATED_BODY = '''"""Hold a function with five plain steps."""


def tally(rows):
    """Add up the rows."""
    total = 0
    count = len(rows)
    first = rows[0]
    last = rows[-1]
    return total + count + first + last
'''
CLUMP_CODE = '''"""Hold two functions that take the same three values."""


def load(alpha, beta, gamma):
    """Load them."""


def save(alpha, beta, gamma):
    """Save them."""
'''


def make_settings(root: Path, folders: tuple[str, ...], tests: tuple[str, ...]) -> CodeSettings:
    """Return settings for a made-up repo with the default baseline folder."""
    baseline_dir = root / ".readability" / "baseline"
    return CodeSettings(root=root, folders=folders, tests=tests, baseline_dir=baseline_dir)


def check_sources(sources: dict[str, str], tests: tuple[str, ...]) -> list[tuple[str, str]]:
    """Return the repo-wide findings for some sources as sorted (rule, scope at path) pairs."""
    settings = make_settings(Path.cwd(), ("app", "tests"), tests)
    parsed_files = [parse_file(source, path, settings) for path, source in sources.items()]
    findings = check_repo(parsed_files)
    return sorted((finding.rule, f"{finding.scope} at {finding.path}") for finding in findings)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("tests/conftest.py", ("tests", "")),
        ("tests/unit/test_app.py", ("tests", "unit")),
        ("tests/unit/deep/test_app.py", ("tests", "unit")),
        ("app/tests/test_app.py", ("app/tests", "")),
        ("app/tests/unit/test_app.py", ("app/tests", "unit")),
        ("app/report.py", ("", "")),
        ("testsuite/test_app.py", ("", "")),
    ],
)
def test_split_tests_path(path: str, expected: tuple[str, str]) -> None:
    """Find the tests folder a path is in and the folder inside it, the longest one first."""
    settings = make_settings(Path.cwd(), ("app",), ("tests", "app/tests"))
    assert settings.split_tests_path(path) == expected
    assert settings.is_test_path(path) == bool(expected[0])


def test_test_functions_never_get_a_data_clump_but_still_make_one() -> None:
    """Flag only the helpers that share the test functions' parameters, one inside a test too."""
    found = check_sources({"tests/unit/test_clump.py": CLUMP_TESTS}, ("tests",))
    assert found == [
        ("data-clump", "build at tests/unit/test_clump.py"),
        ("data-clump", "test_two.make at tests/unit/test_clump.py"),
    ]


def test_without_the_setting_test_functions_get_a_data_clump() -> None:
    """Flag every function, test functions included, in a repo that doesn't name its tests."""
    found = check_sources({"tests/unit/test_clump.py": CLUMP_TESTS}, ())
    assert len(found) == 4


def test_a_test_function_outside_the_tests_folders_gets_a_data_clump() -> None:
    """Treat a `test_` function in the code as code, since only the tests folders hold tests."""
    found = check_sources({"app/checks.py": CLUMP_TESTS}, ("tests",))
    assert len(found) == 4


def test_the_code_and_the_tests_are_compared_apart() -> None:
    """Find no clump or copy between the code and the tests, and find them on each side alone."""
    sources = {
        "app/store.py": CLUMP_CODE,
        "app/report.py": REPEATED_BODY,
        "tests/test_store.py": CLUMP_CODE.replace("load", "fake_load"),
        "tests/test_report.py": REPEATED_BODY,
    }
    assert check_sources(sources, ("tests",)) == []
    apart = check_sources({**sources, "tests/test_more.py": CLUMP_CODE}, ("tests",))
    assert [rule for rule, _ in apart] == ["data-clump"] * 4
    together = check_sources(sources, ())
    assert [rule for rule, _ in together].count("duplicate-code") == 2
    assert [rule for rule, _ in together].count("data-clump") == 4


def read_names(folder: Path) -> list[str]:
    """Return the names of the files in a baseline folder, sorted."""
    return sorted(path.name for path in folder.iterdir())


def test_each_folder_inside_a_tests_folder_gets_its_own_file(tmp_path: Path) -> None:
    """Name a tests folder's files after the folder inside it, and write one only with counts."""
    settings = make_settings(tmp_path, ("app", "tests"), ("tests",))
    counts = {
        "app/report.py": {"dash": 1},
        "tests/conftest.py": {"short-name": 1},
        "tests/unit/test_report.py": {"dash": 2},
        "tests/unit/deep/test_more.py": {"dash": 1},
        "tests/end to end/test_flow.py": {"many-params": 1},
    }
    baseline_file.write_baseline(counts, settings)
    folder = settings.baseline_dir
    assert read_names(folder) == [
        "app.json", "counted-rules.txt", "root.json", "tests-end to end.json", "tests-unit.json",
        "tests.json",
    ]
    unit = json.loads((folder / "tests-unit.json").read_text("utf-8"))
    assert unit == {"tests/unit/deep/test_more.py": {"dash": 1},
                    "tests/unit/test_report.py": {"dash": 2}}
    assert baseline_file.read_baseline(folder) == counts

    # A folder whose last finding is fixed keeps its file, now empty.
    baseline_file.write_baseline({"app/report.py": {"dash": 1}}, settings)
    assert "tests-unit.json" in read_names(folder)
    assert json.loads((folder / "tests-unit.json").read_text("utf-8")) == {}


def test_a_nested_tests_folder_names_its_files_from_its_path(tmp_path: Path) -> None:
    """Name a tests folder below the top of the repo the way its configured folder is named."""
    settings = make_settings(tmp_path, ("app",), ("app/tests",))
    baseline_file.write_baseline({"app/tests/unit/test_a.py": {"dash": 1}}, settings)
    assert "app__tests-unit.json" in read_names(settings.baseline_dir)


def test_old_files_for_tests_folders_are_replaced_and_listed_ones_are_not_written(
    tmp_path: Path,
) -> None:
    """Remove the file an earlier config wrote for a listed tests folder, and write none for it."""
    old_settings = make_settings(tmp_path, ("app", "tests/unit"), ())
    baseline_file.write_baseline({"tests/unit/test_a.py": {"dash": 1}}, old_settings)
    assert "tests__unit.json" in read_names(old_settings.baseline_dir)
    settings = make_settings(tmp_path, ("app", "tests/unit"), ("tests",))
    baseline_file.write_baseline({"tests/unit/test_a.py": {"dash": 1}}, settings)
    assert read_names(settings.baseline_dir) == [
        "app.json", "counted-rules.txt", "root.json", "tests-unit.json",
    ]


def test_a_tests_folder_file_counts_as_an_old_baseline_file() -> None:
    """Recognize tests-unit.json as a file that could hold a path in tests/unit, and no other."""
    tests = ("tests",)
    assert baseline_file.could_hold("tests-unit.json", "tests/unit/test_a.py", tests)
    assert baseline_file.could_hold("tests-unit.json", "tests/unit/deep/test_a.py", tests)
    assert not baseline_file.could_hold("tests-unit.json", "tests/test_a.py", tests)
    assert not baseline_file.could_hold("tests-unit.json", "tests/other/test_a.py", tests)
    assert not baseline_file.could_hold("tests-unit.json", "tests/unit/test_a.py")
    assert not baseline_file.could_hold("app-unit.json", "app/unit/a.py", tests)


def test_without_tests_folders_a_dash_named_file_is_left_alone(tmp_path: Path) -> None:
    """Keep a file like a-b.json that holds paths in a/b, as before, when no tests are set."""
    settings = make_settings(tmp_path, ("a",), ())
    folder = settings.baseline_dir
    folder.mkdir(parents=True)
    (folder / "a-b.json").write_text('{"a/b/x.py": {"dash": 1}}\n', "utf-8")
    baseline_file.write_baseline({"a/b/x.py": {"dash": 1}}, settings)
    assert "a-b.json" in read_names(folder)
    assert json.loads((folder / "a-b.json").read_text("utf-8")) == {"a/b/x.py": {"dash": 1}}


def test_a_dash_named_file_with_other_paths_is_left_alone(tmp_path: Path) -> None:
    """Leave a tests-style name alone when its paths sit outside that tests folder."""
    settings = make_settings(tmp_path, ("src", "tests"), ("tests",))
    folder = settings.baseline_dir
    folder.mkdir(parents=True)
    stranger = '{"legacy/x.py": {"dash": 2}}\n'
    (folder / "tests-legacy.json").write_text(stranger, "utf-8")
    (folder / "tests-empty.json").write_text("{}\n", "utf-8")
    baseline_file.write_baseline({}, settings)
    assert (folder / "tests-legacy.json").read_text("utf-8") == stranger
    assert "tests-empty.json" in read_names(folder)


def test_disagreeing_files_are_settled_by_the_tests_folder_file(tmp_path: Path) -> None:
    """Use the tests folder's file when it and an old file give one path different counts."""
    settings = make_settings(tmp_path, ("tests",), ("tests",))
    folder = settings.baseline_dir
    folder.mkdir(parents=True)
    (folder / "tests-unit.json").write_text('{"tests/unit/a.py": {"dash": 1}}\n', "utf-8")
    (folder / "tests__unit.json").write_text('{"tests/unit/a.py": {"dash": 3}}\n', "utf-8")
    baseline = baseline_file.load_baseline(folder, settings)
    assert baseline.counts == {"tests/unit/a.py": {"dash": 1}}
    assert len(baseline.conflicts) == 1


def test_counted_rules_is_only_added_when_it_says_something(tmp_path: Path) -> None:
    """Leave counted-rules.txt out of a folder whose counts already read as every source.

    That only happens with tests folders set, so a repo without them gets the file as before.
    """
    settings = make_settings(tmp_path, ("app",), ("tests",))
    folder = settings.baseline_dir
    folder.mkdir(parents=True)
    for name in ("app.json", "root.json"):
        (folder / name).write_text("{}\n", "utf-8")
    baseline_file.write_baseline({"app/a.py": {"dash": 1}}, settings)
    assert read_names(folder) == ["app.json", "root.json"]
    baseline_file.write_baseline({"app/a.py": {"dash": 1}}, settings, (CUSTOM,))
    assert baseline_file.read_sources(folder) == (CUSTOM,)


def test_without_tests_folders_counted_rules_is_always_written(tmp_path: Path) -> None:
    """Add counted-rules.txt to a folder of counts without one when no tests folders are set."""
    settings = make_settings(tmp_path, ("app",), ())
    folder = settings.baseline_dir
    folder.mkdir(parents=True)
    for name in ("app.json", "root.json"):
        (folder / name).write_text("{}\n", "utf-8")
    baseline_file.write_baseline({"app/a.py": {"dash": 1}}, settings)
    assert read_names(folder) == ["app.json", "counted-rules.txt", "root.json"]


def test_a_first_baseline_still_gets_counted_rules(tmp_path: Path) -> None:
    """Write counted-rules.txt with a repo's first baseline, as before."""
    settings = make_settings(tmp_path, ("app",), ("tests",))
    baseline_file.write_baseline({"app/a.py": {"dash": 1}}, settings)
    assert "counted-rules.txt" in read_names(settings.baseline_dir)


def test_a_repo_with_tests_folders_round_trips(tmp_path: Path, monkeypatch, capsys) -> None:
    """Write the first baseline from a config with tests folders, then hold the code to it."""
    (tmp_path / ".git").mkdir()
    config = '[code]\nfolders = ["app", "tests"]\ntests = ["tests"]\n'
    (tmp_path / ".readability.toml").write_text(config, encoding="utf-8")
    for path, source in {
        "app/store.py": CLUMP_CODE, "tests/unit/test_clump.py": CLUMP_TESTS,
        "tests/conftest.py": '"""Share the fixtures."""\n', "tests/smoke/test_ok.py": "",
    }.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(source, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(scan.ruff_bridge, "find_ruff", lambda: None)
    assert scan.main(["--update-baseline", "--allow-raise"]) == 0
    assert scan.main(["--check"]) == 0
    folder = tmp_path / ".readability" / "baseline"
    # tests/smoke has no findings, so it gets no file of its own.
    assert read_names(folder) == [
        "app.json", "counted-rules.txt", "root.json", "tests-unit.json", "tests.json",
    ]
    unit = json.loads((folder / "tests-unit.json").read_text("utf-8"))
    assert unit == {"tests/unit/test_clump.py": {"data-clump": 2}}
    capsys.readouterr()
