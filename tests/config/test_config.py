"""Check that plainspoken finds and reads `.readability.toml` the way its docstring says."""
from __future__ import annotations

import io
from pathlib import Path

import pytest

from plainspoken import config as readability_config
from plainspoken.config import (
    CONFIG_NAME,
    DEFAULT_BASELINE,
    DEFAULT_GLOSSARY_HEADING,
    ConfigError,
    find_config,
    load_config,
    matches_any,
    read_config,
    report_unknown_keys,
)

FULL_CONFIG = """
[code]
folders = ["mypackage", "tools/build scripts"]
done_folders = ["mypackage/core"]
exclude = ["mypackage/vendored/**"]
tests = ["mypackage/tests", "./mypackage/checks/"]
baseline = "checks/counts"

[names]
glossary = { cfg = "settings", msg = "message" }
frozen = ["user_id", "created_at"]

[prose]
paths = ["*.md", "docs/**/*.md"]
exclude = ["stories"]
vale = false
keep_patterns = ["^Signed-off-by:", "^Tested-by:"]
banned_words = ["zorbly", "flim flam"]

[review]
gold_set = "docs/my gold set.md"

[gate]
enabled = false
"""


def make_repo(root: Path, config_text: str | None = None) -> Path:
    """Make a folder that looks like a git checkout, with a config in it when one is given."""
    root.mkdir(parents=True, exist_ok=True)
    (root / ".git").mkdir(exist_ok=True)
    if config_text is not None:
        (root / CONFIG_NAME).write_text(config_text, encoding="utf-8")
    return root


@pytest.fixture(autouse=True)
def forget_reported_keys():
    """Clear the unknown keys this process already reported, so each test starts fresh."""
    readability_config.reported_unknown_keys.clear()
    yield
    readability_config.reported_unknown_keys.clear()


def test_no_config_means_none(tmp_path):
    repo = make_repo(tmp_path / "plain repo")
    (repo / "notes.md").write_text("hello\n", encoding="utf-8")
    assert find_config(repo / "notes.md") is None
    assert load_config(repo / "notes.md") is None
    assert load_config(repo) is None


def test_finds_config_in_git_root_from_a_deep_file(tmp_path):
    repo = make_repo(tmp_path / "repo", "")
    deep = repo / "a" / "b"
    deep.mkdir(parents=True)
    (deep / "c.py").write_text("", encoding="utf-8")
    assert find_config(deep / "c.py") == (repo / CONFIG_NAME).resolve()


def test_new_file_in_a_folder_that_does_not_exist_yet(tmp_path):
    repo = make_repo(tmp_path / "repo", "")
    assert find_config(repo / "new folder" / "deeper" / "new.py") == (repo / CONFIG_NAME).resolve()


def test_stops_at_a_nested_git_root(tmp_path):
    outer = make_repo(tmp_path / "outer", "[gate]\nenabled = true\n")
    inner = make_repo(outer / "vendor" / "inner")
    (inner / "x.py").write_text("", encoding="utf-8")
    assert find_config(inner / "x.py") is None


def test_git_file_in_a_worktree_also_stops_the_search(tmp_path):
    outer = make_repo(tmp_path / "outer", "")
    worktree = outer / "worktrees" / "feature"
    worktree.mkdir(parents=True)
    (worktree / ".git").write_text("gitdir: ../../.git/worktrees/feature\n", encoding="utf-8")
    assert find_config(worktree / "x.py") is None


def test_config_in_a_subfolder_below_the_git_root_wins(tmp_path):
    repo = make_repo(tmp_path / "repo", "")
    package = repo / "package"
    package.mkdir()
    (package / CONFIG_NAME).write_text("", encoding="utf-8")
    assert find_config(package / "x.py") == (package / CONFIG_NAME).resolve()


def test_no_git_anywhere_walks_to_the_filesystem_root_without_error(tmp_path):
    folder = tmp_path / "loose"
    folder.mkdir()
    # Nothing above tmp_path should have a config, so the walk ends at the filesystem root.
    assert find_config(folder / "x.py") is None


def test_reads_every_key(tmp_path):
    repo = make_repo(tmp_path / "repo", FULL_CONFIG)
    readability = load_config(repo / "mypackage" / "x.py")
    assert readability is not None
    assert readability.root == repo.resolve()
    assert readability.code.folders == ("mypackage", "tools/build scripts")
    assert readability.code.done_folders == ("mypackage/core",)
    assert readability.code.exclude == ("mypackage/vendored/**",)
    assert readability.code.tests == ("mypackage/tests", "./mypackage/checks/")
    assert dict(readability.names.glossary) == {"cfg": "settings", "msg": "message"}
    assert readability.names.glossary_file is None
    assert readability.names.frozen == ("user_id", "created_at")
    assert readability.prose.paths == ("*.md", "docs/**/*.md")
    assert readability.prose.vale is False
    assert readability.code.baseline == "checks/counts"
    assert readability.prose.keep_patterns == ("^Signed-off-by:", "^Tested-by:")
    assert readability.prose.banned_words == ("zorbly", "flim flam")
    assert readability.review.gold_set == repo.resolve() / "docs" / "my gold set.md"
    assert readability.gate.enabled is False
    assert readability.unknown_keys == ()


def test_every_key_in_the_full_config_is_known(tmp_path, capsys):
    """Print no unknown-key warning for any key the docs list, including the newer ones."""
    read_config(make_repo(tmp_path / "repo", FULL_CONFIG) / CONFIG_NAME)
    assert capsys.readouterr().err == ""


def test_the_example_config_in_the_docs_has_only_known_keys(capsys):
    """Read docs/readability.example.toml cleanly, so the docs and the reader agree."""
    example = Path(__file__).resolve().parents[2] / "docs" / "readability.example.toml"
    readability = read_config(example)
    assert readability.unknown_keys == ()
    assert readability.prose.banned_words
    assert readability.review.gold_set is not None
    assert capsys.readouterr().err == ""


def test_defaults_when_the_file_is_empty(tmp_path):
    readability = read_config(make_repo(tmp_path / "repo", "") / CONFIG_NAME)
    assert readability.code.folders == ()
    assert readability.code.tests == ()
    assert dict(readability.names.glossary) == {}
    assert readability.names.glossary_heading == DEFAULT_GLOSSARY_HEADING
    assert readability.prose.paths == ()
    assert readability.prose.vale is True
    assert readability.code.baseline == DEFAULT_BASELINE
    assert readability.prose.keep_patterns == ()
    assert readability.prose.banned_words == ()
    assert readability.review.gold_set is None
    assert readability.gate.enabled is True


def test_config_is_frozen(tmp_path):
    readability = read_config(make_repo(tmp_path / "repo", FULL_CONFIG) / CONFIG_NAME)
    with pytest.raises(AttributeError):
        readability.gate = None
    with pytest.raises(TypeError):
        readability.names.glossary["new"] = "name"


def test_glossary_file_is_read_relative_to_the_config(tmp_path):
    text = '[names]\nglossary_file = "docs/style guide.md"\nglossary_heading = "## Short names"\n'
    readability = read_config(make_repo(tmp_path / "repo", text) / CONFIG_NAME)
    expected = (tmp_path / "repo" / "docs" / "style guide.md").resolve()
    assert readability.names.glossary_file == expected
    assert readability.names.glossary_heading == "## Short names"


def test_glossary_in_two_places_is_refused(tmp_path):
    text = '[names]\nglossary = { e = "error" }\nglossary_file = "GUIDE.md"\n'
    with pytest.raises(ConfigError, match="glossary_file"):
        read_config(make_repo(tmp_path / "repo", text) / CONFIG_NAME)


def test_bad_toml_gives_one_clear_line(tmp_path):
    config_path = make_repo(tmp_path / "repo", "[code]\nfolders = [\"a\"\n") / CONFIG_NAME
    with pytest.raises(ConfigError) as caught:
        read_config(config_path)
    message = str(caught.value)
    assert "\n" not in message
    assert str(config_path.resolve()) in message
    assert "isn't valid TOML" in message


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ('[code]\nfolders = "mypackage"\n', "[code] folders has to be a list of strings"),
        ("[code]\nexclude = [1]\n", "[code] exclude has to be a list of strings"),
        ('[prose]\nvale = "yes"\n', "[prose] vale has to be true or false"),
        ("[names]\nglossary = { e = 1 }\n", "[names] glossary has to be a table"),
        ("gate = 1\n", "gate has to be a table"),
        ("[code]\nbaseline = 3\n", "[code] baseline has to be a string"),
        ('[prose]\nkeep_patterns = "^X:"\n', "[prose] keep_patterns has to be a list of strings"),
        ('[prose]\nkeep_patterns = ["([bad"]\n', "isn't a valid regex"),
        ("[prose]\nbanned_words = [1]\n", "[prose] banned_words has to be a list of strings"),
        ('[prose]\nbanned_words = ["  "]\n', "[prose] banned_words has an empty entry"),
        ("[review]\ngold_set = 1\n", "[review] gold_set has to be a string"),
        ('[review]\ngold_set = ""\n', "[review] gold_set has to be a path"),
    ],
)
def test_wrong_types_name_the_key(tmp_path, text, problem):
    with pytest.raises(ConfigError, match=problem.replace("[", r"\[").replace("]", r"\]")):
        read_config(make_repo(tmp_path / "repo", text) / CONFIG_NAME)


def test_unknown_keys_warn_once_per_process(tmp_path, capsys):
    text = "[code]\nfolder = []\n\n[extras]\nx = 1\n"
    config_path = make_repo(tmp_path / "repo", text) / CONFIG_NAME
    readability = read_config(config_path)
    read_config(config_path)
    assert readability.unknown_keys == ("code.folder", "extras")
    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 2
    assert "unknown key code.folder" in lines[0]
    assert "unknown key extras" in lines[1]


def test_report_unknown_keys_writes_to_the_stream_given(tmp_path):
    readability = read_config(make_repo(tmp_path / "repo", "[gate]\nextra = 1\n") / CONFIG_NAME)
    readability_config.reported_unknown_keys.clear()
    stream = io.StringIO()
    report_unknown_keys(readability, stream)
    assert "gate.extra" in stream.getvalue()


def test_paths_with_spaces(tmp_path):
    repo = make_repo(tmp_path / "repo with spaces", FULL_CONFIG)
    script = repo / "tools" / "build scripts" / "make release.py"
    script.parent.mkdir(parents=True)
    script.write_text("", encoding="utf-8")
    readability = load_config(script)
    assert readability is not None
    assert readability.relative_path(script) == "tools/build scripts/make release.py"
    assert readability.is_code_path(script)
    assert not readability.is_code_path(repo / "tools" / "other.py")


def test_prose_paths_and_excludes(tmp_path):
    repo = make_repo(tmp_path / "repo", FULL_CONFIG)
    readability = read_config(repo / CONFIG_NAME)
    assert readability.is_prose_path(repo / "README.md")
    assert readability.is_prose_path(repo / "docs" / "a.md")
    assert readability.is_prose_path(repo / "docs" / "guides" / "b.md")
    assert not readability.is_prose_path(repo / "stories" / "chapter one.md")
    assert not readability.is_prose_path(repo / "notes" / "c.md")
    assert not readability.is_prose_path(tmp_path / "elsewhere.md")
    assert readability.is_prose_path("docs/a.md")


def test_code_exclude_and_relative_path_outside_root(tmp_path):
    repo = make_repo(tmp_path / "repo", FULL_CONFIG)
    readability = read_config(repo / CONFIG_NAME)
    assert readability.is_code_path(repo / "mypackage" / "x.py")
    assert not readability.is_code_path(repo / "mypackage" / "vendored" / "lib" / "y.py")
    assert readability.relative_path(tmp_path / "other" / "z.py") is None


@pytest.mark.parametrize(
    ("path", "pattern", "expected"),
    [
        ("README.md", "*.md", True),
        ("docs/a.md", "*.md", False),
        ("docs/a.md", "docs/**/*.md", True),
        ("docs/x/y/a.md", "docs/**/*.md", True),
        ("a.md", "**/*.md", True),
        ("deep/down/a.md", "**/*.md", True),
        ("stories/one/two.md", "stories", True),
        ("stories/one/two.md", "stories/**", True),
        ("stories-old/two.md", "stories", False),
        ("tools/build scripts/a.py", "tools/build scripts", True),
        ("a1.py", "a?.py", True),
        ("a/1.py", "a?.py", False),
        ("anything/at/all.py", ".", True),
        ("mypackage/x.py", "./mypackage/", True),
        ("my.package/x.py", "my.package", True),
        ("myXpackage/x.py", "my.package", False),
    ],
)
def test_glob_matching(path, pattern, expected):
    assert matches_any(path, [pattern]) is expected


@pytest.mark.parametrize(
    "baseline",
    ["/tmp/counts", "../outside", "inside/../../outside", "..\\\\outside", "C:/counts",
     "c:counts", "\\\\\\\\server\\\\share", "\\\\counts"],
)
def test_a_baseline_outside_the_repo_is_refused(tmp_path, baseline):
    """Refuse a [code] baseline that would make --update-baseline write outside the repo."""
    text = f'[code]\nbaseline = "{baseline}"\n'
    with pytest.raises(ConfigError, match=r"\[code\] baseline has to stay inside"):
        read_config(make_repo(tmp_path / "repo", text) / CONFIG_NAME)


@pytest.mark.parametrize(
    "entry",
    [
        "tests/*", "**/tests", "test[s]", ".", "../tests", "/tests", "a/../tests", "tests/.",
        "tests//unit", "tests/test_a.py", "tests\\unit", "..\\tests", "C:\\tests", "C:/tests",
    ],
)
def test_a_tests_entry_that_is_not_a_folder_in_the_repo_is_refused(tmp_path, entry):
    """Refuse anything in [code] tests that can never match a scanned folder, naming the entry."""
    text = f"[code]\ntests = ['{entry}']\n"
    with pytest.raises(ConfigError, match=r"\[code\] tests lists folders in the repo"):
        read_config(make_repo(tmp_path / "repo", text) / CONFIG_NAME)


@pytest.mark.parametrize("entry", ["tests", "./tests/", "pkg/tests", "end to end"])
def test_a_tests_folder_is_read(tmp_path, capsys, entry):
    """Read a plain folder in [code] tests, with no warning when [code] folders covers it."""
    text = f"[code]\nfolders = ['.']\ntests = ['{entry}']\n"
    readability = read_config(make_repo(tmp_path / "repo", text) / CONFIG_NAME)
    assert readability.code.tests == (entry,)
    assert capsys.readouterr().err == ""


def test_a_tests_folder_missing_from_folders_warns_once(tmp_path, capsys):
    """Warn once that a tests folder outside [code] folders is never scanned."""
    text = "[code]\nfolders = ['app']\ntests = ['tests', 'app/tests']\n"
    config_path = make_repo(tmp_path / "repo", text) / CONFIG_NAME
    read_config(config_path)
    read_config(config_path)
    warnings = capsys.readouterr().err.splitlines()
    assert len(warnings) == 1
    assert "'tests' in [code] tests but not in [code] folders" in warnings[0]


@pytest.mark.parametrize("baseline", [".readability/counts", "./counts", "tools/../counts"])
def test_a_baseline_inside_the_repo_is_read(tmp_path, baseline):
    text = f'[code]\nbaseline = "{baseline}"\n'
    readability = read_config(make_repo(tmp_path / "repo", text) / CONFIG_NAME)
    assert readability.code.baseline == baseline


def test_relative_posix_reads_inside_and_outside_a_folder(tmp_path):
    folder = tmp_path / "repo"
    (folder / "docs").mkdir(parents=True)
    assert readability_config.relative_posix(folder / "docs" / "a.md", folder) == "docs/a.md"
    assert readability_config.relative_posix(folder, folder) == "."
    assert readability_config.relative_posix(tmp_path / "other.md", folder) is None


def test_the_lint_walk_and_the_code_scan_share_one_skipped_folder_list():
    assert ".mypy_cache" in readability_config.SKIPPED_FOLDERS
    assert ".pytest_cache" in readability_config.SKIPPED_FOLDERS


def test_is_linted_path_takes_prose_files_and_python_in_code_folders(tmp_path):
    repo = make_repo(tmp_path / "repo", FULL_CONFIG)
    readability = read_config(repo / CONFIG_NAME)
    assert readability.is_linted_path(repo / "docs" / "a.md")
    assert readability.is_linted_path(repo / "mypackage" / "x.py")
    assert not readability.is_linted_path(repo / "mypackage" / "notes.txt")
    assert not readability.is_linted_path(repo / "notes" / "c.md")
    assert not readability.is_linted_path(tmp_path / "elsewhere.md")
