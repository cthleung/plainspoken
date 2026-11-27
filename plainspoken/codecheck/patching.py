"""Read an apply_patch patch, the format Codex and Copilot edit files with, and splice its hunks.

The edit hook needs the whole file after the edit so it can parse it, and the patch only has the
changed lines with a little context around them, so each hunk is found in the current file by its
context and its removed lines and spliced in there.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

BEGIN_MARK = "*** Begin Patch"
END_MARK = "*** End Patch"
END_OF_FILE_MARK = "*** End of File"
HUNK_MARK = "@@"
FILE_HEADER = r"^\*\*\* (Update|Add|Delete) File: (.+)$"
MOVE_HEADER = r"^\*\*\* Move to: (.+)$"

UPDATE = "Update"
ADD = "Add"
DELETE = "Delete"
CONTEXT = " "
REMOVED = "-"
ADDED = "+"


class PatchError(ValueError):
    """Say that a patch can't be read, or that a hunk doesn't fit the file it's meant for."""


@dataclass
class Hunk:
    """Hold one hunk: the line its @@ header points at, if any, and its marked lines."""

    anchor: str = ""
    lines: list[str] = field(default_factory=list)

    def old_lines(self) -> list[str]:
        """Return the lines the hunk expects to find, its context and its removed lines."""
        return [line[1:] for line in self.lines if line[0] in (CONTEXT, REMOVED)]

    def new_lines(self) -> list[str]:
        """Return the lines the hunk leaves behind, its context and its added lines."""
        return [line[1:] for line in self.lines if line[0] in (CONTEXT, ADDED)]


@dataclass
class PatchFile:
    """Hold what a patch does to one file: update, add or delete it, and where it moves to."""

    action: str
    path: str
    move_to: str = ""
    hunks: list[Hunk] = field(default_factory=list)

    def added_text(self) -> str:
        """Return the content of an added file, built from its added lines."""
        added = [line for hunk in self.hunks for line in hunk.new_lines()]
        return "\n".join(added) + "\n"


def extract_patch(text: str) -> str:
    """Return the patch inside some text, which can be a shell heredoc around it, or ""."""
    start = text.find(BEGIN_MARK)
    if start < 0:
        return ""
    end = text.find(END_MARK, start)
    if end < 0:
        return text[start:]
    return text[start:end + len(END_MARK)]


def parse_patch(text: str) -> list[PatchFile]:
    """Read a patch into one PatchFile per file header, in the order the patch gives them.

    It raises PatchError on a line it doesn't understand, so the hook can let that edit through
    instead of guessing.
    """
    files: list[PatchFile] = []
    for row in extract_patch(text).split("\n"):
        header = re.match(FILE_HEADER, row)
        move = re.match(MOVE_HEADER, row)
        if header:
            files.append(PatchFile(header.group(1), header.group(2).strip()))
        elif row.strip() in (BEGIN_MARK, END_MARK, END_OF_FILE_MARK) or not (files or row):
            continue
        elif not files:
            raise PatchError(f"patch line before any file header: {row!r}")
        elif move:
            files[-1].move_to = move.group(1).strip()
        else:
            add_patch_line(files[-1], row)
    return files


def add_patch_line(patch_file: PatchFile, row: str) -> None:
    """Add one body line to a file's hunks, starting a new hunk at each @@ header.

    An empty line counts as a blank context line, because editors often strip the single space
    that should start it.
    """
    if row.startswith(HUNK_MARK):
        patch_file.hunks.append(Hunk(anchor=row[len(HUNK_MARK):].strip()))
        return
    if not row:
        row = CONTEXT
    if row[0] not in (CONTEXT, REMOVED, ADDED):
        raise PatchError(f"patch line with no +, - or space in front: {row!r}")
    if not patch_file.hunks:
        patch_file.hunks.append(Hunk())
    patch_file.hunks[-1].lines.append(row)


def find_lines(lines: list[str], wanted: list[str], start: int) -> int:
    """Return where a run of lines starts at or after start, or -1 when it isn't there.

    An exact match is tried first, then one that ignores trailing spaces. Matching any looser
    than that could splice a hunk into the wrong place and block an edit for a problem it doesn't
    have.
    """
    for normalize in (str, str.rstrip):
        wanted_form = [normalize(line) for line in wanted]
        for position in range(start, len(lines) - len(wanted) + 1):
            window = lines[position:position + len(wanted)]
            if [normalize(line) for line in window] == wanted_form:
                return position
    return -1


def find_anchor(lines: list[str], anchor: str, start: int) -> int:
    """Return the line just after a hunk's @@ header line, or -1 when the header isn't found."""
    for position in range(start, len(lines)):
        if lines[position].strip() == anchor:
            return position + 1
    return -1


def place_hunk(lines: list[str], hunk: Hunk, cursor: int) -> int:
    """Return the line where a hunk's old lines start, at or after the cursor.

    A hunk that only adds lines goes right under its @@ header line, or at the end of the file
    when it has no header.
    """
    if hunk.anchor:
        cursor = find_anchor(lines, hunk.anchor, cursor)
        if cursor < 0:
            raise PatchError(f"hunk header not found: {hunk.anchor!r}")
    old_lines = hunk.old_lines()
    if old_lines:
        position = find_lines(lines, old_lines, cursor)
    elif hunk.anchor:
        position = cursor
    else:
        position = len(lines) - int(lines[-1] == "")
    if position < 0:
        raise PatchError("hunk context not found in the file")
    return position


def apply_hunks(source: str, hunks: list[Hunk]) -> str:
    """Return the source with every hunk spliced in, or raise PatchError when one doesn't fit."""
    lines = source.split("\n")
    cursor = 0
    for hunk in hunks:
        position = place_hunk(lines, hunk, cursor)
        new_lines = hunk.new_lines()
        lines[position:position + len(hunk.old_lines())] = new_lines
        cursor = position + len(new_lines)
    return "\n".join(lines)
