"""Read, compare and write the ratchet's baseline counts.

The baseline folder comes from the repo's config, `.readability/baseline` by default. It has one
JSON file per scanned folder, plus root.json for files only a glob covers. With `[code] tests`,
each folder inside a tests folder has its own file too, like tests-unit.json for tests/unit. Each
file maps a posix path to a rule label to a count, and a missing entry means zero.

The folder also has counted-rules.txt, which lists the rule sources the counts came from (custom,
and ruff when it was installed). A computer without ruff and one with it can then share a
baseline, because each check only compares the sources both sides counted. The list is a .txt
file, so it can never clash with a scanned folder's .json file.

Writing the baseline removes the files of folders the config doesn't list any more, so an old
file can't bring back counts that a newer file has lowered. When two baseline files still give
one path different counts, the one the config now assigns that path to wins, and the check fails
until a baseline update removes the old file.
"""
from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from plainspoken.codecheck.parsing import Finding
from plainspoken.codecheck.rules import (
    CUSTOM,
    KEPT_PREFIX,
    RUFF,
    base_label,
    source_of_label,
)
from plainspoken.codecheck.repo_settings import CodeSettings, plain_folders

ROOT_FOLDER = "root"
EVERY_SOURCE = (CUSTOM, RUFF)
# A folder like `tools/build` can't be a file name as it is, so its slashes become this.
FOLDER_SEPARATOR = "__"

Counts = dict[str, dict[str, int]]
FlatCounts = dict[tuple[str, str], int]

# Each folder inside a tests folder gets its own file, so tests/unit's counts go in tests-unit.json.
TESTS_SEPARATOR = "-"
# A stand-in file name, for asking which baseline file a configured folder's files go to.
ANY_FILE = "any.py"

SOURCES_FILE = "counted-rules.txt"
SOURCES_HEADER = (
    "# The rule sources these counts came from. A check that counts other sources compares\n"
    "# only the ones both sides counted.\n"
)


class BaselineError(ValueError):
    """Say in one line that the baseline folder holds files the ratchet can't read together."""


@dataclass(frozen=True)
class Baseline:
    """Hold the committed counts and the rule sources they came from.

    `sources` is None when the folder has no baseline at all, which is a new repo's first run.
    `conflicts` has one line for each path that two baseline files gave different counts, settled
    in favor of the file the config now assigns that path to.
    """

    counts: Counts
    sources: tuple[str, ...] | None
    conflicts: tuple[str, ...] = ()


@dataclass(frozen=True)
class UpdatePlan:
    """Hold the new baseline, the rule sources it counts and every count it would raise."""

    counts: Counts
    sources: tuple[str, ...]
    raised: list[str]


def name_baseline_file(folder: str) -> str:
    """Return the baseline file name for a configured folder, or root.json for none."""
    if not folder:
        return f"{ROOT_FOLDER}.json"
    return folder.replace("/", FOLDER_SEPARATOR) + ".json"


def name_tests_file(tests_folder: str, inner: str) -> str:
    """Return the baseline file name for a folder inside a tests folder, like tests-unit.json.

    With no inner folder, it's the tests folder's own file, which holds the files right inside it.
    """
    own_name = name_baseline_file(tests_folder)
    if not inner:
        return own_name
    return own_name.removesuffix(".json") + TESTS_SEPARATOR + inner + ".json"


def find_owner_file(path: str, settings: CodeSettings) -> str:
    """Return the name of the baseline file the config writes a path's counts to.

    A path in a tests folder goes with the folder it sits in there, so each one has its own file,
    and any other path goes with its configured folder.
    """
    tests_folder, inner = settings.split_tests_path(path)
    if tests_folder:
        return name_tests_file(tests_folder, inner)
    return name_baseline_file(settings.folder_of(path))


def count_findings(findings: list[Finding]) -> Counts:
    """Count findings by path, then by rule label."""
    tally = Counter((finding.path, finding.rule) for finding in findings)
    counts: Counts = {}
    for (path, label), count in sorted(tally.items()):
        counts.setdefault(path, {})[label] = count
    return counts


def is_counts(data: object) -> bool:
    """Say whether parsed JSON has the shape of a baseline file: path to rule label to count."""
    if not isinstance(data, dict):
        return False
    for labels in data.values():
        if not isinstance(labels, dict):
            return False
        for count in labels.values():
            if not isinstance(count, int) or isinstance(count, bool):
                return False
    return True


def read_files(folder: Path) -> dict[str, Counts]:
    """Return each baseline file's counts by file name, treating a missing folder as empty.

    A .json file that won't parse, or that holds something other than counts, raises
    BaselineError, because reading it as no findings would hide every count it has.
    """
    files: dict[str, Counts] = {}
    for baseline_path in sorted(folder.glob("*.json")):
        try:
            data = json.loads(baseline_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError) as error:
            raise BaselineError(f"plainspoken: can't read {baseline_path}: {error}") from error
        if not is_counts(data):
            raise BaselineError(
                f"plainspoken: {baseline_path} isn't a baseline file, so move it out of {folder}"
            )
        files[baseline_path.name] = data
    return files


def merge_files(
    files: dict[str, Counts], folder: Path, owner_of: Callable[[str], str] | None = None
) -> tuple[Counts, tuple[str, ...]]:
    """Merge the files' counts into one set, and list the paths two files disagreed about.

    When files disagree about a path, the one `owner_of` names for it wins, since that's the file
    the next update writes. With no owner among them, it raises BaselineError instead of guessing.
    """
    holders: dict[str, list[str]] = {}
    for name, file_counts in files.items():
        for path in file_counts:
            holders.setdefault(path, []).append(name)
    counts: Counts = {}
    conflicts = []
    for path, names in sorted(holders.items()):
        versions = {name: files[name][path] for name in names}
        if all(labels == versions[names[0]] for labels in versions.values()):
            counts[path] = versions[names[0]]
            continue
        owner = owner_of(path) if owner_of else None
        listed = " and ".join(names)
        if owner not in versions:
            raise BaselineError(
                f"plainspoken: {listed} in {folder} give {path} different counts, so delete the "
                "one that's out of date"
            )
        counts[path] = versions[owner]
        conflicts.append(f"{path}: {listed} give different counts, so {owner} was used")
    return counts, tuple(conflicts)


def read_baseline(folder: Path, owner_of: Callable[[str], str] | None = None) -> Counts:
    """Read every baseline file into one set of counts, treating a missing folder as empty."""
    counts, _ = merge_files(read_files(folder), folder, owner_of)
    return counts


def read_sources(folder: Path) -> tuple[str, ...] | None:
    """Return the rule sources a baseline counted, or None when there's no baseline at all.

    A baseline from before counted-rules.txt existed counted every source, so that's what a folder
    of counts without the file gives.
    """
    sources_path = folder / SOURCES_FILE
    if sources_path.is_file():
        lines = sources_path.read_text(encoding="utf-8").splitlines()
        named = {line.strip() for line in lines if line.strip() and not line.startswith("#")}
        return tuple(source for source in EVERY_SOURCE if source in named)
    if any(folder.glob("*.json")):
        return EVERY_SOURCE
    return None


def load_baseline(folder: Path, settings: CodeSettings | None = None) -> Baseline:
    """Read a baseline folder's counts together with the rule sources they came from.

    With settings, two files that disagree about a path are settled by the file the config
    writes that path to now.
    """
    owner_of = None
    if settings is not None:
        def owner_of(path: str) -> str:
            """Return the file name the config writes a path's counts to."""
            return find_owner_file(path, settings)
    counts, conflicts = merge_files(read_files(folder), folder, owner_of)
    return Baseline(counts, read_sources(folder), conflicts)


def shared_sources(measured: tuple[str, ...], counted: tuple[str, ...] | None) -> tuple[str, ...]:
    """Return the rule sources both today's scan and the baseline counted, in a fixed order.

    With no baseline yet, today's sources are the ones to compare.
    """
    if counted is None:
        return measured
    return tuple(source for source in EVERY_SOURCE if source in measured and source in counted)


def keep_skipped_counts(current: Counts, baseline: Counts, skipped: frozenset[str]) -> Counts:
    """Return today's counts with each skipped file's old counts put back as they were.

    A file the scan couldn't parse has no findings today, and that mustn't read as a fix.
    """
    kept = {path: labels for path, labels in current.items() if path not in skipped}
    for path in sorted(skipped):
        if path in baseline:
            kept[path] = dict(baseline[path])
    return kept


def write_baseline(
    counts: Counts, settings: CodeSettings, sources: tuple[str, ...] = EVERY_SOURCE
) -> None:
    """Write the counts out, one file per scanned folder plus root.json, with sorted keys.

    A folder inside a tests folder gets its own file once it has counts, and keeps it from then
    on, so fixing its last finding leaves an empty file. counted-rules.txt goes next to them,
    naming the rule sources the counts came from, and the files of folders the config no longer
    lists are removed afterwards.
    """
    folder = settings.baseline_dir
    folder.mkdir(parents=True, exist_ok=True)
    grouped: dict[str, Counts] = {name: {} for name in list_kept_files(settings, folder)}
    for path, labels in counts.items():
        kept_labels = {label: count for label, count in labels.items() if count > 0}
        if kept_labels:
            grouped.setdefault(find_owner_file(path, settings), {})[path] = kept_labels
    if not settings.tests or needs_sources_file(folder, set(grouped), sources):
        sources_text = SOURCES_HEADER + "".join(f"{source}\n" for source in sources)
        (folder / SOURCES_FILE).write_text(sources_text, encoding="utf-8", newline="\n")
    for name, folder_counts in grouped.items():
        text = json.dumps(folder_counts, indent=2, sort_keys=True) + "\n"
        (folder / name).write_text(text, encoding="utf-8", newline="\n")
    remove_stale_files(folder, set(grouped), settings.tests)


def list_kept_files(settings: CodeSettings, folder: Path) -> list[str]:
    """Return the baseline files a write always rewrites, even with no counts in them.

    That's root.json, one file per configured folder, and every file already in the folder that
    belongs to a tests folder, so a tests folder's file never vanishes when its counts reach zero.
    """
    names = [name_baseline_file("")]
    names += [
        find_owner_file(f"{entry}/{ANY_FILE}", settings)
        for entry in plain_folders(settings.folders)
    ]
    tests_files = [name_tests_file(tests_folder, "") for tests_folder in settings.tests]
    for baseline_path in sorted(folder.glob("*.json")):
        named_for_tests = any(
            is_tests_file(baseline_path.name, own_name) for own_name in tests_files
        )
        if named_for_tests and holds_only_own_paths(baseline_path, settings):
            names.append(baseline_path.name)
    return list(dict.fromkeys(names))


def holds_only_own_paths(baseline_path: Path, settings: CodeSettings) -> bool:
    """Say whether every path in a baseline file is one the config now writes to that file.

    An empty file holds nothing anyone else wrote, so it counts. A file with a path from anywhere
    else was written by someone else, so a write leaves it as it is.
    """
    try:
        data = json.loads(baseline_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return False
    if not is_counts(data):
        return False
    return all(find_owner_file(path, settings) == baseline_path.name for path in data)


def is_tests_file(file_name: str, own_name: str) -> bool:
    """Say whether a file name is a tests folder's own file or one of the files for its folders."""
    inner_start = own_name.removesuffix(".json") + TESTS_SEPARATOR
    return file_name == own_name or file_name.startswith(inner_start)


def needs_sources_file(folder: Path, written: set[str], sources: tuple[str, ...]) -> bool:
    """Say whether a write with tests folders puts counted-rules.txt in the folder.

    A folder of counts without the list already reads as every source. When this write rewrites
    every count file there and still counts every source, the list would add nothing, so it isn't
    added, and a baseline folder another scanner keeps in the same layout stays as it is.
    """
    if (folder / SOURCES_FILE).exists() or tuple(sources) != EVERY_SOURCE:
        return True
    existing = {baseline_path.name for baseline_path in folder.glob("*.json")}
    return not existing or not existing <= written


def remove_stale_files(folder: Path, written: set[str], tests: tuple[str, ...] = ()) -> None:
    """Delete the baseline files this run didn't write that an earlier config wrote.

    Only a file that holds counts, and whose name every path in it could have come from, gets
    deleted, so anything else in the folder stays where it is. `tests` is the config's tests
    folders, whose files for the folders inside them only count when they're set.
    """
    for baseline_path in sorted(folder.glob("*.json")):
        if baseline_path.name not in written and is_old_baseline_file(baseline_path, tests):
            baseline_path.unlink()


def is_old_baseline_file(baseline_path: Path, tests: tuple[str, ...] = ()) -> bool:
    """Say whether a file looks like one that write_baseline wrote, by its name and its content."""
    try:
        data = json.loads(baseline_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return False
    # An empty file proves nothing about who wrote it, so it stays like any other stranger.
    if not is_counts(data) or not data:
        return False
    return all(could_hold(baseline_path.name, path, tests) for path in data)


def could_hold(file_name: str, path: str, tests: tuple[str, ...] = ()) -> bool:
    """Say whether a folder above a path would have its counts written to this file name.

    When the path is in one of the tests folders, that folder's name for the folder inside it,
    like tests-unit.json, counts too.
    """
    folders = path.split("/")[:-1]
    names = set()
    for end in range(1, len(folders) + 1):
        above = "/".join(folders[:end])
        names.add(name_baseline_file(above))
        if above in tests and end < len(folders):
            names.add(name_tests_file(above, folders[end]))
    return file_name in names


def flatten(counts: Counts, sources: tuple[str, ...] = EVERY_SOURCE) -> FlatCounts:
    """Turn nested counts into one (path, label) to count map, for rules from the given sources."""
    flat = {}
    for path, labels in counts.items():
        for label, count in labels.items():
            if count and source_of_label(label) in sources:
                flat[(path, label)] = count
    return flat


def compare(
    current: Counts,
    baseline: Counts,
    sources: tuple[str, ...] = EVERY_SOURCE,
    scanned: frozenset[str] | None = None,
) -> tuple[list[str], list[str]]:
    """Return the (path, label) counts that went up and the ones that went down, as text lines.

    Only rules from the given sources get compared, so a run without ruff can leave ruff's
    baseline entries out instead of reading them as fixed. Findings that moved to a kept label go
    with the ones that went down, and so does a file that moved with its counts unchanged, since
    all of them only need the baseline brought up to date. `scanned` is every path the scan read,
    and an old path in it can't have moved.
    """
    now = flatten(current, sources)
    before = flatten(baseline, sources)
    moves = find_moves(now, before, scanned)
    moved_paths = set(moves) | set(moves.values())
    raised = []
    lowered = [f"{old} -> {path}: moved with the same counts" for path, old in moves.items()]
    for key in sorted(now.keys() | before.keys()):
        if key[0] in moved_paths:
            continue
        old_count, new_count = before.get(key, 0), now.get(key, 0)
        line = f"{key[0]} {key[1]}: baseline {old_count}, now {new_count}"
        if new_count > old_count and not is_kept_move(key, now, before):
            raised.append(line)
        elif new_count != old_count:
            lowered.append(line)
    return raised, lowered


def group_by_path(flat: FlatCounts) -> dict[str, dict[str, int]]:
    """Return each path's label to count map from flat counts."""
    grouped: dict[str, dict[str, int]] = {}
    for (path, label), count in flat.items():
        grouped.setdefault(path, {})[label] = count
    return grouped


def find_moves(
    now: FlatCounts, before: FlatCounts, scanned: frozenset[str] | None = None
) -> dict[str, str]:
    """Pair each new path with a removed path that had exactly the same counts, new to old.

    Renaming or moving a file takes its findings along, so the old path's counts drop to zero and
    the new path's appear. Pairing the two paths keeps a plain rename from looking like a rise in
    the counts. A new
    file whose counts match a deleted file's pairs the same way, which still leaves every total
    as it was. An old path the scan still read (in `scanned`) is a file that got fixed, so it
    never pairs.
    """
    now_files = group_by_path(now)
    before_files = group_by_path(before)
    vanished = [
        path for path in sorted(before_files)
        if path not in now_files and (scanned is None or path not in scanned)
    ]
    moves = {}
    for path in sorted(now_files):
        if path in before_files:
            continue
        match = next((old for old in vanished if before_files[old] == now_files[path]), None)
        if match is not None:
            moves[path] = match
            vanished.remove(match)
    return moves


def is_kept_move(key: tuple[str, str], now: FlatCounts, before: FlatCounts) -> bool:
    """Say whether a rise in a kept label is only findings moving over from the plain rule.

    Adding a keep comment turns a short-name into a kept:short-name without raising the rule's
    total for that file, so it counts as a change to record and not as a rise.
    """
    path, label = key
    if not label.startswith(KEPT_PREFIX):
        return False
    plain = (path, base_label(label))
    return now.get(plain, 0) + now.get(key, 0) <= before.get(plain, 0) + before.get(key, 0)


def plan_update(
    current: Counts, baseline: Baseline, ruff_ran: bool, scanned: frozenset[str] | None = None
) -> UpdatePlan:
    """Return the new baseline, the rule sources it counts and the counts it would raise.

    When ruff didn't run, the old ruff entries stay as they were, so a missing ruff can't wipe
    them out of the baseline, and the baseline still says it counted ruff. A file that moved takes
    its old ruff entries to its new path. When ruff runs on a baseline that never counted it, its
    counts are added without counting as raises, because the baseline never knew them.
    """
    measured = EVERY_SOURCE if ruff_ran else (CUSTOM,)
    updated = flatten_back(flatten(current, measured))
    counted = baseline.sources or ()
    if not ruff_ran and RUFF in counted:
        moves = find_moves(
            flatten(current, (CUSTOM,)), flatten(baseline.counts, (CUSTOM,)), scanned
        )
        new_path_of = {old_path: path for path, old_path in moves.items()}
        for (path, label), count in flatten(baseline.counts, (RUFF,)).items():
            updated.setdefault(new_path_of.get(path, path), {})[label] = count
    recorded = measured if ruff_ran else shared_sources(EVERY_SOURCE, (CUSTOM, *counted))
    shared = shared_sources(measured, baseline.sources)
    raised, _ = compare(updated, baseline.counts, shared, scanned)
    return UpdatePlan(updated, recorded, raised)


def flatten_back(flat: FlatCounts) -> Counts:
    """Turn a (path, label) to count map back into nested counts."""
    counts: Counts = {}
    for (path, label), count in sorted(flat.items()):
        counts.setdefault(path, {})[label] = count
    return counts
