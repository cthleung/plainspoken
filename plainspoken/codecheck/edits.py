"""Rebuild every file an editor's tool call would change, whole and in memory.

Claude Code, Copilot and Codex each describe an edit differently: a Write's new content, an Edit's
old and new strings, a MultiEdit's list of them, or an apply_patch patch. Each comes with its own
field names, and Copilot can send its arguments as a JSON string. This module reads all of them
and gives back each changed file's source before and after, so the scanner can compare the two.
Each file is judged with the `.readability.toml` of the repo it sits in, and a file no config
covers, or one outside the config's code folders, is left out.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from plainspoken.codecheck.patching import (
    ADD,
    BEGIN_MARK,
    DELETE,
    PatchError,
    PatchFile,
    apply_hunks,
    parse_patch,
)
from plainspoken.codecheck.repo_settings import PYTHON_SUFFIX, CodeSettings, read_code_settings
from plainspoken.codecheck.verdict import FileVersions
from plainspoken.config import ConfigError, ReadabilityConfig, find_config, read_config

PATH_KEYS = ("file_path", "filePath", "path")
OLD_KEYS = ("old_string", "oldString", "old_str", "oldText")
NEW_KEYS = ("new_string", "newString", "new_str", "newText")
CONTENT_KEYS = ("content", "file_text")
PATCH_KEYS = ("command", "input", "patch")
REPLACE_ALL_KEYS = ("replace_all", "replaceAll")

WRITE = "write"
REPLACE = "replace"
PATCH = "patch"

@dataclass(frozen=True)
class RepoFile:
    """Name one file by the repo root its config sits in and its posix path from that root."""

    root: Path
    path: str

    def full_path(self) -> Path:
        """Return the file's full path on disk."""
        return self.root / self.path


@dataclass
class SettingsFinder:
    """Find and remember the code settings for the repo each edited file sits in.

    The hook already loaded the config for the file the tool call names, and a patch can touch
    files in other repos, so each config is read once and kept. A config that can't be read, or
    one with the gate turned off, gives no settings, so its files go through unchecked. Settings
    are only built for a file in the config's code folders, so a broken glossary never adds a
    line to an edit of a doc or a file outside those folders.
    """

    configs: dict[Path, ReadabilityConfig | None] = field(default_factory=dict)
    built: dict[Path, CodeSettings] = field(default_factory=dict)

    def remember(self, readability: ReadabilityConfig) -> None:
        """Keep a config that's already loaded, so it isn't read a second time."""
        self.configs[readability.path.resolve()] = readability

    def find_config_for(self, target: Path) -> ReadabilityConfig | None:
        """Return the config for the repo a file sits in, or None when it has no usable one."""
        config_path = find_config(target)
        if config_path is None:
            return None
        config_path = config_path.resolve()
        if config_path not in self.configs:
            try:
                self.configs[config_path] = read_config(config_path)
            except ConfigError:
                self.configs[config_path] = None
        return self.configs[config_path]

    def find(self, target: Path) -> CodeSettings | None:
        """Return the settings for a Python file in a repo's code folders, or None for any other.

        A glossary that can't be read raises GlossaryError here, because the file is one the
        repo asked to have checked and the hook should say once why it wasn't.
        """
        readability = self.find_config_for(target)
        if readability is None or not readability.gate.enabled:
            return None
        if target.suffix != PYTHON_SUFFIX or not readability.is_code_path(target):
            return None
        if readability.path not in self.built:
            self.built[readability.path] = read_code_settings(readability)
        return self.built[readability.path]


@dataclass(frozen=True)
class Change:
    """Describe one change a tool call asks for, in the order the call gives them."""

    kind: str
    path: str
    old_text: str = ""
    new_text: str = ""
    replace_all: bool = False


@dataclass
class Rebuild:
    """Track each touched file's source while the changes are applied one after another.

    A file whose change can't be applied goes into `broken`, and the hook lets it through, since
    a guess about what the edit meant could block a change that's fine.
    """

    cwd: Path
    finder: SettingsFinder
    sources: dict[RepoFile, str | None] = field(default_factory=dict)
    originals: dict[RepoFile, str | None] = field(default_factory=dict)
    broken: set[RepoFile] = field(default_factory=set)
    settings_of: dict[Path, CodeSettings] = field(default_factory=dict)

    def find_path(self, raw_path: str) -> RepoFile | None:
        """Return the repo a tool's path sits in and its path there, or None when none covers it."""
        if not raw_path:
            return None
        target = Path(raw_path)
        if not target.is_absolute():
            target = self.cwd / target
        target = target.resolve()
        settings = self.finder.find(target)
        if settings is None:
            return None
        root = settings.root.resolve()
        try:
            inside = target.relative_to(root).as_posix()
        except ValueError:
            return None
        self.settings_of[root] = settings
        return RepoFile(root, inside)

    def is_checked(self, path: RepoFile) -> bool:
        """Say whether a touched file is Python in one of its repo's code folders."""
        return self.settings_of[path.root].is_checked(path.path)

    def read_current(self, path: RepoFile) -> str | None:
        """Return a file's source as the changes so far left it, reading the disk the first time."""
        if path not in self.sources:
            source = read_disk(path.full_path())
            self.sources[path] = source
            self.originals[path] = source
        return self.sources[path]

    def replace_text(self, change: Change) -> None:
        """Apply an Edit's old and new strings to the file, every copy when replace_all is set."""
        path = self.find_path(change.path)
        if path is None:
            return
        current = self.read_current(path)
        if current is None and not change.old_text:
            self.sources[path] = change.new_text
        elif current is None or not change.old_text or change.old_text not in current:
            self.broken.add(path)
        else:
            count = -1 if change.replace_all else 1
            self.sources[path] = current.replace(change.old_text, change.new_text, count)

    def write_text(self, change: Change) -> None:
        """Replace the whole file with a Write's new content."""
        path = self.find_path(change.path)
        if path is not None:
            self.read_current(path)
            self.sources[path] = change.new_text

    def apply_patch_file(self, patch_file: PatchFile) -> None:
        """Apply one file's part of a patch: add it, delete it, or splice its hunks in."""
        path = self.find_path(patch_file.path)
        if path is None:
            return
        current = self.read_current(path)
        if patch_file.action == ADD:
            self.sources[path] = patch_file.added_text()
            return
        self.sources[path] = None
        if patch_file.action == DELETE:
            return
        try:
            updated = apply_hunks(current if current is not None else "", patch_file.hunks)
        except PatchError:
            updated = None
        if current is None or updated is None:
            self.broken.add(path)
            return
        self.move_into(path, patch_file.move_to, updated)

    def move_into(self, path: RepoFile, move_to: str, updated: str) -> None:
        """Store an updated file at its path, or at the path it moves to with its old source along.

        A moved file keeps its old source as the version to compare with, so moving a file doesn't
        make every problem it already had count as new.
        """
        destination = self.find_path(move_to) if move_to else path
        if destination is None:
            return
        self.read_current(destination)
        self.originals[destination] = self.originals[path]
        self.sources[destination] = updated

    def apply(self, change: Change) -> None:
        """Apply one change of any kind, leaving a patch that can't be read out entirely."""
        if change.kind == WRITE:
            self.write_text(change)
        elif change.kind == REPLACE:
            self.replace_text(change)
        else:
            try:
                patch_files = parse_patch(change.new_text)
            except PatchError:
                return
            for patch_file in patch_files:
                self.apply_patch_file(patch_file)

    def list_versions(self) -> list[FileVersions]:
        """Return each checked file the changes leave in place, with its source before and after."""
        versions = []
        for path, source in self.sources.items():
            if source is not None and path not in self.broken and self.is_checked(path):
                settings = self.settings_of[path.root]
                versions.append(FileVersions(path.path, self.originals[path], source, settings))
        return versions


def read_disk(path: Path) -> str | None:
    """Return a file's text, or None when it doesn't exist or can't be read as UTF-8."""
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def find_text(node: dict, keys: tuple[str, ...]) -> str | None:
    """Return the first value under one of the keys that is a string, or None."""
    for key in keys:
        if isinstance(node.get(key), str):
            return node[key]
    return None


def read_own_changes(node: dict, path: str) -> list[Change]:
    """Return the change one dict of tool input describes by itself, not counting nested ones."""
    content = find_text(node, CONTENT_KEYS)
    new_text = find_text(node, NEW_KEYS)
    if content is not None:
        return [Change(WRITE, path, new_text=content)]
    if new_text is not None:
        old_text = find_text(node, OLD_KEYS) or ""
        replace_all = any(node.get(key) is True for key in REPLACE_ALL_KEYS)
        return [Change(REPLACE, path, old_text, new_text, replace_all)]
    patches = [node[key] for key in PATCH_KEYS if BEGIN_MARK in str(node.get(key, ""))]
    return [Change(PATCH, path, new_text=patch) for patch in patches]


def list_changes(node: object, inherited_path: str = "") -> list[Change]:
    """Return every change in a tool's input, however it nests them, in the order given.

    A nested edit with no path of its own, like one entry of a MultiEdit, takes the path of the
    dict around it.
    """
    if isinstance(node, list):
        return [change for item in node for change in list_changes(item, inherited_path)]
    if not isinstance(node, dict):
        return []
    path = find_text(node, PATH_KEYS) or inherited_path
    changes = read_own_changes(node, path)
    for value in node.values():
        if isinstance(value, (list, dict)):
            changes += list_changes(value, path)
    return changes


def apply_tool_call(tool_input: object, cwd: Path, finder: SettingsFinder) -> Rebuild:
    """Apply every change in a tool call to the files it names, in memory, and return the result."""
    rebuild = Rebuild(cwd, finder)
    for change in list_changes(tool_input):
        rebuild.apply(change)
    return rebuild


def list_touched_paths(rebuild: Rebuild) -> list[tuple[RepoFile, CodeSettings]]:
    """Return the checked files a tool call changed, with their settings, for a look after it."""
    touched = set(rebuild.sources) | rebuild.broken
    checked = [path for path in touched if rebuild.is_checked(path)]
    ordered = sorted(checked, key=sort_repo_file_key)
    return [(path, rebuild.settings_of[path.root]) for path in ordered]


def sort_repo_file_key(path: RepoFile) -> tuple[str, str]:
    """Order touched files by repo and then by path, so the report reads the same every time."""
    return (path.root.as_posix(), path.path)
