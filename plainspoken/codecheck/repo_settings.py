"""Turn a repo's `.readability.toml` into the facts the code rules ask about.

The config file holds plain strings and globs, and the rules want a set of glossary names, the
package names a binding could hide and the folder each baseline file covers. Working those out once
here keeps every rule down to the one parsed file it's handed.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from plainspoken.config import (
    DEFAULT_BASELINE,
    GLOB_CHARACTERS,
    ConfigError,
    ReadabilityConfig,
    matches_any,
)

PYTHON_SUFFIX = ".py"
# A line under the glossary table can name the short names that stay, because they're the standard
# word (like `pid` or `url`), and those names never get flagged.
STAY_LINE_START = "These stay"
BACKTICKED = re.compile(r"`([^`]+)`")


class GlossaryError(ValueError):
    """Say that the markdown glossary a config points at can't be read, in one line."""


@dataclass(frozen=True)
class CodeSettings:
    """Hold what the code rules need from one repo's config, with paths taken from its root.

    `readability` is None for source checked in memory with no config, which the tests use.
    """

    root: Path
    folders: tuple[str, ...] = ()
    done_folders: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    tests: tuple[str, ...] = ()
    glossary: frozenset[str] = frozenset()
    frozen: frozenset[str] = frozenset()
    package_names: frozenset[str] = frozenset()
    baseline_dir: Path = field(default=Path(DEFAULT_BASELINE))
    readability: ReadabilityConfig | None = None

    def is_checked(self, path: str) -> bool:
        """Say whether a root-relative posix path is a Python file the code rules cover."""
        if not path.endswith(PYTHON_SUFFIX):
            return False
        return matches_any(path, self.folders) and not matches_any(path, self.exclude)

    def is_done(self, path: str) -> bool:
        """Say whether a path sits in a done folder, where any new finding blocks."""
        return matches_any(path, self.done_folders)

    def folder_of(self, path: str) -> str:
        """Return the configured folder a path sits in, or "" for one only a glob covers.

        The longest folder wins, so a file in `tools/build` goes with that folder and not with
        `tools` when both are listed.
        """
        return find_longest_folder(path, plain_folders(self.folders))

    def split_tests_path(self, path: str) -> tuple[str, str]:
        """Return the tests folder a path sits in and the folder inside it, or ("", "") for code.

        A file right inside a tests folder has no inner folder, so `tests/conftest.py` gives
        ("tests", "") and `tests/unit/test_app.py` gives ("tests", "unit"). The longest tests
        folder wins when they nest.
        """
        tests_folder = find_longest_folder(path, self.tests)
        if not tests_folder:
            return "", ""
        inner, _, rest = path[len(tests_folder) + 1:].partition("/")
        return tests_folder, inner if rest else ""

    def is_test_path(self, path: str) -> bool:
        """Say whether a path sits in one of the tests folders."""
        return bool(find_longest_folder(path, self.tests))


def find_longest_folder(path: str, folders: tuple[str, ...] | list[str]) -> str:
    """Return the longest of the folders that a path sits in, or "" when it's in none of them."""
    best = ""
    for folder in folders:
        if path.startswith(folder + "/") and len(folder) > len(best):
            best = folder
    return best


def has_glob(pattern: str) -> bool:
    """Say whether a config entry is a glob, as opposed to a plain folder or file path."""
    return bool(GLOB_CHARACTERS.intersection(pattern))


def clean_entry(entry: str) -> str:
    """Return a config path with forward slashes and no leading "./" or trailing slash."""
    return entry.strip().replace("\\", "/").removeprefix("./").rstrip("/")


def plain_folders(entries: tuple[str, ...]) -> list[str]:
    """Return the config entries that name a folder or file outright, cleaned up.

    An entry of "." means the whole repo, which has no folder of its own, so its files go with
    the ones only a glob covers.
    """
    cleaned = [clean_entry(entry) for entry in entries if not has_glob(entry)]
    return [entry for entry in cleaned if entry not in ("", ".")]


def list_package_names(entries: tuple[str, ...]) -> frozenset[str]:
    """Return the importable package names the scanned folders give, like `mypackage`.

    A folder like `build scripts` can't be imported, so it gives no package name.
    """
    names = set()
    for folder in plain_folders(entries):
        name = folder.rsplit("/", 1)[-1]
        if name.isidentifier():
            names.add(name)
    return frozenset(names)


@lru_cache(maxsize=None)
def read_glossary_file(glossary_path: Path, heading: str) -> frozenset[str]:
    """Return the short names a markdown glossary table lists, minus the ones it says stay.

    The table sits under the heading and runs to the next heading, and each row's first column
    holds the short names in backticks. An empty result raises GlossaryError, because a glossary
    that silently came back empty would make every scan look clean.
    """
    try:
        text = glossary_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise GlossaryError(f"plainspoken: can't read the glossary {glossary_path}: {error}")
    names: set[str] = set()
    staying: set[str] = set()
    for row in read_section(text, heading, glossary_path):
        if row.startswith("|"):
            names.update(BACKTICKED.findall(row.split("|")[1]))
        elif row.startswith(STAY_LINE_START):
            staying.update(word.strip("*") for word in BACKTICKED.findall(row))
    if not names:
        raise GlossaryError(f"plainspoken: no glossary table under '{heading}' in {glossary_path}")
    return frozenset(names - staying)


def read_section(text: str, heading: str, glossary_path: Path) -> list[str]:
    """Return the stripped lines under the first heading that starts with `heading`."""
    section: list[str] = []
    inside = False
    for row in text.splitlines():
        if not inside and row.startswith(heading):
            inside = True
        elif inside and row.startswith("#"):
            break
        elif inside:
            section.append(row.strip())
    if not inside:
        raise GlossaryError(f"plainspoken: {glossary_path} has no heading starting '{heading}'")
    return section


def load_glossary(readability: ReadabilityConfig) -> frozenset[str]:
    """Return the config's glossary names, from its own table or from the markdown file it names."""
    names = readability.names
    if names.glossary_file is not None:
        return read_glossary_file(names.glossary_file.resolve(), names.glossary_heading)
    return frozenset(names.glossary)


def find_baseline_dir(readability: ReadabilityConfig) -> Path:
    """Return the folder that holds the ratchet's baseline files, from `[code] baseline`.

    The config fills in `.readability/baseline` when the key isn't there, and the path is read
    from the config's folder. The config only checks the text, so a symlink that leads out of the
    repo is caught here, before the ratchet writes or deletes anything through it.
    """
    baseline_dir = readability.root / clean_entry(readability.code.baseline or DEFAULT_BASELINE)
    if not baseline_dir.resolve().is_relative_to(readability.root.resolve()):
        raise ConfigError(
            f"plainspoken: [code] baseline leads outside the repo through a link: {baseline_dir}"
        )
    return baseline_dir


def read_code_settings(readability: ReadabilityConfig) -> CodeSettings:
    """Build the code settings for one repo's loaded config."""
    frozen = frozenset(readability.names.frozen)
    return CodeSettings(
        root=readability.root,
        folders=tuple(clean_entry(entry) for entry in readability.code.folders),
        done_folders=tuple(clean_entry(entry) for entry in readability.code.done_folders),
        exclude=readability.code.exclude,
        tests=tuple(clean_entry(entry) for entry in readability.code.tests),
        glossary=load_glossary(readability) - frozen,
        frozen=frozen,
        package_names=list_package_names(readability.code.folders),
        baseline_dir=find_baseline_dir(readability),
        readability=readability,
    )


def make_memory_settings(root: Path | None = None, **overrides: object) -> CodeSettings:
    """Build settings for source checked in memory, rooted at a folder or the working folder."""
    return CodeSettings(root=(root or Path.cwd()).resolve(), **overrides)
