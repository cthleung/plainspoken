"""Check the gold-set blind test: it reads every example, shuffles by seed and scores right."""
from __future__ import annotations

import contextlib
import io
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from plainspoken.config import ConfigError
from plainspoken.review import gold_eval

PLUGIN_ROOT = Path(__file__).resolve().parents[2]
GOLD_SET_PATH = PLUGIN_ROOT / "review" / "gold-set.md"
BRIEF_PATH = PLUGIN_ROOT / "review" / "reviewer-brief.md"
AGENT_PATH = PLUGIN_ROOT / "agents" / "code-smell-reviewer.md"

# Counted from the headings on their own, so a parser that skips an example can't hide it.
SCORED_HEADING = re.compile(r"^### ([A-Z]\d+) · (?:pass|fail) · ", re.MULTILINE)

SMALL_KEY = {
    "B01": {"real_id": "F01", "expected": "fail"},
    "B02": {"real_id": "P01", "expected": "pass"},
    "B03": {"real_id": "F02", "expected": "fail"},
    "B04": {"real_id": "P02", "expected": "pass"},
}
MIXED_ANSWERS = """B01 | pass
- B02 | fail | the docstring says what, not why
B04 | pass
"""
PERFECT_ANSWERS = """B01 | fail | opens on a fragment
B02 | pass
**B03** | fail | too dense
`B04` | pass
"""
OWN_GOLD_SET = """# A repo's own gold set

### P01 · pass · comment

```python
# Retry once, because the first call after a deploy often times out.
```

**Why:** a why in one sentence.

### F01 · fail · comment

```python
# call the api
```

**Why:** says what.
"""


def build_quietly(folder: Path, seed: int, gold_set: Path | None = None) -> int:
    """Build the blind test into a folder without printing to the test output."""
    with contextlib.redirect_stdout(io.StringIO()):
        return gold_eval.build(folder, seed, gold_set)


def score_quietly(answers: str) -> tuple[int, str]:
    """Score answer text against the small key, and return the exit code and what got printed."""
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary)
        (folder / gold_eval.KEY_NAME).write_text(json.dumps(SMALL_KEY), encoding="utf-8")
        answers_path = folder / "answers.md"
        answers_path.write_text(answers, encoding="utf-8")
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            exit_code = gold_eval.score(folder, answers_path)
    return exit_code, printed.getvalue()


def read_built(seed: int) -> tuple[str, str]:
    """Build the blind test with a seed and return the blind file's text and the key's text."""
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary)
        build_quietly(folder, seed, GOLD_SET_PATH)
        blind_text = (folder / gold_eval.BLIND_NAME).read_text(encoding="utf-8")
        key_text = (folder / gold_eval.KEY_NAME).read_text(encoding="utf-8")
    return blind_text, key_text


def make_repo(folder: Path, config_text: str | None) -> Path:
    """Make a bare repo folder with a .git marker and, when given, a .readability.toml."""
    (folder / ".git").mkdir()
    if config_text is not None:
        (folder / ".readability.toml").write_text(config_text, encoding="utf-8")
    return folder


class ParseGoldSetTest(unittest.TestCase):
    """Make the parser find every scored example in the plugin's gold set, with its code."""

    def test_finds_every_example(self) -> None:
        """Find the same pass and fail IDs that the headings list, in the same order."""
        gold_text = GOLD_SET_PATH.read_text(encoding="utf-8")
        heading_ids = SCORED_HEADING.findall(gold_text)
        parsed_ids = [example.example_id for example in gold_eval.read_examples(GOLD_SET_PATH)]
        self.assertTrue(heading_ids)
        self.assertEqual(parsed_ids, heading_ids)

    def test_keeps_the_ported_ids_and_verdicts(self) -> None:
        """Keep P01 to P11 as passes and F01 to F15 as fails, so the eval tests the same calls."""
        examples = gold_eval.read_examples(GOLD_SET_PATH)
        expected = {f"P{number:02d}": "pass" for number in range(1, 12)}
        expected |= {f"F{number:02d}": "fail" for number in range(1, 16)}
        found = {example.example_id: example.expected for example in examples}
        self.assertEqual(found, expected)

    def test_every_example_has_code_and_no_why(self) -> None:
        """Give every example its code block and leave the Why line out of it."""
        for example in gold_eval.read_examples(GOLD_SET_PATH):
            with self.subTest(example=example.example_id):
                self.assertTrue(example.code.strip())
                self.assertNotIn("**Why:**", example.code)
                self.assertIn(example.expected, tuple(gold_eval.Verdict))

    def test_pass_examples_stay_under_the_line_limit(self) -> None:
        """Keep every pass example's lines within 100 characters, so no pass fails on length."""
        for example in gold_eval.read_examples(GOLD_SET_PATH):
            if example.expected != gold_eval.Verdict.PASS:
                continue
            for line in example.code.splitlines():
                with self.subTest(example=example.example_id, line=line):
                    self.assertLessEqual(len(line), 100)


class BuildTest(unittest.TestCase):
    """Make the build repeatable and keep the answers out of the blind file."""

    def test_same_seed_gives_same_order(self) -> None:
        """Write the same blind file and key twice from the same seed."""
        self.assertEqual(read_built(5), read_built(5))

    def test_different_seed_gives_different_order(self) -> None:
        """Shuffle into another order when the seed changes."""
        self.assertNotEqual(read_built(5)[1], read_built(6)[1])

    def test_blind_file_hides_the_answers(self) -> None:
        """Number every example in the blind file, with no real ID, no verdict and no Why line."""
        blind_text, key_text = read_built(gold_eval.DEFAULT_SEED)
        key = json.loads(key_text)
        self.assertEqual(len(key), len(gold_eval.read_examples(GOLD_SET_PATH)))
        self.assertNotIn("**Why:**", blind_text)
        for blind_id, entry in key.items():
            with self.subTest(blind_id=blind_id):
                self.assertIn(f"### {blind_id} · ", blind_text)
                self.assertNotIn(f"### {entry['real_id']} ", blind_text)
        self.assertNotRegex(blind_text, r"### B\d+ · (pass|fail) ·")

    def test_blind_file_names_the_plugin_brief(self) -> None:
        """Point the blind file's header at the brief inside the plugin by its full path."""
        blind_text, _ = read_built(gold_eval.DEFAULT_SEED)
        self.assertIn(str(BRIEF_PATH), blind_text)

    def test_empty_gold_set_refuses_to_build(self) -> None:
        """Return 1 for a gold set with no scored examples, since it would always score perfect."""
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            empty = folder / "empty.md"
            empty.write_text("# Nothing here\n", encoding="utf-8")
            self.assertEqual(build_quietly(folder / "out", 1, empty), 1)
            self.assertFalse((folder / "out" / gold_eval.KEY_NAME).exists())


class ChooseGoldSetTest(unittest.TestCase):
    """Pick the plugin's gold set by default, and the repo's when its config names one."""

    def test_finds_the_plugin_folder(self) -> None:
        """Find the review folder from the module's own place, with no help from the environment."""
        with mock.patch.dict("os.environ", {}, clear=True):
            self.assertEqual(gold_eval.find_review_folder(), PLUGIN_ROOT / "review")

    def test_repo_without_config_uses_the_plugin_gold_set(self) -> None:
        """Fall back to the plugin's gold set quietly in a repo with no .readability.toml."""
        with tempfile.TemporaryDirectory() as temporary:
            repo = make_repo(Path(temporary), None)
            printed = io.StringIO()
            with contextlib.redirect_stderr(printed), contextlib.redirect_stdout(printed):
                chosen = gold_eval.choose_gold_set(start=repo)
        self.assertEqual(chosen, GOLD_SET_PATH)
        self.assertEqual(printed.getvalue(), "")

    def test_config_without_the_key_uses_the_plugin_gold_set(self) -> None:
        """Fall back to the plugin's gold set when the config has no [review] gold_set."""
        with tempfile.TemporaryDirectory() as temporary:
            repo = make_repo(Path(temporary), '[code]\nfolders = ["app"]\n')
            self.assertEqual(gold_eval.choose_gold_set(start=repo), GOLD_SET_PATH)

    def test_config_key_picks_the_repo_gold_set(self) -> None:
        """Use the gold set the repo's config names, read from the config's folder."""
        with tempfile.TemporaryDirectory() as temporary:
            repo = make_repo(Path(temporary), '[review]\ngold_set = "docs/my gold set.md"\n')
            (repo / "docs").mkdir()
            own = repo / "docs" / "my gold set.md"
            own.write_text(OWN_GOLD_SET, encoding="utf-8")
            chosen = gold_eval.choose_gold_set(start=repo / "docs")
            self.assertEqual(chosen.resolve(), own.resolve())
            ids = [example.example_id for example in gold_eval.read_examples(chosen)]
        self.assertEqual(ids, ["P01", "F01"])

    def test_config_key_to_a_missing_file_says_so(self) -> None:
        """Raise one clear line when the config names a gold set that isn't there."""
        with tempfile.TemporaryDirectory() as temporary:
            repo = make_repo(Path(temporary), '[review]\ngold_set = "missing.md"\n')
            with self.assertRaises(ConfigError) as caught:
                gold_eval.choose_gold_set(start=repo)
        self.assertIn("missing.md", str(caught.exception))
        self.assertNotIn("\n", str(caught.exception))

    def test_override_beats_the_config(self) -> None:
        """Use a gold set passed by path even when the repo's config names another one."""
        with tempfile.TemporaryDirectory() as temporary:
            repo = make_repo(Path(temporary), '[review]\ngold_set = "missing.md"\n')
            chosen = gold_eval.choose_gold_set(GOLD_SET_PATH, start=repo)
        self.assertEqual(chosen, GOLD_SET_PATH)

    def test_main_prints_one_line_for_a_bad_gold_set(self) -> None:
        """Return 1 with one line on stderr and no traceback when the gold set is missing."""
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            printed = io.StringIO()
            with contextlib.redirect_stderr(printed):
                exit_code = gold_eval.main(
                    ["build", "--out", str(folder / "out"), "--gold-set", str(folder / "no.md")]
                )
        self.assertEqual(exit_code, 1)
        self.assertEqual(len(printed.getvalue().strip().splitlines()), 1)

    def test_main_builds_from_a_repo_gold_set(self) -> None:
        """Build the blind test from a repo's own gold set when the command runs inside it."""
        with tempfile.TemporaryDirectory() as temporary:
            repo = make_repo(Path(temporary), '[review]\ngold_set = "gold.md"\n')
            (repo / "gold.md").write_text(OWN_GOLD_SET, encoding="utf-8")
            with mock.patch.object(Path, "cwd", return_value=repo):
                with contextlib.redirect_stdout(io.StringIO()):
                    exit_code = gold_eval.main(["build", "--out", str(repo / "out")])
            key = json.loads((repo / "out" / gold_eval.KEY_NAME).read_text(encoding="utf-8"))
        self.assertEqual(exit_code, 0)
        self.assertEqual(sorted(entry["real_id"] for entry in key.values()), ["F01", "P01"])


class ScoreTest(unittest.TestCase):
    """Make the score tell a miss, a false alarm and a missing answer apart."""

    def test_catches_each_kind_of_mistake(self) -> None:
        """Grade a miss, a false alarm, a missing answer and a right answer, and exit 1."""
        exit_code, printed = score_quietly(MIXED_ANSWERS)
        self.assertEqual(exit_code, 1)
        self.assertIn("B01 (F01, fail): miss", printed)
        self.assertIn("B02 (P01, pass): false alarm | the docstring says what, not why", printed)
        self.assertIn("B03 (F02, fail): no answer", printed)
        self.assertIn("B04 (P02, pass): right", printed)

    def test_perfect_answers_exit_zero(self) -> None:
        """Exit 0 when every answer is right, bullets, bold and backticks included."""
        exit_code, printed = score_quietly(PERFECT_ANSWERS)
        self.assertEqual(exit_code, 0, printed)

    def test_two_answers_for_one_example_fail(self) -> None:
        """Count an example answered both pass and fail as wrong."""
        exit_code, printed = score_quietly(PERFECT_ANSWERS + "B02 | fail | second thoughts\n")
        self.assertEqual(exit_code, 1)
        self.assertIn("B02 (P01, pass): answered both ways", printed)

    def test_unknown_id_fails(self) -> None:
        """Refuse a perfect score when an answer names an ID the key doesn't have."""
        exit_code, printed = score_quietly(PERFECT_ANSWERS + "B09 | pass\n")
        self.assertEqual(exit_code, 1)
        self.assertIn("B09", printed)


class AgentFileTest(unittest.TestCase):
    """Keep the agent file short and pointed at the brief inside the installed plugin."""

    def read_agent(self) -> tuple[str, str]:
        """Return the agent file's frontmatter and its body."""
        _, frontmatter, body = AGENT_PATH.read_text(encoding="utf-8").split("---\n", 2)
        return frontmatter, body

    def test_runs_on_sonnet_with_read_only_tools(self) -> None:
        """Run the reviewer on sonnet with tools that can read but never edit."""
        frontmatter, _ = self.read_agent()
        self.assertIn("name: code-smell-reviewer\n", frontmatter)
        self.assertIn("model: sonnet\n", frontmatter)
        self.assertIn("tools: Read, Grep, Glob, Bash\n", frontmatter)

    def test_points_at_the_brief_through_the_plugin_root(self) -> None:
        """Name the brief by a path under CLAUDE_PLUGIN_ROOT that exists in this checkout."""
        _, body = self.read_agent()
        self.assertIn("${CLAUDE_PLUGIN_ROOT}/review/reviewer-brief.md", body)
        self.assertTrue(BRIEF_PATH.is_file())

    def test_body_stays_short(self) -> None:
        """Keep the body to a few short paragraphs, since the brief carries the detail."""
        _, body = self.read_agent()
        self.assertLess(len(body.split()), 250)


if __name__ == "__main__":
    unittest.main()
