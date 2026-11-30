"""Edit a finished piece of writing into plain English in a clean context, checking every fact.

    plain_edit.py DRAFT.md                 write DRAFT.edited.md next to the draft (on Opus)
    plain_edit.py DRAFT.md --out BODY.md   write the edit somewhere else
    plain_edit.py DRAFT.md --model sonnet  use another Claude model
    plain_edit.py DRAFT.md --keep "^Signed-off-by:"   one more kind of line to leave untouched

The editor runs as its own Claude Code session with no tools and no MCP servers, so all it sees
is the draft and the method in config/plain-english-method.md. That session starts in an empty
temporary folder and loads only project settings, which that folder doesn't have, so no user
settings and none of the calling session's rules or history reach it. It still uses the Claude
login the `claude` command already has.

Some lines have to stay exact, like issue links (`Closes #12`) and anything matching a pattern
from `--keep` or from `keep_patterns` in the `[prose]` table of `.readability.toml`. Those lines
are lifted out before the edit and put back after it, because an editor can reword them along
with the rest.

After the edit, the shipped Vale rules check the result for leftover shorthand, and the script
lists anything they find at warning level or above. When Vale isn't installed, a short list of
patterns does that check instead.

Exit code 0 means the edit kept every name in backticks and every number. Exit code 2 means the
edit was written but something was lost, and the script lists what. Exit code 1 means the edit
failed and no file was written. Exit code 64 means the command line itself was wrong, so nothing
ran.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn

from plainspoken.config import load_config
from plainspoken.prose import vale_runner
from plainspoken.resources import find_shipped

METHOD_FILE = find_shipped("config/plain-english-method.md")
DEFAULT_MODEL = "opus"
# Issue links are the one kind of line every repo needs kept, and a repo adds its own kinds
# (a PR template's fixed lines, say) under `keep_patterns` in its `.readability.toml`.
KEEP_PATTERNS = [r"^(Part of|Closes|Fixes|Resolves) #\d+"]
PLACEHOLDER = "[[KEEP-{number}]]"
PLACEHOLDER_LINE = re.compile(r"^\[\[KEEP-(\d+)\]\]$")
# Under the Bash tool's ten-minute limit, so a slow edit ends here and says so, before the tool
# kills the run with no message.
TIMEOUT_SECONDS = 540
# argparse exits 2 on a bad command line, which here would read as an edit that lost something,
# so a usage mistake gets 64 instead, the code BSD's sysexits.h gives a usage error.
USAGE_EXIT = 64
TASK = (
    "Rewrite the text below so every sentence reads the way a person would say it to a "
    "colleague. Follow the method. Keep every fact, every heading, every list and all markup. "
    "Names, commands, paths, numbers and anything in backticks stay exactly as written. "
    "A line like [[KEEP-1]] is a placeholder: leave each one exactly as it is, on its own line, "
    "in the same place. Output only the rewritten text, in markdown."
    "\n\n<method>\n{method}\n</method>\n\n<body>\n{body}\n</body>\n"
)

# Vale levels worth reporting after an edit. Suggestions are left out, since they're too noisy for
# a one-line summary.
REPORTED_LEVELS = frozenset({"warning", "error"})
# A rule like LongSentence matches a whole sentence, so a long match is cut to its opening words.
SHOWN_MATCH_LENGTH = 60
# The fallback check for leftover Claudish shorthand when Vale isn't installed. The Vale rules in
# styles/Plainspoken are the real check, and these only cover their most common cases.
SHORTHAND_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("changelog verb",
     re.compile(r"`[^`\n]+`\s+(?:gains|joins)\b|\b(?:note|snippet|chunk)s?\s+carr(?:y|ies)\b")),
    ("telegraphic 'is new'", re.compile(r"`[^`\n]+`\s+is new\.")),
    ("post-posed 'included'", re.compile(r",\s+the\s+[^,.\n]{3,50}\s+included\b")),
    ("inverted 'So is'", re.compile(r"(?:^|[.!?]\s+)So is\s+`", re.MULTILINE)),
    ("fronted 'On purpose,'", re.compile(r"(?:^|[.!?]\s+)On purpose,", re.MULTILINE)),
    ("bare 'has its own try'", re.compile(r"\bhas its own `try`(?!\s+block)")),
    ("issue 'ask' noun", re.compile(r"#\d+'s ask\b")),
    ("scans at N shorthand", re.compile(r"\bscans at \d+\b")),
]


def lift_kept_lines(text: str, patterns: list[str]) -> tuple[str, list[str]]:
    """Swap each line that must stay exact for a placeholder, and return the new text and lines."""
    matchers = [re.compile(pattern) for pattern in patterns]
    kept: list[str] = []
    lines = []
    for line in text.split("\n"):
        if any(matcher.search(line.strip()) for matcher in matchers):
            kept.append(line)
            lines.append(PLACEHOLDER.format(number=len(kept)))
        else:
            lines.append(line)
    return "\n".join(lines), kept


def restore_kept_lines(text: str, kept: list[str]) -> tuple[str, list[str]]:
    """Put each kept line back where its placeholder is.

    Return the text and every kept line whose placeholder the editor dropped.
    """
    seen = set()
    lines = []
    for line in text.split("\n"):
        found = PLACEHOLDER_LINE.match(line.strip())
        if found and 1 <= int(found.group(1)) <= len(kept):
            seen.add(int(found.group(1)))
            lines.append(kept[int(found.group(1)) - 1])
        else:
            lines.append(line)
    missing = [kept[number - 1] for number in range(1, len(kept) + 1) if number not in seen]
    return "\n".join(lines), missing


def names_in_backticks(text: str) -> set[str]:
    """Return every span the text puts in backticks."""
    return set(re.findall(r"`([^`\n]+)`", text))


def numbers_in(text: str) -> set[str]:
    """Return every number and commit hash in the text that stands outside a word."""
    return set(re.findall(r"(?<![\w.])(?:\d[\d.,]*\d|\d|[0-9a-f]{7,40})(?![\w])", text))


def lost_facts(draft: str, edit: str) -> dict[str, list[str]]:
    """Return the backticked names and the numbers the draft has and the edit doesn't."""
    return {
        "names": sorted(names_in_backticks(draft) - names_in_backticks(edit)),
        "numbers": sorted(numbers_in(draft) - numbers_in(edit)),
    }


@dataclass(frozen=True)
class LostFacts:
    """Hold what an edit lost: backticked names, numbers and lines that had to stay exact."""

    names: tuple[str, ...] = ()
    numbers: tuple[str, ...] = ()
    kept_lines: tuple[str, ...] = ()

    def by_kind(self) -> dict[str, tuple[str, ...]]:
        """Return the lost items under the name of their kind, leaving out kinds that lost none."""
        kinds = {"names": self.names, "numbers": self.numbers, "kept lines": self.kept_lines}
        return {kind: items for kind, items in kinds.items() if items}


def blank_kept_lines(text: str, patterns: list[str]) -> str:
    """Empty every line that matches a keep pattern, so the line numbers stay the same."""
    return "\n".join(
        "" if any(re.search(pattern, line.strip()) for pattern in patterns) else line
        for line in text.split("\n")
    )


def pattern_warnings(text: str) -> list[str]:
    """Return what SHORTHAND_PATTERNS find in the text, after taking out the code blocks."""
    without_code = re.sub(r"```.*?```", "", text, flags=re.DOTALL)
    warnings: list[str] = []
    for label, pattern in SHORTHAND_PATTERNS:
        for match in pattern.finditer(without_code):
            warnings.append(f"{label}: {match.group(0)!r}")
    return warnings


def describe_finding(finding: vale_runner.ValeFinding) -> str:
    """Name the rule, the line and what it matched, cutting a long match short."""
    matched = finding.matched
    if len(matched) > SHOWN_MATCH_LENGTH:
        matched = matched[:SHOWN_MATCH_LENGTH].rstrip() + "..."
    return f"{finding.rule} on line {finding.line}: {matched!r}"


def shorthand_warnings(text: str, keep_patterns: list[str] | None = None) -> list[str]:
    """Return the leftover Claudish shorthand in the prose, skipping kept lines and code blocks.

    The shipped Vale rules do the check when Vale is installed, so this and `plainspoken-prose`
    always agree. Without Vale, or when a Vale run fails, SHORTHAND_PATTERNS do it instead.
    """
    patterns = KEEP_PATTERNS if keep_patterns is None else keep_patterns
    checked = blank_kept_lines(text, patterns)
    vale = vale_runner.find_vale()
    if vale is None:
        return pattern_warnings(checked)
    try:
        vale_run = vale_runner.lint_text(checked, suffix=".md", vale=vale)
    except vale_runner.ValeError:
        return pattern_warnings(checked)
    return [
        describe_finding(finding) for finding in vale_run.findings
        if finding.level in REPORTED_LEVELS
    ]


def reply_text(output: str) -> str:
    """Return the model's reply from Claude Code's JSON output, or raise ValueError why not."""
    reply = json.loads(output)
    if isinstance(reply, list):
        # With "verbose" on in the user's settings, the output is every message and the result
        # comes last.
        reply = next((item for item in reversed(reply) if item.get("type") == "result"), {})
    if reply.get("is_error") or not str(reply.get("result", "")).strip():
        raise ValueError(str(reply.get("result") or reply.get("subtype") or "no reply"))
    return reply["result"]


def run_editor(prompt: str, model: str) -> str:
    """Run one Claude Code session with no tools in an empty folder, and return its reply."""
    claude = shutil.which("claude")
    if claude is None:
        raise RuntimeError("the claude command isn't on PATH")
    # "project" is the only setting source loaded, and the empty folder has no project settings.
    command = [claude, "-p", "--model", model, "--strict-mcp-config", "--no-session-persistence",
               "--setting-sources", "project", "--output-format", "json", "--tools", ""]
    # An empty folder outside any repo, so no project rules load and no repo hooks fire.
    with tempfile.TemporaryDirectory(prefix="plain-edit-") as empty_folder:
        completed = subprocess.run(
            command, input=prompt, capture_output=True, text=True, encoding="utf-8",
            cwd=empty_folder, timeout=TIMEOUT_SECONDS, check=False)
    try:
        return reply_text(completed.stdout)
    except ValueError as problem:
        detail = str(problem) or completed.stderr.strip()[:300]
        raise RuntimeError(f"{model} gave no edit: {detail}") from problem


def configured_keep_patterns(draft_path: str | Path) -> list[str]:
    """Return the `keep_patterns` list from the `[prose]` table of the repo's `.readability.toml`.

    The config is looked up from the draft's folder first and from the working folder second, since
    a draft is often saved in a temp folder. No config, or no such key, gives an empty list. A
    broken config raises `ConfigError`, which is a ValueError, with one line naming the file.
    """
    readability = load_config(draft_path) or load_config(Path.cwd())
    if readability is None:
        return []
    return list(readability.prose.keep_patterns)


def check_patterns(patterns: list[str]) -> None:
    """Raise ValueError naming the first pattern that isn't a valid regular expression."""
    for pattern in patterns:
        try:
            re.compile(pattern)
        except re.error as problem:
            raise ValueError(
                f"the keep pattern {pattern!r} isn't a valid regex: {problem}") from problem


def edit(draft: str, model: str, keep_patterns: list[str]) -> tuple[str, LostFacts]:
    """Return the edited text and what it lost: names, numbers and kept lines."""
    try:
        method = METHOD_FILE.read_text(encoding="utf-8")
    except OSError as problem:
        raise RuntimeError(f"can't read the method file {METHOD_FILE}: {problem}") from problem
    body, kept = lift_kept_lines(draft, keep_patterns)
    edited = run_editor(TASK.format(method=method, body=body), model).strip("\n") + "\n"
    edited, missing_lines = restore_kept_lines(edited, kept)
    lost = lost_facts(draft, edited)
    return edited, LostFacts(
        names=tuple(lost["names"]), numbers=tuple(lost["numbers"]), kept_lines=tuple(missing_lines))


class UsageParser(argparse.ArgumentParser):
    """Parse the command line like argparse does, but exit with USAGE_EXIT on a mistake."""

    def error(self, message: str) -> NoReturn:
        """Print the usage and the problem, and exit with USAGE_EXIT instead of argparse's 2."""
        self.print_usage(sys.stderr)
        self.exit(USAGE_EXIT, f"{self.prog}: error: {message}\n")


def main() -> int:
    """Edit the draft named on the command line, write the result, and say what was lost."""
    parser = UsageParser(
        description="Edit a draft into plain English and check its facts.")
    parser.add_argument("draft")
    parser.add_argument("--out")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--keep", action="append", default=[], metavar="REGEX")
    options = parser.parse_args()
    out_path = options.out or os.path.splitext(options.draft)[0] + ".edited.md"
    try:
        keep_patterns = KEEP_PATTERNS + configured_keep_patterns(options.draft) + options.keep
        check_patterns(keep_patterns)
        draft = Path(options.draft).read_text(encoding="utf-8")
        edited, lost = edit(draft, options.model, keep_patterns)
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as problem:
        print(f"plain-edit: no edit was written. {problem}")
        return 1
    with open(out_path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(edited)
    print(f"plain-edit: wrote {out_path} ({len(draft)} characters in, {len(edited)} out, "
          f"edited by {options.model})")
    leftovers = shorthand_warnings(edited, keep_patterns)
    if leftovers:
        print("plain-edit: leftover shorthand to check: " + "; ".join(leftovers))
    problems = lost.by_kind()
    if not problems:
        print("plain-edit: every name in backticks, every number and every kept line "
              "is still there.")
        return 0
    for kind, items in problems.items():
        print(f"plain-edit: the edit lost these {kind}: " + "; ".join(items))
    print("plain-edit: put them back by hand, or run the edit again.")
    return 2


if __name__ == "__main__":
    sys.exit(main())
