"""Build a blind test of the style gold set for the code-smell reviewer, and score its answers.

Run `plainspoken-gold-eval build --out DIR` to write DIR/blind.md, the pass and fail examples
shuffled and renumbered with their answers stripped, plus DIR/key.json, the answer key. Give the
reviewer the blind file only. Then `plainspoken-gold-eval score --out DIR ANSWERS.md` grades its
answers, and it exits 0 only when every example came back right.

The gold set and the reviewer's brief ship with plainspoken, in the plugin's review/ folder and
inside the installed package. A repo can test against its own gold set instead by naming it
under `[review]` in its `.readability.toml`:

    [review]
    gold_set = "docs/style gold set.md"

and `--gold-set PATH` on the build command beats both.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from plainspoken.config import ConfigError, load_config
from plainspoken.resources import find_shipped

REVIEW_FOLDER = "review"
GOLD_SET_NAME = "gold-set.md"
BRIEF_NAME = "reviewer-brief.md"
BLIND_NAME = "blind.md"
KEY_NAME = "key.json"
DEFAULT_SEED = 11

# An example is its H3 heading, then its first code block. Python comments inside the block start
# with "#" too, so the block is matched as a whole instead of read line by line.
EXAMPLE_PATTERN = re.compile(
    r"^### ([A-Z]\d+) · (\w+) · ([^\n]+)\n+```\w*\n(.*?)\n```", re.MULTILINE | re.DOTALL
)
# Reviewers wrap answers in bullets, bold or backticks, so those get skipped around the ID.
ANSWER_PATTERN = re.compile(r"^[\s*`>-]*(B\d+)[\s*`]*\|[\s*`]*(pass|fail)\b(.*)$", re.IGNORECASE)

BLIND_HEADER = """# Style gold set (blind)

Each example below is a docstring, a comment or a short stretch of code, cut out of a bigger file.
The kind after the ID says what the example is. Follow the gold-set mode in the reviewer's brief
at {brief}, and answer with one line per example:

<ID> | pass
<ID> | fail | <why>
"""


class Verdict(StrEnum):
    """Name the two verdicts the gold set scores, since unruled examples aren't scored."""

    PASS = "pass"
    FAIL = "fail"


class Outcome(StrEnum):
    """Name every way one blind example can come out."""

    RIGHT = "right"
    MISS = "miss"
    FALSE_ALARM = "false alarm"
    NO_ANSWER = "no answer"
    BOTH_WAYS = "answered both ways"


@dataclass(frozen=True)
class Example:
    """Hold one gold-set example: its ID, the verdict it expects, its kind and its code."""

    example_id: str
    expected: str
    kind: str
    code: str


@dataclass(frozen=True)
class Answer:
    """Hold one answer line from the reviewer: its verdict and the reason it gave."""

    verdict: str
    why: str


@dataclass(frozen=True)
class Grade:
    """Hold how the reviewer did on one blind example, with the real ID beside the blind one."""

    blind_id: str
    real_id: str
    expected: str
    outcome: Outcome
    why: str = ""


def has_review_files(folder: Path) -> bool:
    """Say whether a folder holds the shipped gold set and the reviewer's brief."""
    return (folder / GOLD_SET_NAME).is_file() and (folder / BRIEF_NAME).is_file()


def find_review_folder() -> Path:
    """Return the folder that holds the shipped gold-set.md and reviewer-brief.md.

    A checkout and Claude Code's plugin folder keep them in review/ at the top, and a wheel keeps
    them inside the package, which `find_shipped` checks in that order. The CLAUDE_PLUGIN_ROOT
    that Claude Code sets is the last place to look.
    """
    candidates = [find_shipped(REVIEW_FOLDER)]
    plugin_root = os.environ.get("CLAUDE_PLUGIN_ROOT")
    if plugin_root:
        candidates.append(Path(plugin_root) / REVIEW_FOLDER)
    for candidate in candidates:
        if has_review_files(candidate):
            return candidate
    raise ConfigError(
        "plainspoken: can't find the shipped review/gold-set.md, so reinstall plainspoken or "
        "pass --gold-set"
    )


def read_configured_gold_set(start: Path) -> Path | None:
    """Return the gold set a repo names under `[review] gold_set`, or None when it names none.

    A repo with no `.readability.toml` gets None, and nothing is printed. The config only checks
    that the key is a path, so this is where a path to a missing file gets refused.
    """
    readability = load_config(start)
    if readability is None or readability.review.gold_set is None:
        return None
    gold_set_path = readability.review.gold_set
    if not gold_set_path.is_file():
        raise ConfigError(
            f"plainspoken: {readability.path}: [review] gold_set points at {gold_set_path}, "
            "which doesn't exist"
        )
    return gold_set_path


def choose_gold_set(override: Path | None = None, start: Path | None = None) -> Path:
    """Return the gold set to test with: the one passed in, then the repo's, then the plugin's."""
    if override is not None:
        if not override.is_file():
            raise ConfigError(f"plainspoken: the gold set {override} doesn't exist")
        return override
    configured = read_configured_gold_set(start or Path.cwd())
    if configured is not None:
        return configured
    return find_review_folder() / GOLD_SET_NAME


def describe_brief() -> str:
    """Return where the reviewer's brief is, for the blind file's header to point at.

    A gold set passed in by path still gets built when the plugin folder can't be found, so the
    header falls back to naming the brief instead of failing.
    """
    try:
        return str(find_review_folder() / BRIEF_NAME)
    except ConfigError:
        return f"{REVIEW_FOLDER}/{BRIEF_NAME} in the plainspoken plugin"


def read_examples(path: Path) -> list[Example]:
    """Return every pass and fail example in a gold set, in the order the file lists them.

    Unruled examples are left out, since nobody has ruled on them and nothing can score them.
    """
    examples = []
    for match in EXAMPLE_PATTERN.finditer(path.read_text(encoding="utf-8")):
        example_id, expected, kind, code = match.groups()
        if expected in tuple(Verdict):
            examples.append(Example(example_id, expected, kind.strip(), code))
    return examples


def shuffle_examples(examples: list[Example], seed: int) -> list[Example]:
    """Return the examples in a shuffled order that only depends on the seed."""
    order = list(examples)
    random.Random(seed).shuffle(order)
    return order


def name_blind_id(position: int) -> str:
    """Return the blind ID for a position counted from 1, so 3 gives "B03"."""
    return f"B{position:02d}"


def write_blind(order: list[Example], folder: Path, brief: str) -> Path:
    """Write the blind file, with each example's kind and code and nothing that gives it away."""
    lines = [BLIND_HEADER.format(brief=brief)]
    for position, example in enumerate(order, start=1):
        heading = f"### {name_blind_id(position)} · {example.kind}"
        lines += [heading, "", "```python", example.code, "```", ""]
    blind_path = folder / BLIND_NAME
    blind_path.write_text("\n".join(lines), encoding="utf-8")
    return blind_path


def make_key(order: list[Example]) -> dict[str, dict[str, str]]:
    """Map each blind ID to the example's real ID and the verdict it expects."""
    key = {}
    for position, example in enumerate(order, start=1):
        key[name_blind_id(position)] = {"real_id": example.example_id, "expected": example.expected}
    return key


def build(folder: Path, seed: int = DEFAULT_SEED, gold_set: Path | None = None) -> int:
    """Write the blind file and the answer key into a folder, and say how many examples went in.

    It returns 1 when the gold set has no pass or fail example in it, since a blind test of
    nothing would score as perfect.
    """
    gold_set_path = choose_gold_set(gold_set)
    order = shuffle_examples(read_examples(gold_set_path), seed)
    if not order:
        print(f"plainspoken: {gold_set_path} has no pass or fail examples to test with")
        return 1
    folder.mkdir(parents=True, exist_ok=True)
    blind_path = write_blind(order, folder, describe_brief())
    key_text = json.dumps(make_key(order), indent=2) + "\n"
    (folder / KEY_NAME).write_text(key_text, encoding="utf-8")
    print(f"Wrote {blind_path} ({len(order)} examples from {gold_set_path}) and {KEY_NAME}.")
    print("Give the reviewer the blind file only.")
    return 0


def read_answers(text: str) -> dict[str, list[Answer]]:
    """Collect the reviewer's answer lines by blind ID, keeping every answer an ID got."""
    answers: dict[str, list[Answer]] = {}
    for line in text.splitlines():
        match = ANSWER_PATTERN.match(line)
        if match:
            blind_id, verdict, rest = match.groups()
            why = rest.strip().lstrip("|").strip()
            answers.setdefault(blind_id.upper(), []).append(Answer(verdict.lower(), why))
    return answers


def judge_answer(expected: str, given: list[Answer]) -> tuple[Outcome, str]:
    """Return the outcome for one example and the reason the reviewer gave with its answer."""
    verdicts = {answer.verdict for answer in given}
    if not given:
        return Outcome.NO_ANSWER, ""
    if len(verdicts) > 1:
        return Outcome.BOTH_WAYS, ""
    answer = given[0]
    if answer.verdict == expected:
        return Outcome.RIGHT, answer.why
    if expected == Verdict.FAIL:
        return Outcome.MISS, answer.why
    return Outcome.FALSE_ALARM, answer.why


def grade(key: dict[str, dict[str, str]], answers: dict[str, list[Answer]]) -> list[Grade]:
    """Grade every example in the key against the reviewer's answers, in blind ID order."""
    grades = []
    for blind_id in sorted(key):
        entry = key[blind_id]
        outcome, why = judge_answer(entry["expected"], answers.get(blind_id, []))
        grades.append(Grade(blind_id, entry["real_id"], entry["expected"], outcome, why))
    return grades


def describe_grade(result: Grade) -> str:
    """Return one line for a graded example, with the reviewer's reason when it got one wrong."""
    line = f"{result.blind_id} ({result.real_id}, {result.expected}): {result.outcome}"
    if result.outcome in (Outcome.MISS, Outcome.FALSE_ALARM) and result.why:
        line += f" | {result.why}"
    return line


def count_outcome(grades: list[Grade], outcome: str) -> str:
    """Return how many examples got one outcome, as "3 miss"."""
    count = sum(result.outcome == outcome for result in grades)
    return f"{count} {outcome}"


def summarize(grades: list[Grade]) -> str:
    """Return the score line, counting each outcome."""
    counts = [count_outcome(grades, outcome) for outcome in Outcome]
    return f"Score: {', '.join(counts)} (of {len(grades)} examples)"


def score(folder: Path, answers_path: Path) -> int:
    """Grade the reviewer's answers against the key in a folder, and print every example.

    It returns 0 only when every example came back right, the key held at least one example and no
    answer named an ID the key doesn't have.
    """
    key = json.loads((folder / KEY_NAME).read_text(encoding="utf-8"))
    answers = read_answers(answers_path.read_text(encoding="utf-8"))
    grades = grade(key, answers)
    for result in grades:
        print(describe_grade(result))
    print(summarize(grades))
    strays = sorted(set(answers) - set(key))
    if strays:
        print(f"Answers for IDs the key doesn't have: {', '.join(strays)}")
    perfect = bool(grades) and all(result.outcome == Outcome.RIGHT for result in grades)
    return 0 if perfect and not strays else 1


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line parser, with one subcommand to build and one to score."""
    parser = argparse.ArgumentParser(prog="plainspoken-gold-eval", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    build_command = commands.add_parser("build", help="write the blind file and the answer key")
    build_command.add_argument("--out", dest="folder", type=Path, required=True)
    build_command.add_argument("--seed", type=int, default=DEFAULT_SEED)
    build_command.add_argument("--gold-set", dest="gold_set", type=Path,
                               help="a gold set to use instead of the repo's or the plugin's")
    score_command = commands.add_parser("score", help="grade the reviewer's answers")
    score_command.add_argument("--out", dest="folder", type=Path, required=True)
    score_command.add_argument("answers", type=Path, help="the reviewer's answer file")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the command line, and return the exit code.

    A missing gold set, key or answer file prints one line and returns 1, so a setup problem never
    shows up as a traceback.
    """
    options = build_parser().parse_args(argv)
    try:
        if options.command == "build":
            return build(options.folder, options.seed, options.gold_set)
        return score(options.folder, options.answers)
    except ConfigError as error:
        print(error, file=sys.stderr)
    except (OSError, json.JSONDecodeError) as error:
        print(f"plainspoken: {error}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
