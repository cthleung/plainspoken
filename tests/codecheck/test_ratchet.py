"""Check the ratchet, which holds every (file, rule) count to the baseline so code only gets better.

A count above the baseline means new code broke a rule. A count below it means someone fixed
something, and the baseline has to come down in the same change so nobody can slip back.
"""
from __future__ import annotations

import json
import textwrap
from pathlib import Path

import pytest

from plainspoken.codecheck import baseline_file, scan
from plainspoken.codecheck.repo_settings import CodeSettings, read_code_settings
from plainspoken.codecheck.rules import CUSTOM, RUFF
from plainspoken.config import read_config

PLUGIN_ROOT = Path(__file__).resolve().parents[2]
BOTH = (CUSTOM, RUFF)


def counted(counts: dict, sources: tuple[str, ...] | None = BOTH) -> baseline_file.Baseline:
    """Return a baseline with the given counts, written by a scan that counted these sources."""
    return baseline_file.Baseline(counts, sources)
SHORT_NAME_MODULE = (
    '"""Count rows."""\n\n\ndef count(rows):\n    """Count them."""\n    return len(rows)\n'
)


def test_refuses_a_raise() -> None:
    """Report a count that would go up, and a new entry, as raises."""
    current = {"app/report.py": {"short-name": 3, "dash": 1}}
    old_counts = {"app/report.py": {"short-name": 2}}
    plan = baseline_file.plan_update(current, counted(old_counts), ruff_ran=True)
    assert len(plan.raised) == 2


def test_lowers_and_removes() -> None:
    """Lower a count and drop an entry that fell to zero, with nothing reported as raised."""
    current = {"app/report.py": {"short-name": 1}}
    old_counts = {"app/report.py": {"short-name": 2, "dash": 1}}
    plan = baseline_file.plan_update(current, counted(old_counts), ruff_ran=True)
    assert plan.counts == {"app/report.py": {"short-name": 1}}
    assert plan.raised == []


def test_keeps_ruff_counts_without_ruff() -> None:
    """Leave the old ruff counts as they were when ruff couldn't run."""
    current = {"app/report.py": {"short-name": 2}}
    old_counts = {"app/report.py": {"short-name": 2, "line-too-long": 5}}
    plan = baseline_file.plan_update(current, counted(old_counts), ruff_ran=False)
    assert plan.counts["app/report.py"]["line-too-long"] == 5
    assert plan.raised == []
    assert plan.sources == BOTH


def test_allows_a_new_keep() -> None:
    """Let a finding move to its kept label, since the rule's total for the file stays put."""
    current = {"app/server.py": {"short-name": 1, "kept:short-name": 1}}
    old_counts = {"app/server.py": {"short-name": 2}}
    plan = baseline_file.plan_update(current, counted(old_counts), ruff_ran=True)
    assert plan.raised == []
    assert plan.counts == current


def test_refuses_a_keep_that_adds_findings() -> None:
    """Refuse a kept label that grows by more than the plain rule shrank."""
    current = {"app/server.py": {"short-name": 1, "kept:short-name": 2}}
    old_counts = {"app/server.py": {"short-name": 2}}
    plan = baseline_file.plan_update(current, counted(old_counts), ruff_ran=True)
    assert plan.raised == ["app/server.py kept:short-name: baseline 0, now 2"]


def test_missing_entries_mean_zero() -> None:
    """Treat a path or rule missing from either side as a zero count."""
    raised, lowered = baseline_file.compare({"new.py": {"dash": 1}}, {})
    assert raised == ["new.py dash: baseline 0, now 1"]
    assert lowered == []


def test_compare_leaves_out_other_sources() -> None:
    """Leave ruff's counts out of a custom-only comparison, so a missing ruff isn't a fix."""
    baseline = {"app/report.py": {"line-too-long": 3, "short-name": 1}}
    current = {"app/report.py": {"short-name": 1}}
    assert baseline_file.compare(current, baseline, (CUSTOM,)) == ([], [])
    _, lowered = baseline_file.compare(current, baseline, (RUFF,))
    assert lowered == ["app/report.py line-too-long: baseline 3, now 0"]


def make_settings(root: Path, folders: tuple[str, ...]) -> CodeSettings:
    """Return settings for a made-up repo with the given folders and the default baseline."""
    return CodeSettings(root=root, folders=folders, baseline_dir=root / ".readability" / "baseline")


def test_baseline_file_names(tmp_path: Path) -> None:
    """Name each folder's file after it, with slashes swapped out and spaces left as they are."""
    settings = make_settings(tmp_path, ("app", "build scripts", "tools/build", "*.py"))
    counts = {
        "app/report.py": {"short-name": 1},
        "build scripts/make_report.py": {"dash": 2},
        "tools/build/make.py": {"many-params": 1},
        "setup.py": {"missing-docstring": 1},
    }
    baseline_file.write_baseline(counts, settings)
    names = sorted(path.name for path in settings.baseline_dir.glob("*.json"))
    assert names == ["app.json", "build scripts.json", "root.json", "tools__build.json"]
    spaced = json.loads((settings.baseline_dir / "build scripts.json").read_text("utf-8"))
    assert spaced == {"build scripts/make_report.py": {"dash": 2}}
    root_counts = json.loads((settings.baseline_dir / "root.json").read_text("utf-8"))
    assert root_counts == {"setup.py": {"missing-docstring": 1}}
    assert baseline_file.read_baseline(settings.baseline_dir) == counts


def test_whole_repo_folder_goes_in_root(tmp_path: Path) -> None:
    """File every path under a "." folder in root.json, since the repo has no folder name."""
    settings = make_settings(tmp_path, (".",))
    assert settings.is_checked("deep/inside/module.py")
    assert settings.folder_of("deep/inside/module.py") == ""
    baseline_file.write_baseline({"deep/inside/module.py": {"dash": 1}}, settings)
    assert [path.name for path in settings.baseline_dir.glob("*.json")] == ["root.json"]


def test_nested_folder_wins_over_its_parent(tmp_path: Path) -> None:
    """File a path under the longest folder that holds it."""
    settings = make_settings(tmp_path, ("tools", "tools/build"))
    assert settings.folder_of("tools/build/make.py") == "tools/build"
    assert settings.folder_of("tools/lint.py") == "tools"


def test_missing_baseline_folder_reads_as_empty(tmp_path: Path) -> None:
    """Read a baseline folder that isn't there as no findings at all."""
    assert baseline_file.read_baseline(tmp_path / "nowhere") == {}


def make_repo(root: Path, source: str) -> None:
    """Write a made-up repo with a config, a spaced code folder and one module in it."""
    (root / ".git").mkdir()
    (root / ".readability.toml").write_text(
        '[code]\nfolders = ["build scripts"]\n', encoding="utf-8"
    )
    module = root / "build scripts" / "rows.py"
    module.parent.mkdir(parents=True, exist_ok=True)
    module.write_text(source, encoding="utf-8")


def run_scan(root: Path, monkeypatch, *arguments: str) -> int:
    """Run the scanner's command line from a repo's root, without ruff so the counts are fixed."""
    monkeypatch.chdir(root)
    monkeypatch.setattr(scan.ruff_bridge, "find_ruff", lambda: None)
    return scan.main(list(arguments))


def test_update_and_check_round_trip(tmp_path: Path, monkeypatch, capsys) -> None:
    """Refuse a first baseline without --allow-raise, write it with it, then hold the code to it."""
    make_repo(tmp_path, SHORT_NAME_MODULE.replace("rows", "r"))
    assert run_scan(tmp_path, monkeypatch, "--check") == 1
    no_baseline = capsys.readouterr()
    assert "--update-baseline --allow-raise" in no_baseline.err
    assert "fix the new problems" not in no_baseline.out
    assert run_scan(tmp_path, monkeypatch, "--update-baseline") == 1
    first_try = capsys.readouterr().out
    assert "--update-baseline --allow-raise" in first_try
    assert "fix the code" not in first_try
    assert run_scan(tmp_path, monkeypatch, "--update-baseline", "--allow-raise") == 0
    baseline = tmp_path / ".readability" / "baseline" / "build scripts.json"
    assert json.loads(baseline.read_text("utf-8")) == {
        "build scripts/rows.py": {"short-name": 1}
    }
    assert run_scan(tmp_path, monkeypatch, "--check") == 0
    capsys.readouterr()

    # One more short name is a raise, which --check fails and --update-baseline refuses.
    worse = SHORT_NAME_MODULE.replace("rows", "r") + "\n\ndef again(x):\n    \"\"\"Again.\"\"\"\n"
    (tmp_path / "build scripts" / "rows.py").write_text(worse, encoding="utf-8")
    assert run_scan(tmp_path, monkeypatch, "--check") == 1
    assert "went up" in capsys.readouterr().out
    assert run_scan(tmp_path, monkeypatch, "--update-baseline") == 1
    assert "Refusing to raise" in capsys.readouterr().out

    # The fix lowers the count, which --check also fails until the baseline comes down.
    (tmp_path / "build scripts" / "rows.py").write_text(SHORT_NAME_MODULE, encoding="utf-8")
    assert run_scan(tmp_path, monkeypatch, "--check") == 1
    assert "went down" in capsys.readouterr().out
    assert run_scan(tmp_path, monkeypatch, "--update-baseline") == 0
    assert json.loads(baseline.read_text("utf-8")) == {}
    assert run_scan(tmp_path, monkeypatch, "--check") == 0


def test_baseline_folder_from_the_command_line(tmp_path: Path, monkeypatch, capsys) -> None:
    """Hold the counts to a baseline folder given with --baseline instead of the config's."""
    make_repo(tmp_path, SHORT_NAME_MODULE)
    elsewhere = tmp_path / "kept baselines"
    assert run_scan(tmp_path, monkeypatch, "--update-baseline", "--baseline", str(elsewhere)) == 0
    assert (elsewhere / "build scripts.json").is_file()
    assert not (tmp_path / ".readability").exists()
    capsys.readouterr()


def test_own_counts_match_the_baseline() -> None:
    """Hold plainspoken's own code to its committed baseline."""
    settings = read_code_settings(read_config(PLUGIN_ROOT / ".readability.toml"))
    assert baseline_file.read_sources(settings.baseline_dir) is not None, (
        "plainspoken has no baseline: run `plainspoken-scan --update-baseline --allow-raise`"
    )
    check = scan.compare_with_baseline(settings)
    moves = scan.describe_moves(check.raised, check.lowered)
    assert not (check.raised or check.lowered), textwrap.indent(moves, "  ")


def test_the_baseline_records_which_rule_sources_it_counted(tmp_path: Path) -> None:
    """Write counted-rules.txt beside the counts, and read a folder without one as every source."""
    settings = make_settings(tmp_path, ("app",))
    assert baseline_file.read_sources(settings.baseline_dir) is None
    baseline_file.write_baseline({"app/a.py": {"dash": 1}}, settings, (CUSTOM,))
    assert baseline_file.read_sources(settings.baseline_dir) == (CUSTOM,)
    assert baseline_file.read_baseline(settings.baseline_dir) == {"app/a.py": {"dash": 1}}
    (settings.baseline_dir / baseline_file.SOURCES_FILE).unlink()
    assert baseline_file.read_sources(settings.baseline_dir) == BOTH


def test_a_baseline_without_ruff_adds_ruff_counts_without_a_raise() -> None:
    """Add ruff's counts the first time ruff runs, since the baseline never knew them."""
    current = {"app/a.py": {"short-name": 1, "line-too-long": 4}}
    plan = baseline_file.plan_update(current, counted({"app/a.py": {"short-name": 1}}, (CUSTOM,)),
                                     ruff_ran=True)
    assert plan.raised == []
    assert plan.counts == current
    assert plan.sources == BOTH


def test_a_baseline_without_ruff_still_refuses_a_custom_raise() -> None:
    current = {"app/a.py": {"short-name": 2, "line-too-long": 4}}
    plan = baseline_file.plan_update(current, counted({"app/a.py": {"short-name": 1}}, (CUSTOM,)),
                                     ruff_ran=True)
    assert plan.raised == ["app/a.py short-name: baseline 1, now 2"]


def test_skipped_files_keep_their_old_counts() -> None:
    """Keep a file that didn't parse at its old counts, so it reads as unchanged and not fixed."""
    baseline = {"app/broken.py": {"short-name": 3}, "app/ok.py": {"dash": 1}}
    current = {"app/ok.py": {"dash": 1}}
    kept = baseline_file.keep_skipped_counts(current, baseline, frozenset({"app/broken.py"}))
    assert kept == baseline


def write_ruff_module(root: Path) -> None:
    """Replace the module with one that has a custom finding and a long line for ruff."""
    long_line = "VALUE = '" + "x" * 95 + "'\n"
    source = SHORT_NAME_MODULE.replace("rows", "r") + long_line
    (root / "build scripts" / "rows.py").write_text(source, encoding="utf-8")


def fake_ruff(monkeypatch, installed: bool) -> None:
    """Make ruff look installed and report one long line, or look missing."""
    def check_paths(paths, settings, sources=None):
        if not installed:
            return scan.ruff_bridge.RuffReport(missing_note=scan.ruff_bridge.MISSING_NOTE)
        finding = scan.Finding("line-too-long", "build scripts/rows.py", "<module>", "E501", 10)
        return scan.ruff_bridge.RuffReport([finding])

    monkeypatch.setattr(scan.ruff_bridge, "check_paths", check_paths)


@pytest.mark.parametrize(("written_with", "checked_with"), [(False, True), (True, False)])
def test_a_baseline_works_across_computers_with_and_without_ruff(
    tmp_path: Path, monkeypatch, capsys, written_with: bool, checked_with: bool
) -> None:
    """Pass --check when only one computer has ruff, comparing only the rules both counted."""
    make_repo(tmp_path, SHORT_NAME_MODULE)
    write_ruff_module(tmp_path)
    monkeypatch.chdir(tmp_path)
    fake_ruff(monkeypatch, written_with)
    assert scan.main(["--update-baseline", "--allow-raise"]) == 0
    capsys.readouterr()
    fake_ruff(monkeypatch, checked_with)
    assert scan.main(["--check"]) == 0
    notes = capsys.readouterr().err.strip().splitlines()
    assert len(notes) == 1 and "only plainspoken's own rules were compared" in notes[0]

    # A raise in the custom rules still fails the check across the two setups.
    worse = SHORT_NAME_MODULE.replace("rows", "r") + "\n\ndef again(x):\n    \"\"\"Again.\"\"\"\n"
    (tmp_path / "build scripts" / "rows.py").write_text(worse, encoding="utf-8")
    assert scan.main(["--check"]) == 1
    assert "went up" in capsys.readouterr().out


def test_a_file_that_does_not_parse_is_skipped_with_one_line(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """Scan the other files and name the broken one, and keep its baseline counts as they were."""
    make_repo(tmp_path, SHORT_NAME_MODULE.replace("rows", "r"))
    assert run_scan(tmp_path, monkeypatch, "--update-baseline", "--allow-raise") == 0
    capsys.readouterr()
    broken = tmp_path / "build scripts" / "rows.py"
    broken.write_text("def broken(:\n", encoding="utf-8")
    (tmp_path / "build scripts" / "other.py").write_text('"""Hold nothing."""\n', encoding="utf-8")
    assert run_scan(tmp_path, monkeypatch, "--all") == 0
    output = capsys.readouterr()
    [line] = [line for line in output.err.splitlines() if "doesn't parse" in line]
    assert "build scripts/rows.py" in line
    assert "Total: 0" in output.out
    assert run_scan(tmp_path, monkeypatch, "--check") == 0


ONE_SHORT_NAME = SHORT_NAME_MODULE.replace("rows", "r")
TWO_SHORT_NAMES = ONE_SHORT_NAME + "\n\ndef again(x):\n    \"\"\"Again.\"\"\"\n"


def make_package(root: Path, folders: list[str], source: str, path: str = "pkg/sub/x.py") -> None:
    """Write a made-up repo whose config scans the given folders, with one module in it."""
    (root / ".git").mkdir(exist_ok=True)
    folder_list = ", ".join(f'"{folder}"' for folder in folders)
    (root / ".readability.toml").write_text(f"[code]\nfolders = [{folder_list}]\n", "utf-8")
    module = root / path
    module.parent.mkdir(parents=True, exist_ok=True)
    module.write_text(source, encoding="utf-8")


def test_widening_the_folders_drops_the_old_baseline_file(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """Remove the file of a folder the config stopped listing, so its old counts stay gone."""
    make_package(tmp_path, ["pkg/sub"], TWO_SHORT_NAMES)
    assert run_scan(tmp_path, monkeypatch, "--update-baseline", "--allow-raise") == 0
    baseline_dir = tmp_path / ".readability" / "baseline"
    assert (baseline_dir / "pkg__sub.json").is_file()
    make_package(tmp_path, ["pkg"], TWO_SHORT_NAMES)
    assert run_scan(tmp_path, monkeypatch, "--update-baseline") == 0
    assert not (baseline_dir / "pkg__sub.json").exists()
    assert (baseline_dir / "pkg.json").is_file()

    # Fixing one finding lowers the baseline, and then the check passes and holds the new count.
    make_package(tmp_path, ["pkg"], ONE_SHORT_NAME)
    assert run_scan(tmp_path, monkeypatch, "--update-baseline") == 0
    assert run_scan(tmp_path, monkeypatch, "--check") == 0
    make_package(tmp_path, ["pkg"], TWO_SHORT_NAMES)
    assert run_scan(tmp_path, monkeypatch, "--check") == 1
    assert "went up" in capsys.readouterr().out


def test_writing_leaves_files_plainspoken_did_not_write(tmp_path: Path) -> None:
    """Leave a file alone unless its name and its counts both look like an old baseline file."""
    settings = make_settings(tmp_path, ("app",))
    folder = settings.baseline_dir
    folder.mkdir(parents=True)
    (folder / "README.md").write_text("Notes on the baseline.\n", "utf-8")
    (folder / "old__tools.json").write_text('{"other/a.py": {"dash": 1}}\n', "utf-8")
    (folder / "lib.json").write_text('{"lib/a.py": {"dash": 1}}\n', "utf-8")
    baseline_file.write_baseline({"app/a.py": {"dash": 1}}, settings)
    names = sorted(path.name for path in folder.iterdir())
    assert names == ["README.md", "app.json", "counted-rules.txt", "old__tools.json", "root.json"]


def test_two_files_that_disagree_fail_the_check_until_an_update(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """Name both files when two baseline files give one path different counts, then heal it."""
    make_package(tmp_path, ["pkg"], ONE_SHORT_NAME)
    baseline_dir = tmp_path / ".readability" / "baseline"
    baseline_dir.mkdir(parents=True)
    (baseline_dir / "pkg.json").write_text('{"pkg/sub/x.py": {"short-name": 1}}\n', "utf-8")
    (baseline_dir / "pkg__sub.json").write_text('{"pkg/sub/x.py": {"short-name": 2}}\n', "utf-8")
    assert run_scan(tmp_path, monkeypatch, "--check") == 1
    output = capsys.readouterr()
    assert "pkg.json" in output.err and "pkg__sub.json" in output.err
    assert run_scan(tmp_path, monkeypatch, "--update-baseline") == 0
    assert not (baseline_dir / "pkg__sub.json").exists()
    capsys.readouterr()
    assert run_scan(tmp_path, monkeypatch, "--check") == 0


def test_disagreeing_files_with_no_owner_stop_the_scan(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """Refuse to guess when neither of two disagreeing files is the one the config writes now."""
    make_package(tmp_path, ["pkg"], ONE_SHORT_NAME)
    baseline_dir = tmp_path / ".readability" / "baseline"
    baseline_dir.mkdir(parents=True)
    (baseline_dir / "root.json").write_text('{"pkg/sub/x.py": {"short-name": 1}}\n', "utf-8")
    (baseline_dir / "pkg__sub.json").write_text('{"pkg/sub/x.py": {"short-name": 2}}\n', "utf-8")
    assert run_scan(tmp_path, monkeypatch, "--check") == 2
    assert "pkg__sub.json" in capsys.readouterr().err


def test_a_renamed_file_is_a_move_and_not_a_raise(tmp_path: Path, monkeypatch, capsys) -> None:
    """Pair a file that vanished with a new file that has exactly its counts, as one move."""
    make_package(tmp_path, ["pkg"], TWO_SHORT_NAMES)
    assert run_scan(tmp_path, monkeypatch, "--update-baseline", "--allow-raise") == 0
    (tmp_path / "pkg" / "sub" / "x.py").rename(tmp_path / "pkg" / "sub" / "y.py")
    capsys.readouterr()
    assert run_scan(tmp_path, monkeypatch, "--check") == 1
    output = capsys.readouterr().out
    assert "went up" not in output
    assert "pkg/sub/x.py -> pkg/sub/y.py" in output
    assert run_scan(tmp_path, monkeypatch, "--update-baseline") == 0
    assert run_scan(tmp_path, monkeypatch, "--check") == 0


def test_a_rename_that_adds_a_finding_is_still_a_raise() -> None:
    """Count a moved file as a raise when its counts don't match the vanished file's."""
    before = {"pkg/x.py": {"short-name": 2}}
    raised, _ = baseline_file.compare({"pkg/y.py": {"short-name": 3}}, before)
    assert raised == ["pkg/y.py short-name: baseline 0, now 3"]


def test_a_rename_without_ruff_carries_the_ruff_counts_along() -> None:
    """Move the old ruff counts to the new path, so a computer with ruff sees no raise later."""
    old_counts = {"pkg/x.py": {"short-name": 1, "line-too-long": 2}}
    plan = baseline_file.plan_update(
        {"pkg/y.py": {"short-name": 1}}, counted(old_counts), ruff_ran=False
    )
    assert plan.raised == []
    assert plan.counts == {"pkg/y.py": {"short-name": 1, "line-too-long": 2}}


def test_allow_raise_help_says_what_it_lets_through() -> None:
    """Describe --allow-raise as letting every raise through, since nothing limits it."""
    help_text = dict(scan.FLAGS)["--allow-raise"]
    assert "first baseline only" not in help_text


def test_a_json_file_that_isnt_counts_stops_the_scan(tmp_path: Path, monkeypatch, capsys) -> None:
    """Name a .json file in the baseline folder that holds something other than counts."""
    make_package(tmp_path, ["pkg"], ONE_SHORT_NAME)
    baseline_dir = tmp_path / ".readability" / "baseline"
    baseline_dir.mkdir(parents=True)
    (baseline_dir / "notes.json").write_text('["not", "counts"]\n', "utf-8")
    assert run_scan(tmp_path, monkeypatch, "--check") == 2
    assert "notes.json isn't a baseline file" in capsys.readouterr().err
    assert (baseline_dir / "notes.json").is_file()


def test_a_fixed_file_and_a_new_one_are_not_a_move(tmp_path: Path, monkeypatch, capsys) -> None:
    """Pair counts only with a path that's gone, so fixing one file can't excuse a new one."""
    make_package(tmp_path, ["pkg"], TWO_SHORT_NAMES)
    assert run_scan(tmp_path, monkeypatch, "--update-baseline", "--allow-raise") == 0
    make_package(tmp_path, ["pkg"], SHORT_NAME_MODULE)
    make_package(tmp_path, ["pkg"], TWO_SHORT_NAMES, path="pkg/sub/y.py")
    capsys.readouterr()
    assert run_scan(tmp_path, monkeypatch, "--update-baseline") == 1
    assert "Refusing to raise" in capsys.readouterr().out


def test_a_path_still_scanned_never_pairs() -> None:
    """Leave out of the pairing any old path the scan still read, even with no findings now."""
    before = {"pkg/x.py": {"short-name": 2}}
    now = {"pkg/y.py": {"short-name": 2}}
    raised, _ = baseline_file.compare(now, before, scanned=frozenset({"pkg/x.py", "pkg/y.py"}))
    assert raised == ["pkg/y.py short-name: baseline 0, now 2"]
    _, lowered = baseline_file.compare(now, before, scanned=frozenset({"pkg/y.py"}))
    assert lowered == ["pkg/x.py -> pkg/y.py: moved with the same counts"]
