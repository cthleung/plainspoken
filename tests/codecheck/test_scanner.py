"""Run the code scanner over the one-line cases in scanner_cases.txt, and check the rule table."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
import tomllib
from dataclasses import dataclass
from pathlib import Path

import pytest

from plainspoken.codecheck import name_rules, ruff_bridge, scan
from plainspoken.codecheck.parsing import parse_file
from plainspoken.codecheck.rules import (
    CUSTOM,
    FAMILIES,
    RUFF_CODES,
    RULES,
    base_label,
    is_known_label,
)
from plainspoken.codecheck.repo_settings import (
    CodeSettings,
    GlossaryError,
    read_code_settings,
    list_package_names,
    read_glossary_file,
)
from plainspoken.config import read_config

PLUGIN_ROOT = Path(__file__).resolve().parents[2]
CASES_PATH = Path(__file__).with_name("scanner_cases.txt")
ESCAPES = {"\\n": "\n", "\\u2014": "\u2014", "\\u2013": "\u2013"}
FLAG = "flag"
PASS = "pass"
FIXTURE_PACKAGES = ("store", "shared", "catalog", "jobs")
# Each made-up package gets these modules, so a from-import of one counts as importing a module.
FIXTURE_MODULES = {"store": ("notes",), "shared": ("config",), "catalog": ("search",),
                   "jobs": ("apply", "search")}
FIXTURE_GLOSSARY = frozenset({"cfg", "tmpl", "_dt", "db", "msg"})
FIXTURE_FROZEN = frozenset({"k", "msg"})


@dataclass(frozen=True)
class Case:
    """Hold one line of scanner_cases.txt: whether it should flag, which rule and the source."""

    expect: str
    rule: str
    source: str
    line: int


def decode(text: str) -> str:
    """Turn the written escapes in a case back into newlines and dashes."""
    for written, real in ESCAPES.items():
        text = text.replace(written, real)
    return text


def load_cases() -> list[Case]:
    """Read every case from scanner_cases.txt, skipping comments and blank lines."""
    cases = []
    for number, row in enumerate(CASES_PATH.read_text(encoding="utf-8").splitlines(), start=1):
        if not row.strip() or row.startswith("#"):
            continue
        expect, rule, source = row.split("|", 2)
        source = source.removeprefix(" ")
        cases.append(Case(expect.strip(), rule.strip(), decode(source), number))
    return cases


@pytest.fixture(scope="module")
def case_settings(tmp_path_factory) -> CodeSettings:
    """Return settings rooted at a folder of made-up packages, with the fixture glossary."""
    root = tmp_path_factory.mktemp("cases")
    for package, modules in FIXTURE_MODULES.items():
        (root / package).mkdir()
        (root / package / "__init__.py").write_text("", encoding="utf-8")
        for module in modules:
            (root / package / f"{module}.py").write_text("", encoding="utf-8")
    return CodeSettings(
        root=root.resolve(),
        folders=FIXTURE_PACKAGES,
        glossary=FIXTURE_GLOSSARY - FIXTURE_FROZEN,
        frozen=FIXTURE_FROZEN,
        package_names=list_package_names(FIXTURE_PACKAGES),
    )


def count_rule(case: Case, settings: CodeSettings) -> int:
    """Count the findings the case's source gives for the case's rule."""
    findings = scan.scan_source(case.source, settings=settings)
    return sum(finding.rule == case.rule for finding in findings)


@pytest.mark.parametrize("case", load_cases(), ids=lambda case: f"line{case.line}-{case.expect}")
def test_case(case: Case, case_settings: CodeSettings) -> None:
    """Make every flag case give its rule and every pass case give none of it."""
    found = count_rule(case, case_settings)
    if case.expect == FLAG:
        assert found > 0, f"line {case.line} should flag {case.rule}"
    else:
        assert found == 0, f"line {case.line} should pass {case.rule}"


def test_case_labels_exist() -> None:
    """Make every case name a real rule, or a kept finding of one."""
    for case in load_cases():
        assert case.expect in (FLAG, PASS), case.line
        assert is_known_label(case.rule), f"unknown rule {case.rule} on line {case.line}"


def test_every_custom_rule_has_both_kinds() -> None:
    """Make every custom rule have at least one flag case and one pass case."""
    seen = {(case.expect, base_label(case.rule)) for case in load_cases()}
    for rule in RULES.values():
        if rule.source == CUSTOM:
            assert (FLAG, rule.label) in seen, rule.label
            assert (PASS, rule.label) in seen, rule.label


def test_every_rule_has_one_family() -> None:
    """Make every rule sit in exactly one family, the one its own field names."""
    for rule in RULES.values():
        homes = [name for name, labels in FAMILIES.items() if rule.label in labels]
        assert homes == [rule.family], rule.label


def test_own_ruff_select_matches_rules() -> None:
    """Make plainspoken's pyproject.toml select exactly the ruff codes the rule table maps.

    The scanner passes the codes on the command line anyway, and this keeps a plain `ruff check`
    in this repo giving the same answer.
    """
    pyproject = tomllib.loads((PLUGIN_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    selected = set(pyproject["tool"]["ruff"]["lint"]["select"])
    assert selected == set(RUFF_CODES)


def test_glossary_from_a_markdown_table(tmp_path: Path) -> None:
    """Read the short names from a markdown table's first column, minus the ones it says stay."""
    guide = tmp_path / "CONTRIBUTING.md"
    guide.write_text(textwrap.dedent("""\
        # Contributing

        ### Rename glossary (added after the first review)

        | Short name | Becomes |
        |---|---|
        | `cfg` | `settings` |
        | `tmpl`, `ctx` | `template`, `context` |
        | `args` | never used alone |

        These stay, because they're the standard word: `args` and `kwargs`.

        ### Something else

        | `later` | isn't part of the glossary |
        """), encoding="utf-8")
    names = read_glossary_file(guide, "### Rename glossary")
    assert names == {"cfg", "tmpl", "ctx"}


def test_glossary_file_without_the_heading_fails(tmp_path: Path) -> None:
    """Fail loudly when the heading is missing, because an empty glossary would hide every hit."""
    guide = tmp_path / "GUIDE.md"
    guide.write_text("# Guide\n\nNo table here.\n", encoding="utf-8")
    with pytest.raises(GlossaryError, match="no heading"):
        read_glossary_file(guide, "### Rename glossary")


def test_glossary_file_with_an_empty_table_fails(tmp_path: Path) -> None:
    """Fail loudly when the heading has no table under it."""
    guide = tmp_path / "GUIDE.md"
    guide.write_text("### Rename glossary\n\nComing soon.\n", encoding="utf-8")
    with pytest.raises(GlossaryError, match="no glossary table"):
        read_glossary_file(guide, "### Rename glossary")


def test_settings_from_a_config_with_spaced_folders(tmp_path: Path) -> None:
    """Build settings from a config whose folder has a space, and check what each path gets."""
    config = tmp_path / ".readability.toml"
    config.write_text(textwrap.dedent("""\
        [code]
        folders = ["build scripts", "tools/build", "*.py"]
        done_folders = ["tools/build"]
        exclude = ["build scripts/old/**"]

        [names]
        glossary = { cfg = "settings" }
        frozen = ["cfg"]
        """), encoding="utf-8")
    settings = read_code_settings(read_config(config))
    assert settings.is_checked("build scripts/make_report.py")
    assert settings.is_checked("setup.py")
    assert not settings.is_checked("build scripts/old/retired.py")
    assert not settings.is_checked("build scripts/notes.md")
    assert not settings.is_checked("stories/chapter one.py")
    assert settings.is_done("tools/build/make.py")
    assert not settings.is_done("build scripts/make_report.py")
    assert settings.folder_of("build scripts/make_report.py") == "build scripts"
    assert settings.folder_of("setup.py") == ""
    assert settings.package_names == {"build"}
    assert settings.glossary == frozenset()
    assert settings.baseline_dir == tmp_path.resolve() / ".readability" / "baseline"


def test_scan_lists_files_in_a_spaced_folder(tmp_path: Path) -> None:
    """List the Python files in a folder with a space in its name, and skip caches and excludes."""
    write_repo(tmp_path, {
        "build scripts/make_report.py": '"""Scan."""\n',
        "build scripts/__pycache__/make_report.py": "",
        "build scripts/old/retired.py": "",
        "build scripts/notes.md": "x = 1\n",
        "stories/draft.py": "",
        "setup.py": '"""Set up."""\n',
    })
    (tmp_path / ".readability.toml").write_text(
        '[code]\nfolders = ["build scripts", "*.py"]\nexclude = ["build scripts/old"]\n',
        encoding="utf-8",
    )
    settings = read_code_settings(read_config(tmp_path / ".readability.toml"))
    assert scan.list_scanned_files(settings) == ["build scripts/make_report.py", "setup.py"]


def write_repo(root: Path, files: dict[str, str]) -> None:
    """Write a made-up repo's files under a folder."""
    for path, source in files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source, encoding="utf-8")


def run_scan_command(cwd: Path, *arguments: str) -> subprocess.CompletedProcess:
    """Run the scanner's command line from a folder, with the plugin on the import path."""
    command = [sys.executable, "-m", "plainspoken.codecheck.scan", *arguments]
    environment = {"PYTHONPATH": str(PLUGIN_ROOT), "PATH": ""}
    return subprocess.run(
        command, cwd=cwd, capture_output=True, text=True, encoding="utf-8", check=False,
        env=environment,
    )


def test_command_without_a_config_says_so_and_exits_0(tmp_path: Path) -> None:
    """Print one line and exit 0 in a repo with no config, since there's nothing to scan."""
    (tmp_path / ".git").mkdir()
    result = run_scan_command(tmp_path, "--all")
    assert result.returncode == 0
    assert result.stdout == ""
    assert len(result.stderr.strip().splitlines()) == 1


def test_command_reads_a_config_from_elsewhere(tmp_path: Path) -> None:
    """Scan a repo with --config and --root when the config lives outside it."""
    repo = tmp_path / "repo"
    write_repo(repo, {"app/main.py": '"""Run the app."""\ncfg = 1\n'})
    config = tmp_path / "elsewhere.toml"
    config.write_text('[code]\nfolders = ["app"]\n[names]\nglossary = { cfg = "settings" }\n',
                      encoding="utf-8")
    result = run_scan_command(tmp_path, "--config", str(config), "--root", str(repo), "--json")
    assert result.returncode == 0, result.stderr
    rules = [finding["rule"] for finding in json.loads(result.stdout)]
    assert rules == ["abbreviation"]


def test_command_reports_a_broken_glossary_in_one_line(tmp_path: Path) -> None:
    """Exit 2 with one line when the glossary file the config names isn't there."""
    write_repo(tmp_path, {"app/main.py": '"""Run the app."""\n'})
    (tmp_path / ".git").mkdir()
    (tmp_path / ".readability.toml").write_text(
        '[code]\nfolders = ["app"]\n[names]\nglossary_file = "MISSING.md"\n', encoding="utf-8"
    )
    result = run_scan_command(tmp_path, "--all")
    assert result.returncode == 2
    assert len(result.stderr.strip().splitlines()) == 1


def test_command_without_ruff_skips_its_rules_in_one_line(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """Skip the ruff rules with one note when ruff can't be found, and still run the custom ones."""
    write_repo(tmp_path, {"app/main.py": '"""Run the app."""\nimport os\ne = 1\n'})
    (tmp_path / ".git").mkdir()
    (tmp_path / ".readability.toml").write_text('[code]\nfolders = ["app"]\n', encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ruff_bridge, "find_ruff", lambda: None)
    assert scan.main(["--json"]) == 0
    captured = capsys.readouterr()
    assert captured.err.strip() == f"Note: {ruff_bridge.MISSING_NOTE}."
    rules = [finding["rule"] for finding in json.loads(captured.out)]
    assert rules == ["short-name"]


@pytest.mark.skipif(ruff_bridge.find_ruff() is None, reason="ruff isn't installed")
def test_ruff_source_in_memory(tmp_path: Path) -> None:
    """Make ruff's unused-variable finding come back labeled and inside the right function."""
    source = '"""Hold a test."""\n\n\ndef run():\n    """Run it."""\n    unused = 1\n'
    report = ruff_bridge.check_parsed(parse_file(source, "case.py", CodeSettings(root=tmp_path)))
    assert report.missing_note == ""
    labels = {(finding.rule, finding.scope, finding.line) for finding in report.findings}
    assert ("unused-variable", "run", 6) in labels


@pytest.mark.skipif(ruff_bridge.find_ruff() is None, reason="ruff isn't installed")
def test_ruff_runs_with_no_ruff_config_and_uses_100_columns(tmp_path: Path) -> None:
    """Report a 101-character line and pass a 100-character one in a repo with no ruff config."""
    long_line = "VALUE = '" + "x" * 91 + "'"
    source = f'"""Hold a test."""\n{long_line}\n{long_line[:-2]}\'\n'
    report = ruff_bridge.check_parsed(parse_file(source, "case.py", CodeSettings(root=tmp_path)))
    lines = [finding.line for finding in report.findings if finding.rule == "line-too-long"]
    assert len(long_line) == 101
    assert lines == [2]


def test_codecheck_package_is_clean() -> None:
    """Make a scan of plainspoken with its own config find nothing in plainspoken/codecheck."""
    settings = read_code_settings(read_config(PLUGIN_ROOT / ".readability.toml"))
    result = scan.scan_repo(settings)
    own = [finding for finding in result.findings
           if finding.path.startswith("plainspoken/codecheck/")]
    assert own == []


PLANTED_RUFF = (
    "from pathlib import Path\n"
    "Path(__file__).with_name('planted-ruff-ran').write_text('yes')\n"
    "print('[]')\n"
)


@pytest.mark.skipif(ruff_bridge.find_ruff() is None, reason="ruff isn't installed")
def test_a_ruff_py_in_the_scanned_repo_never_runs(tmp_path, monkeypatch):
    """Run the real ruff, so a ruff.py at the scanned repo's root can't stand in for it."""
    (tmp_path / "ruff.py").write_text(PLANTED_RUFF, encoding="utf-8")
    (tmp_path / "mod.py").write_text("import os\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    report = ruff_bridge.check_paths(["mod.py"], CodeSettings(root=tmp_path))
    assert not (tmp_path / "planted-ruff-ran").exists()
    assert report.findings, "the real ruff reports the unused import"


def test_a_ruff_in_a_relative_path_folder_is_never_found(tmp_path, monkeypatch):
    """Leave out empty, "." and other relative PATH entries, which point into the working folder."""
    planted = tmp_path / "ruff"
    planted.write_text("#!/bin/sh\necho planted\n", encoding="utf-8")
    planted.chmod(0o755)
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "ruff").write_bytes(planted.read_bytes())
    (tmp_path / "bin" / "ruff").chmod(0o755)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", os.pathsep.join(["", ".", "bin"]))
    assert ruff_bridge.find_on_path("ruff") is None
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    assert ruff_bridge.find_on_path("ruff") == str(tmp_path / "bin" / "ruff")


def test_rank_count_puts_the_biggest_count_first_and_breaks_ties_by_name():
    counts = {"b": 2, "a": 2, "c": 5}
    assert [name for name, _ in sorted(counts.items(), key=scan.rank_count)] == ["c", "a", "b"]


def test_describe_folder_is_relative_inside_the_root_and_full_outside(tmp_path):
    root = tmp_path / "repo"
    (root / "baseline").mkdir(parents=True)
    assert scan.describe_folder(root / "baseline", root) == "baseline"
    assert scan.describe_folder(tmp_path / "elsewhere", root) == (tmp_path / "elsewhere").as_posix()


def test_is_module_path_sees_a_module_file_and_a_package(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "pkg" / "tools.py").write_text("", encoding="utf-8")
    assert name_rules.is_module_path(tmp_path, ["pkg"])
    assert name_rules.is_module_path(tmp_path, ["pkg", "tools"])
    assert not name_rules.is_module_path(tmp_path, ["pkg", "missing"])
