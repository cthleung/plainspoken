"""Find and read a repo's `.readability.toml`, the file that turns plainspoken on for that repo.

The plugin is installed for the whole account, so its hooks run in every repo. A repo with no
`.readability.toml` gets nothing at all: `load_config` returns None and every caller stops there.
This module only uses the standard library, because the edit hook imports it before every edit
in every repo and it has to stay quick.

The file has five tables, and every key is optional:

    [code]
    folders = ["mypackage", "tools/build scripts"]  # folders the code scanner reads
    done_folders = ["mypackage/core"]  # clean folders, where any new finding blocks
    exclude = ["mypackage/vendored/**"]  # globs the scanner skips
    tests = ["tests"]  # scanned folders that hold tests, checked apart from the code
    baseline = ".readability/baseline"  # the folder in the repo that holds the ratchet's counts

    [names]
    glossary = { cfg = "settings", msg = "message" }  # short name and what it becomes
    # or read the glossary from a markdown table under a heading instead:
    # glossary_file = "CONTRIBUTING.md"
    # glossary_heading = "### Rename glossary"
    frozen = ["user_id", "created_at"]  # names other programs read, which never change

    [prose]
    paths = ["*.md", "docs/**/*.md"]  # globs the Vale rules lint
    exclude = ["stories/**"]  # globs left alone, such as a fiction folder
    vale = true  # false turns the Vale pass off
    keep_patterns = ["^Signed-off-by:"]  # regexes for lines the edit pass leaves exact
    banned_words = ["synergy"]  # words or phrases this repo's prose must never use
    long_sentence_words = 40  # the most words in one sentence, and 0 turns that rule off

    [review]
    gold_set = "docs/style gold set.md"  # the reviewer's gold set, instead of the plugin's

    [gate]
    enabled = true  # false lets every edit through

Paths and globs are relative to the folder that holds the config, always use forward slashes, and
may contain spaces. In a glob, `*` matches inside one folder or file name, `?` matches one
character, and `**` matches zero or more folders, so `docs/**/*.md` matches
`docs/a.md` as well as `docs/guides/b.md`. A glob that matches a folder also matches everything
inside it, so `stories` and `stories/**` exclude the same files.

A broken file raises `ConfigError` with one line that names the file and the problem, and a key
this module doesn't know prints one warning line to stderr, once per process.
"""
from __future__ import annotations

import re
import sys
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import TextIO

CONFIG_NAME = ".readability.toml"
DEFAULT_GLOSSARY_HEADING = "### Rename glossary"
DEFAULT_BASELINE = ".readability/baseline"
# The most words LongSentence allows in one sentence, which suits technical prose.
DEFAULT_LONG_SENTENCE_WORDS = 40
# Folders no scan or lint should walk into, even when a config lists the whole repo as `.`.
SKIPPED_FOLDERS = frozenset({
    "__pycache__", ".git", ".venv", "venv", "node_modules", ".tox", ".mypy_cache", ".ruff_cache",
    ".pytest_cache",
})
# The characters that make a config entry a glob instead of a plain folder or file path.
GLOB_CHARACTERS = frozenset("*?[")
# A made-up file name, for asking whether `[code] folders` covers the files in a tests folder.
UNSCANNED_PROBE = "test_any.py"
# The Vale rules read Markdown and Python files, and nothing else.
LINTED_SUFFIXES = (".md", ".py")

KNOWN_KEYS = {
    "code": {"folders", "done_folders", "exclude", "tests", "baseline"},
    "names": {"glossary", "glossary_file", "glossary_heading", "frozen"},
    "prose": {
        "paths", "exclude", "vale", "keep_patterns", "banned_words", "long_sentence_words",
    },
    "review": {"gold_set"},
    "gate": {"enabled"},
}

# Each unknown key is reported once per process, because the scanner can load the same config
# for every file it reads and one warning per file would bury the real output.
reported_unknown_keys: set[tuple[str, str]] = set()


class ConfigError(ValueError):
    """Say that a `.readability.toml` can't be used, in one line that names the file."""


def make_empty_glossary() -> Mapping[str, str]:
    """Return an empty glossary that nobody can change by accident."""
    return MappingProxyType({})


@dataclass(frozen=True)
class CodeConfig:
    """Hold the `[code]` table: which folders the scanner reads and which ones are fully clean.

    `tests` names the scanned folders that hold tests, and `baseline` is the folder for the
    ratchet's counts, both relative to the config's folder.
    """

    folders: tuple[str, ...] = ()
    done_folders: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    tests: tuple[str, ...] = ()
    baseline: str = DEFAULT_BASELINE


@dataclass(frozen=True)
class NamesConfig:
    """Hold the `[names]` table: the rename glossary and the names that never change.

    The glossary comes from the config itself or from a markdown file, never both. When it comes
    from a file, `glossary` stays empty and the code scanner reads the table under
    `glossary_heading` in `glossary_file` itself.
    """

    glossary: Mapping[str, str] = field(default_factory=make_empty_glossary)
    glossary_file: Path | None = None
    glossary_heading: str = DEFAULT_GLOSSARY_HEADING
    frozen: tuple[str, ...] = ()


@dataclass(frozen=True)
class ProseConfig:
    """Hold the `[prose]` table: which files the Vale rules lint and which ones they skip.

    `keep_patterns` are regular expressions for lines the edit pass must leave exactly as they
    are, and `banned_words` are words or phrases this repo bans on top of the shipped rules.
    `long_sentence_words` is the most words LongSentence allows in a sentence, and 0 turns that
    rule off.
    """

    paths: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    vale: bool = True
    keep_patterns: tuple[str, ...] = ()
    banned_words: tuple[str, ...] = ()
    long_sentence_words: int = DEFAULT_LONG_SENTENCE_WORDS


@dataclass(frozen=True)
class ReviewConfig:
    """Hold the `[review]` table, which can point the reviewer's blind test at the repo's gold set.

    `gold_set` is already joined to the config's folder, and None means the plugin's own gold set.
    """

    gold_set: Path | None = None


@dataclass(frozen=True)
class GateConfig:
    """Hold the `[gate]` table, which says whether the edit gate checks this repo's edits."""

    enabled: bool = True


@dataclass(frozen=True)
class ReadabilityConfig:
    """Hold one repo's settings, with the file they came from and the folder they're relative to."""

    path: Path
    root: Path
    code: CodeConfig = field(default_factory=CodeConfig)
    names: NamesConfig = field(default_factory=NamesConfig)
    prose: ProseConfig = field(default_factory=ProseConfig)
    review: ReviewConfig = field(default_factory=ReviewConfig)
    gate: GateConfig = field(default_factory=GateConfig)
    unknown_keys: tuple[str, ...] = ()

    def relative_path(self, path: str | Path) -> str | None:
        """Return a path relative to the config's folder with forward slashes, or None outside it.

        A relative path is read from the config's folder, so callers can pass either kind.
        """
        absolute = Path(path)
        if not absolute.is_absolute():
            absolute = self.root / absolute
        return relative_posix(absolute, self.root)

    def is_code_path(self, path: str | Path) -> bool:
        """Say whether the code scanner reads this file, because it's in a `[code]` folder."""
        relative = self.relative_path(path)
        if relative is None:
            return False
        in_folder = matches_any(relative, self.code.folders)
        return in_folder and not matches_any(relative, self.code.exclude)

    def is_prose_path(self, path: str | Path) -> bool:
        """Say whether the Vale rules lint this file, because a `[prose]` glob matches it."""
        relative = self.relative_path(path)
        if relative is None:
            return False
        in_paths = matches_any(relative, self.prose.paths)
        return in_paths and not matches_any(relative, self.prose.exclude)

    def is_linted_path(self, path: str | Path) -> bool:
        """Say whether this config has the Vale rules lint the file.

        That covers the `[prose]` files and the Python files in the `[code]` folders, because
        their docstrings and comments are prose too. The `[prose]` excludes apply to both, so a
        fixtures folder or a fiction folder stays out.
        """
        if Path(path).suffix not in LINTED_SUFFIXES:
            return False
        relative = self.relative_path(path)
        if relative is None or matches_any(relative, self.prose.exclude):
            return False
        is_python_prose = Path(path).suffix == ".py" and self.is_code_path(path)
        return self.is_prose_path(path) or is_python_prose


def relative_posix(path: str | Path, folder: str | Path) -> str | None:
    """Return a path relative to a folder in posix form, or None when it sits outside the folder."""
    try:
        return Path(path).resolve().relative_to(Path(folder).resolve()).as_posix()
    except ValueError:
        return None


def translate_glob(pattern: str) -> re.Pattern[str]:
    """Turn one of the config's globs into a regular expression for a whole relative path.

    Python 3.11 has no glob matcher for whole paths (`PurePath.full_match` arrived in 3.13), and
    `fnmatch` lets `*` cross folders, so this one is written out here.
    """
    cleaned = pattern.strip().replace("\\", "/").removeprefix("./").rstrip("/")
    if cleaned in ("", "."):
        return re.compile(r".*")
    pieces = []
    position = 0
    while position < len(cleaned):
        if cleaned.startswith("**/", position):
            pieces.append(r"(?:.*/)?")
            position += 3
        elif cleaned.startswith("**", position):
            pieces.append(r".*")
            position += 2
        elif cleaned[position] == "*":
            pieces.append(r"[^/]*")
            position += 1
        elif cleaned[position] == "?":
            pieces.append(r"[^/]")
            position += 1
        else:
            pieces.append(re.escape(cleaned[position]))
            position += 1
    # The tail lets a glob that names a folder match everything inside that folder too.
    return re.compile("".join(pieces) + r"(?:/.*)?")


def matches_any(relative_path: str, patterns: tuple[str, ...] | list[str]) -> bool:
    """Say whether a relative path with forward slashes matches any of the config's globs."""
    return any(translate_glob(pattern).fullmatch(relative_path) for pattern in patterns)


def find_config(start_path: str | Path) -> Path | None:
    """Return the nearest `.readability.toml` at or above a file or folder, or None.

    The search stops at the first folder that has a `.git` in it, so a config in a parent folder
    never reaches a separate repo nested inside it. That `.git` is a folder in a normal checkout
    and a file in a worktree. A file that doesn't exist yet (a new file being written) is looked up
    from the nearest folder above it that does exist.
    """
    start = Path(start_path).resolve()
    folder = start if start.is_dir() else start.parent
    while not folder.exists() and folder.parent != folder:
        folder = folder.parent
    while True:
        candidate = folder / CONFIG_NAME
        if candidate.is_file():
            return candidate
        if (folder / ".git").exists() or folder.parent == folder:
            return None
        folder = folder.parent


def load_config(start_path: str | Path) -> ReadabilityConfig | None:
    """Return the settings for the repo a file or folder is in, or None when it has no config.

    Passing the `.readability.toml` itself reads that file. A broken file raises `ConfigError`.
    """
    start = Path(start_path)
    if start.name == CONFIG_NAME and start.is_file():
        config_path: Path | None = start
    else:
        config_path = find_config(start)
    if config_path is None:
        return None
    return read_config(config_path)


def read_config(config_path: str | Path) -> ReadabilityConfig:
    """Read one `.readability.toml` and check every value, raising `ConfigError` on a bad one."""
    path = Path(config_path).resolve()
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise ConfigError(f"plainspoken: can't read {path}: {error}") from error
    try:
        tables = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"plainspoken: {path} isn't valid TOML: {error}") from error
    reader = TableReader(path, tables)
    readability = ReadabilityConfig(
        path=path,
        root=path.parent,
        code=read_code_table(reader),
        names=read_names_table(reader),
        prose=read_prose_table(reader),
        review=read_review_table(reader),
        gate=GateConfig(enabled=reader.read_bool("gate", "enabled", default=True)),
        unknown_keys=list_unknown_keys(tables),
    )
    report_unknown_keys(readability)
    report_unscanned_tests(readability)
    return readability


def read_code_table(reader: TableReader) -> CodeConfig:
    """Build the `[code]` settings from the parsed file, refusing a baseline outside the repo.

    `--update-baseline` writes and deletes files in the baseline folder, so a config in a cloned
    repo mustn't be able to point it anywhere else on the computer. A tests entry has to name a
    folder, because each folder inside it gets its own baseline file and a glob has no such folder.
    """
    baseline = reader.read_string("code", "baseline") or DEFAULT_BASELINE
    if not stays_inside(baseline):
        raise reader.fail(
            f"[code] baseline has to stay inside the repo, and {baseline!r} doesn't"
        )
    tests = reader.read_strings("code", "tests")
    for entry in tests:
        if not is_plain_folder(entry):
            raise reader.fail(f"[code] tests lists folders in the repo, and {entry!r} isn't one")
    return CodeConfig(
        folders=reader.read_strings("code", "folders"),
        done_folders=reader.read_strings("code", "done_folders"),
        exclude=reader.read_strings("code", "exclude"),
        tests=tests,
        baseline=baseline,
    )


def is_plain_folder(entry: str) -> bool:
    """Say whether a config entry names one folder in the repo, written the one way it's matched.

    Paths are matched as text with forward slashes, so a backslash, a glob, an empty part, a `.`
    or `..` part, or a `.py` file would never line up with a scanned path. A leading `./` and a
    trailing slash are fine, since every entry is cleaned of those before it's used.
    """
    cleaned = entry.strip().removeprefix("./").rstrip("/")
    if "\\" in cleaned or GLOB_CHARACTERS.intersection(cleaned) or cleaned.endswith(".py"):
        return False
    return stays_inside(cleaned) and all(
        part not in ("", ".", "..") for part in cleaned.split("/")
    )


def stays_inside(relative: str) -> bool:
    """Say whether a config path names a folder below the config's folder, judged from its text.

    The config's own folder doesn't count, because the baseline's clean-up would then reach files
    at the top of the repo. Backslashes count as folder breaks, so a Windows path like
    `..\\counts` or `C:\\counts` is caught on every system, and so is a drive letter or a path
    that starts at a root.
    """
    cleaned = relative.strip().replace("\\", "/")
    if cleaned.startswith("/") or re.match(r"[A-Za-z]:", cleaned):
        return False
    depth = 0
    for part in cleaned.split("/"):
        if part == "..":
            depth -= 1
        elif part not in ("", "."):
            depth += 1
        if depth < 0:
            return False
    return depth > 0


def read_names_table(reader: TableReader) -> NamesConfig:
    """Build the `[names]` settings, refusing a file that gives the glossary in two places."""
    names = reader.read_table("names")
    if "glossary" in names and "glossary_file" in names:
        raise reader.fail("[names] has both glossary and glossary_file, so pick one")
    glossary_file = reader.read_string("names", "glossary_file")
    heading = reader.read_string("names", "glossary_heading")
    return NamesConfig(
        glossary=reader.read_glossary(),
        glossary_file=reader.path.parent / glossary_file if glossary_file else None,
        glossary_heading=heading or DEFAULT_GLOSSARY_HEADING,
        frozen=reader.read_strings("names", "frozen"),
    )


def read_prose_table(reader: TableReader) -> ProseConfig:
    """Build the `[prose]` settings, refusing a keep pattern that won't compile.

    A banned word that is empty or only spaces is refused too, because it would match everywhere,
    and so is a negative word cap for long sentences.
    """
    keep_patterns = reader.read_strings("prose", "keep_patterns")
    for pattern in keep_patterns:
        try:
            re.compile(pattern)
        except re.error as error:
            raise reader.fail(
                f"[prose] keep_patterns has {pattern!r}, which isn't a valid regex: {error}"
            ) from error
    banned_words = reader.read_strings("prose", "banned_words")
    if any(not word.strip() for word in banned_words):
        raise reader.fail("[prose] banned_words has an empty entry")
    return ProseConfig(
        paths=reader.read_strings("prose", "paths"),
        exclude=reader.read_strings("prose", "exclude"),
        vale=reader.read_bool("prose", "vale", default=True),
        keep_patterns=keep_patterns,
        banned_words=tuple(word.strip() for word in banned_words),
        long_sentence_words=reader.read_count(
            "prose", "long_sentence_words", default=DEFAULT_LONG_SENTENCE_WORDS
        ),
    )


def read_review_table(reader: TableReader) -> ReviewConfig:
    """Build the `[review]` settings, joining the gold set's path to the config's folder.

    Whether the file exists is left to the gold-set tool, because this module runs before every
    edit and only checks types.
    """
    if "gold_set" not in reader.read_table("review"):
        return ReviewConfig()
    gold_set = reader.read_string("review", "gold_set")
    if not gold_set:
        raise reader.fail("[review] gold_set has to be a path")
    return ReviewConfig(gold_set=reader.path.parent / gold_set)


def list_unknown_keys(tables: dict) -> tuple[str, ...]:
    """Return every table or key the file has that this module doesn't know, as `table.key`."""
    unknown = []
    for table_name, table in tables.items():
        if table_name not in KNOWN_KEYS:
            unknown.append(table_name)
        elif isinstance(table, dict):
            unknown.extend(
                f"{table_name}.{key}" for key in table if key not in KNOWN_KEYS[table_name]
            )
    return tuple(unknown)


def report_unknown_keys(readability: ReadabilityConfig, stream: TextIO | None = None) -> None:
    """Print one warning line for each unknown key, skipping any this process already reported."""
    output = stream or sys.stderr
    for key in readability.unknown_keys:
        seen = (str(readability.path), key)
        if seen in reported_unknown_keys:
            continue
        reported_unknown_keys.add(seen)
        print(f"plainspoken: {readability.path} has an unknown key {key}, so it was ignored",
              file=output)


def report_unscanned_tests(readability: ReadabilityConfig, stream: TextIO | None = None) -> None:
    """Print one warning line for each tests folder that `[code] folders` doesn't cover.

    The scanner only reads the folders in `folders`, so a tests folder missing from it is never
    scanned and the setting does nothing for it. Like an unknown key, each one is reported once per
    process.
    """
    output = stream or sys.stderr
    for entry in readability.code.tests:
        cleaned = entry.strip().removeprefix("./").rstrip("/")
        seen = (str(readability.path), f"code.tests.{cleaned}")
        if matches_any(f"{cleaned}/{UNSCANNED_PROBE}", readability.code.folders):
            continue
        if seen in reported_unknown_keys:
            continue
        reported_unknown_keys.add(seen)
        print(f"plainspoken: {readability.path} has {cleaned!r} in [code] tests but not in "
              "[code] folders, so it isn't scanned", file=output)


@dataclass(frozen=True)
class TableReader:
    """Read typed values out of the parsed file, so every error message names the same file."""

    path: Path
    tables: dict

    def fail(self, problem: str) -> ConfigError:
        """Return the one-line error for a problem in this file."""
        return ConfigError(f"plainspoken: {self.path}: {problem}")

    def read_table(self, table_name: str) -> dict:
        """Return one table, or an empty one when the file leaves it out."""
        table = self.tables.get(table_name, {})
        if not isinstance(table, dict):
            raise self.fail(f"{table_name} has to be a table like [{table_name}]")
        return table

    def read_strings(self, table_name: str, key: str) -> tuple[str, ...]:
        """Return a list of strings as a tuple, or an empty tuple when the key isn't there."""
        value = self.read_table(table_name).get(key, [])
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise self.fail(f"[{table_name}] {key} has to be a list of strings")
        return tuple(value)

    def read_string(self, table_name: str, key: str) -> str:
        """Return one string, or an empty string when the key isn't there."""
        value = self.read_table(table_name).get(key, "")
        if not isinstance(value, str):
            raise self.fail(f"[{table_name}] {key} has to be a string")
        return value

    def read_bool(self, table_name: str, key: str, default: bool) -> bool:
        """Return true or false, or the default when the key isn't there."""
        value = self.read_table(table_name).get(key, default)
        if not isinstance(value, bool):
            raise self.fail(f"[{table_name}] {key} has to be true or false")
        return value

    def read_count(self, table_name: str, key: str, default: int) -> int:
        """Return a whole number of 0 or more, or the default when the key isn't there.

        TOML's true and false are refused, because Python counts them as the numbers 1 and 0.
        """
        value = self.read_table(table_name).get(key, default)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise self.fail(f"[{table_name}] {key} has to be a whole number of 0 or more")
        return value

    def read_glossary(self) -> Mapping[str, str]:
        """Return the `[names] glossary` table of short name to new name, as a read-only mapping."""
        glossary = self.read_table("names").get("glossary", {})
        if not isinstance(glossary, dict) or not all(
            isinstance(new_name, str) for new_name in glossary.values()
        ):
            raise self.fail("[names] glossary has to be a table of short name = \"new name\"")
        return MappingProxyType(dict(glossary))
