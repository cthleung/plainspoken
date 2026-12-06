"""Check the Vale runner: which files a bare run picks, its exit codes and how it reads Vale."""
from __future__ import annotations

import io
import json
import re
import shutil
from pathlib import Path

import pytest

from plainspoken.config import load_config
from plainspoken.prose import vale_runner

needs_vale = pytest.mark.skipif(shutil.which("vale") is None, reason="Vale isn't installed")

CONFIG_TEXT = """
[code]
folders = ["pkg"]

[prose]
paths = ["*.md", "docs/**/*.md"]
exclude = ["docs/fixtures"]
"""


def make_repo(folder: Path, config_text: str = CONFIG_TEXT) -> Path:
    """Write a small repo with a config, docs, code and an excluded fixtures folder."""
    (folder / ".git").mkdir(parents=True)
    (folder / ".readability.toml").write_text(config_text, encoding="utf-8")
    files = {
        "README.md": "Reads rows.\n",
        "docs/guide.md": "Explains the rows.\n",
        "docs/fixtures/bad.md": "`RETRY_LIMIT = 3` is new.\n",
        "pkg/rows.py": '"""Read rows."""\n',
        "pkg/notes.txt": "not linted\n",
        "other/loose.md": "not in the globs\n",
        ".venv/lib/site.md": "never walked\n",
    }
    for relative, text in files.items():
        path = folder / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return folder


def test_bare_run_lists_prose_files_and_python_in_code_folders(tmp_path):
    repo = make_repo(tmp_path)
    settings = load_config(repo)
    found = {path.relative_to(repo).as_posix() for path in vale_runner.list_repo_files(settings)}
    assert found == {"README.md", "docs/guide.md", "pkg/rows.py"}


def test_named_files_go_through_the_repo_filter(tmp_path):
    repo = make_repo(tmp_path)
    loose = tmp_path.parent / f"{tmp_path.name}-loose.md"
    loose.write_text("Outside any repo.\n", encoding="utf-8")
    named = [
        repo / "README.md",
        repo / "docs" / "fixtures" / "bad.md",
        repo / "other" / "loose.md",
        repo / "pkg" / "rows.py",
        loose,
    ]
    sorted_files = vale_runner.filter_named_files(named, configured_only=False)
    assert sorted_files.kept == [repo / "README.md", repo / "pkg" / "rows.py", loose]
    assert (sorted_files.left_out, sorted_files.unconfigured) == (2, 0)
    sorted_files = vale_runner.filter_named_files(named, configured_only=True)
    assert sorted_files.kept == [repo / "README.md", repo / "pkg" / "rows.py"]
    assert (sorted_files.left_out, sorted_files.unconfigured) == (2, 1)


def test_named_files_are_skipped_when_vale_is_off(tmp_path):
    repo = make_repo(tmp_path, CONFIG_TEXT + "vale = false\n")
    named = vale_runner.filter_named_files([repo / "README.md"], configured_only=False)
    assert named.kept == []
    assert named.left_out == 1


def test_named_files_are_grouped_by_their_repo_banned_words(tmp_path):
    repo = make_repo(tmp_path / "repo", CONFIG_TEXT + 'banned_words = ["zorbly"]\n')
    named = vale_runner.filter_named_files([repo / "README.md"], configured_only=True)
    assert named.by_banned_words == {("zorbly",): [repo / "README.md"]}


def test_banned_words_rule_matches_each_entry_as_a_literal_whole_word():
    rule = json.loads(vale_runner.build_banned_words_rule(("zorbly", "flim  flam", "a.b+c")))
    assert rule["level"] == "error" and rule["extends"] == "existence"
    assert rule["ignorecase"] is True
    tokens = [re.compile(token, re.IGNORECASE) for token in rule["tokens"]]
    assert tokens[0].search("A ZORBLY plan") and not tokens[0].search("zorblyish")
    assert tokens[1].search("flim\n flam") and not tokens[1].search("flimflam")
    assert tokens[2].search("see a.b+c here") and not tokens[2].search("aXb+c")


def test_configured_only_is_silent_when_no_config_covers_the_files(monkeypatch, capsys, tmp_path):
    (tmp_path / ".git").mkdir()
    loose = tmp_path / "notes.md"
    loose.write_text("`RETRY_LIMIT = 3` is new.\n", encoding="utf-8")
    monkeypatch.setattr(vale_runner, "find_vale", lambda: None)
    assert vale_runner.main(["--configured-only", str(loose)]) == 0
    assert capsys.readouterr() == ("", "")


def test_missing_vale_prints_one_line_and_exits_zero(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(vale_runner, "find_vale", lambda: None)
    assert vale_runner.main([str(tmp_path / "any.md")]) == 0
    output = capsys.readouterr()
    assert output.out.count("\n") == 1 and "Vale isn't installed" in output.out
    assert output.err == ""


def test_repo_without_config_has_nothing_to_lint(monkeypatch, capsys, tmp_path):
    (tmp_path / ".git").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(vale_runner, "find_vale", lambda: "vale")
    assert vale_runner.main([]) == 0
    assert "no .readability.toml" in capsys.readouterr().out


def test_vale_false_skips_the_run(monkeypatch, capsys, tmp_path):
    make_repo(tmp_path, CONFIG_TEXT + "vale = false\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(vale_runner, "find_vale", lambda: "vale")
    assert vale_runner.main([]) == 0
    assert "vale is false" in capsys.readouterr().out


def test_broken_config_exits_two(monkeypatch, capsys, tmp_path):
    make_repo(tmp_path, "[prose\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(vale_runner, "find_vale", lambda: "vale")
    assert vale_runner.main([]) == 2
    assert ".readability.toml" in capsys.readouterr().err


def test_settings_point_at_the_plugin_rules():
    settings = vale_runner.build_vale_settings()
    assert f"StylesPath = {vale_runner.STYLES_DIR.resolve().as_posix()}" in settings
    assert "BasedOnStyles = Plainspoken" in settings


def test_read_findings_names_files_the_way_they_were_passed():
    output = json.dumps(
        {
            "/abs/docs/a.md": [
                {
                    "Check": "Plainspoken.Dashes",
                    "Line": 3,
                    "Span": [5, 5],
                    "Severity": "error",
                    "Message": "Use a spaced hyphen.",
                    "Match": "x",
                }
            ]
        }
    )
    findings = vale_runner.read_findings(output, {"/abs/docs/a.md": "docs/a.md"})
    expected = vale_runner.ValeFinding(
        "docs/a.md", 3, 5, "error", "Plainspoken.Dashes", "Use a spaced hyphen.", "x"
    )
    assert findings == [expected]


def test_vale_error_json_becomes_one_reason():
    error_text = '{"Code": "E100", "Text": "argument \'a.md\' does not exist", "Line": 0}'
    assert vale_runner.read_vale_error(error_text) == "E100 argument 'a.md' does not exist"
    assert vale_runner.read_vale_error("plain failure\n") == "plain failure"


@needs_vale
def test_missing_file_is_an_error_instead_of_text_to_lint(tmp_path, capsys):
    assert vale_runner.main([str(tmp_path / "missing.md")]) == 2
    assert "can't find" in capsys.readouterr().err


def test_output_that_isnt_json_is_a_vale_error():
    with pytest.raises(vale_runner.ValeError):
        vale_runner.read_findings("not json", {})


@needs_vale
def test_warning_exits_zero_and_strict_exits_one(tmp_path, capsys):
    draft = tmp_path / "draft.md"
    draft.write_text("`RETRY_LIMIT = 3` is new.\n", encoding="utf-8")
    assert vale_runner.main([str(draft)]) == 0
    assert "TelegraphicIsNew" in capsys.readouterr().out
    assert vale_runner.main(["--strict", str(draft)]) == 1


@needs_vale
def test_error_level_finding_exits_one(tmp_path):
    draft = tmp_path / "draft.md"
    draft.write_text("This check is load-bearing.\n", encoding="utf-8")
    assert vale_runner.main([str(draft)]) == 1


@needs_vale
def test_suggestion_never_fails_a_run_even_with_strict(tmp_path, capsys):
    draft = tmp_path / "draft.md"
    draft.write_text("Run it in staging first. It takes about ten minutes.\n", encoding="utf-8")
    assert vale_runner.main([str(draft)]) == 0
    output = capsys.readouterr().out
    assert "| suggestion | Plainspoken.ChoppyRestart |" in output
    assert "0 error, 0 warning, 1 suggestion" in output
    assert vale_runner.main(["--strict", str(draft)]) == 0


def make_finding(level: str, rule: str) -> vale_runner.ValeFinding:
    """Return a finding at the top of a file with the given level and rule."""
    return vale_runner.ValeFinding("a.md", 1, 1, level, f"Plainspoken.{rule}", "message", "text")


def test_tally_counts_suggestions_only_when_there_are_some():
    findings = (make_finding("error", "Dashes"), make_finding("warning", "ChangelogVerb"))
    assert vale_runner.summarize_findings(findings) == (
        "plainspoken-prose: 1 error, 1 warning (ChangelogVerb 1, Dashes 1)."
    )
    findings += (make_finding("suggestion", "ChoppyRestart"),)
    tally = vale_runner.summarize_findings(findings)
    assert tally.startswith("plainspoken-prose: 1 error, 1 warning, 1 suggestion (")
    assert tally.endswith("(ChangelogVerb 1, ChoppyRestart 1, Dashes 1).")


@needs_vale
def test_pr_body_on_stdin(monkeypatch, capsys):
    body = "Closes #12.\n\n- It only reads files. It never writes a note.\n"
    monkeypatch.setattr("sys.stdin", io.StringIO(body))
    assert vale_runner.main(["--stdin", "--json"]) == 0
    findings = json.loads(capsys.readouterr().out)
    assert [(item["path"], item["line"], item["rule"]) for item in findings] == [
        ("<stdin>", 3, "Plainspoken.ChoppyRestart")
    ]


@needs_vale
def test_bare_run_lints_the_repo_and_skips_excluded_files(monkeypatch, capsys, tmp_path):
    repo = make_repo(tmp_path)
    (repo / "docs" / "guide.md").write_text("`RETRY_LIMIT = 3` is new.\n", encoding="utf-8")
    monkeypatch.chdir(repo)
    assert vale_runner.main([]) == 0
    output = capsys.readouterr().out
    assert "docs/guide.md:1:" in output
    assert "fixtures" not in output


@needs_vale
def test_repo_banned_words_fire_beside_the_shipped_rules(tmp_path, capsys):
    """Report a repo's own word, a phrase and a word with regex characters as errors in one run."""
    repo = make_repo(
        tmp_path / "repo", CONFIG_TEXT + 'banned_words = ["zorbly", "flim flam", "a.b+c"]\n'
    )
    (repo / "README.md").write_text(
        "The zorbly part is new. The Flim  Flam step uses a.b+c and axb+c.\n"
        "`RETRY_LIMIT = 3` is new.\n",
        encoding="utf-8",
    )
    (repo / "pkg" / "rows.py").write_text(
        'def run():\n    """Run the zorbly step.\n\n    It reads rows.\n    """\n', encoding="utf-8"
    )
    exit_code = vale_runner.main(["--json", str(repo / "README.md"), str(repo / "pkg" / "rows.py")])
    findings = json.loads(capsys.readouterr().out)
    repo_hits = sorted(
        (Path(item["path"]).name, item["matched"].lower(), item["level"])
        for item in findings if item["rule"] == "PlainspokenRepo.BannedWords"
    )
    assert repo_hits == [
        ("README.md", "a.b+c", "error"),
        ("README.md", "flim  flam", "error"),
        ("README.md", "zorbly", "error"),
        ("rows.py", "zorbly", "error"),
    ]
    assert any(item["rule"] == "Plainspoken.TelegraphicIsNew" for item in findings)
    assert exit_code == 1


@needs_vale
def test_banned_words_stay_in_their_own_repo(tmp_path, capsys):
    """Leave a word alone in a repo that doesn't ban it, even when it's named in the same run."""
    banning = make_repo(tmp_path / "one", CONFIG_TEXT + 'banned_words = ["zorbly"]\n')
    other = make_repo(tmp_path / "two")
    for repo in (banning, other):
        (repo / "README.md").write_text("The zorbly step reads rows.\n", encoding="utf-8")
    vale_runner.main(["--json", str(banning / "README.md"), str(other / "README.md")])
    findings = json.loads(capsys.readouterr().out)
    hits = [item["path"] for item in findings if item["rule"] == "PlainspokenRepo.BannedWords"]
    assert len(hits) == 1 and "one" in Path(hits[0]).parts


@needs_vale
def test_stdin_uses_the_banned_words_of_the_working_folder(monkeypatch, capsys, tmp_path):
    repo = make_repo(tmp_path / "repo", CONFIG_TEXT + 'banned_words = ["zorbly"]\n')
    monkeypatch.chdir(repo)
    monkeypatch.setattr("sys.stdin", io.StringIO("The zorbly step reads rows.\n"))
    assert vale_runner.main(["--stdin", "--json"]) == 1
    [finding] = json.loads(capsys.readouterr().out)
    assert (finding["rule"], finding["path"]) == ("PlainspokenRepo.BannedWords", "<stdin>")


@needs_vale
def test_named_files_the_config_leaves_out_are_counted(capsys, tmp_path):
    """Say how many named files were skipped, so a check that never ran doesn't look clean."""
    repo = make_repo(tmp_path / "repo")
    left_out = [repo / "docs" / "fixtures" / "bad.md", repo / "other" / "loose.md"]
    assert vale_runner.main([str(path) for path in left_out]) == 0
    output = capsys.readouterr()
    assert "skipped 2 files that .readability.toml leaves out" in output.err
    assert "0 findings" in output.out


@needs_vale
def test_a_batch_where_every_file_fails_still_raises(tmp_path, monkeypatch):
    """Raise the batch's error when no file passes alone, since the fault isn't one bad file."""
    files = []
    for name in ("one.md", "two.md"):
        path = tmp_path / name
        path.write_text("Text.\n", encoding="utf-8")
        files.append(path)

    def refuse(setup, arguments, stdin_text=None):
        raise vale_runner.ValeError("a rule won't load")

    monkeypatch.setattr(vale_runner, "run_vale_once", refuse)
    with pytest.raises(vale_runner.ValeError, match="won't load"):
        vale_runner.lint_paths(files)


STORY_CONFIG = """
[prose]
paths = ["**/*.md"]
exclude = ["stories/**"]
"""


def test_a_relative_name_is_read_from_the_working_folder(tmp_path, monkeypatch):
    """Judge `ch1.md` named from inside stories/ as stories/ch1.md, which the config excludes."""
    repo = make_repo(tmp_path / "repo", STORY_CONFIG)
    (repo / "stories").mkdir()
    (repo / "stories" / "ch1.md").write_text("`RETRY_LIMIT = 3` is new.\n", encoding="utf-8")
    (repo / "ch1.md").write_text("Reads rows.\n", encoding="utf-8")
    monkeypatch.chdir(repo / "stories")
    named = vale_runner.filter_named_files([Path("ch1.md")], configured_only=True)
    assert named.kept == []
    assert named.left_out == 1


@needs_vale
def test_a_relative_excluded_name_exits_zero(tmp_path, monkeypatch, capsys):
    repo = make_repo(tmp_path / "repo", STORY_CONFIG)
    (repo / "stories").mkdir()
    (repo / "stories" / "ch1.md").write_text("`RETRY_LIMIT = 3` is new.\n", encoding="utf-8")
    monkeypatch.chdir(repo / "stories")
    assert vale_runner.main(["--configured-only", "ch1.md"]) == 0
    assert "skipped 1 file that .readability.toml leaves out" in capsys.readouterr().err


@needs_vale
def test_a_bad_file_alone_in_its_batch_is_skipped(tmp_path, monkeypatch):
    """Skip a file Vale refuses even when it's the only one in its batch, keeping the others."""
    monkeypatch.setattr(vale_runner, "FILES_PER_RUN", 2)
    files = []
    for name in ("one.md", "two.md"):
        path = tmp_path / name
        path.write_text("`RETRY_LIMIT = 3` is new.\n", encoding="utf-8")
        files.append(path)
    bad = tmp_path / "bad.md"
    bad.write_text("---\ntitle: [unclosed\n---\nText.\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    run = vale_runner.lint_paths([*files, bad])
    assert {finding.path for finding in run.findings} == {"one.md", "two.md"}
    assert any("bad.md" in note and "skipped" in note for note in run.notes)


def test_the_run_raises_only_when_every_file_failed(tmp_path, monkeypatch):
    """Raise when no file in the whole run could be linted, and skip the bad ones otherwise."""
    monkeypatch.setattr(vale_runner, "FILES_PER_RUN", 1)
    files = []
    for name in ("good.md", "bad.md"):
        path = tmp_path / name
        path.write_text("Text.\n", encoding="utf-8")
        files.append(path)
    calls = []

    def run_once(setup, arguments, stdin_text=None):
        calls.append(arguments)
        if any(argument.endswith("bad.md") for argument in arguments):
            raise vale_runner.ValeError("front matter won't parse")
        return "{}", ""

    monkeypatch.setattr(vale_runner, "run_vale_once", run_once)
    run = vale_runner.lint_paths(files, vale="vale")
    assert len(calls) == 2, "a single-file batch is never linted twice"
    assert [note for note in run.notes if "bad.md" in note]

    def refuse(setup, arguments, stdin_text=None):
        raise vale_runner.ValeError("a rule won't load")

    monkeypatch.setattr(vale_runner, "run_vale_once", refuse)
    with pytest.raises(vale_runner.ValeError, match="won't load"):
        vale_runner.lint_paths(files, vale="vale")


def test_a_group_that_fails_keeps_the_other_groups_findings(tmp_path, monkeypatch):
    """Skip a repo whose only file Vale refuses, and still report the other repo's findings."""
    first = make_repo(tmp_path / "first")
    second = make_repo(tmp_path / "second", CONFIG_TEXT + 'banned_words = ["rows"]\n')
    (second / "README.md").write_text("---\ntitle: [unclosed\n---\n", encoding="utf-8")
    finding = json.dumps({str((first / "README.md").resolve()): [
        {"Line": 1, "Span": [1, 4], "Severity": "error", "Check": "Plainspoken.X", "Message": "m"}
    ]})

    def run_once(setup, arguments, stdin_text=None):
        if setup.banned_words:
            raise vale_runner.ValeError("front matter won't parse")
        return finding, ""

    monkeypatch.setattr(vale_runner, "run_vale_once", run_once)
    monkeypatch.setattr(vale_runner, "find_vale", lambda: "vale")
    monkeypatch.chdir(tmp_path)
    named = vale_runner.filter_named_files(
        [first / "README.md", second / "README.md"], configured_only=False
    )
    options = vale_runner.build_parser().parse_args([str(first / "README.md"),
                                                     str(second / "README.md")])
    run = vale_runner.lint_named(options)
    assert len(named.by_banned_words) == 2
    assert [finding.path for finding in run.findings] == ["first/README.md"]
    assert any("second/README.md" in note for note in run.notes)


def test_bare_run_skips_the_same_cache_folders_the_code_scan_does(tmp_path):
    repo = make_repo(tmp_path)
    cache = repo / "docs" / ".mypy_cache" / "notes.md"
    cache.parent.mkdir(parents=True)
    cache.write_text("Cached text.\n", encoding="utf-8")
    found = {path.relative_to(repo).as_posix() for path in vale_runner.list_repo_files(
        load_config(repo))}
    assert "docs/.mypy_cache/notes.md" not in found


def test_add_new_notes_shows_a_repeated_note_once():
    notes = ["first"]
    vale_runner.add_new_notes(notes, ["second", "first", "second", "third"])
    assert notes == ["first", "second", "third"]


def test_choose_repo_files_raises_the_reason_when_there_is_nothing_to_lint(tmp_path):
    (tmp_path / ".git").mkdir()
    with pytest.raises(vale_runner.NothingToLint, match="no .readability.toml"):
        vale_runner.choose_repo_files(tmp_path)
