"""Tests for the clean-context edit pass, all run without a model.

The first groups cover the kept lines, the fact checks and the reply reading. The rest covers the
config key, the command the editor runs, and the exit codes.
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from plainspoken.prose import plain_edit

REPO = Path(__file__).resolve().parent.parent.parent
DRAFT = (
    "Part of #21\n\nThe count goes from 12 to 3 in `app/run.py`.\n\n"
    "Signed-off-by: someone\nTested-by: someone else\n")
# Two kinds of line a repo might add under `keep_patterns`, on top of the issue-link default.
REPO_PATTERNS = ["^Signed-off-by:", "^Tested-by:"]
KEEP_ALL = plain_edit.KEEP_PATTERNS + REPO_PATTERNS
REPO_CONFIG = '[prose]\nkeep_patterns = ["^Signed-off-by:", "^Tested-by:"]\n'
VALE = shutil.which("vale")


@pytest.fixture(autouse=True)
def vale_missing(monkeypatch):
    """Run every test as if Vale weren't installed, so the fallback patterns do the check.

    The one test that wants the real Vale undoes this itself.
    """
    monkeypatch.setattr(plain_edit.vale_runner, "find_vale", lambda: None)


class TestKeptLines:
    def test_lines_that_must_stay_exact_become_placeholders(self):
        body, kept = plain_edit.lift_kept_lines(DRAFT, KEEP_ALL)
        assert kept == ["Part of #21", "Signed-off-by: someone", "Tested-by: someone else"]
        assert body.split("\n")[0] == "[[KEEP-1]]"
        assert "Signed-off-by:" not in body

    def test_the_defaults_keep_only_issue_links(self):
        text = "Closes #1\nFixes #2\nResolves #3\nSigned-off-by: someone\nNotes: none\n"
        _, kept = plain_edit.lift_kept_lines(text, plain_edit.KEEP_PATTERNS)
        assert kept == ["Closes #1", "Fixes #2", "Resolves #3"]
        _, kept = plain_edit.lift_kept_lines(DRAFT, plain_edit.KEEP_PATTERNS)
        assert kept == ["Part of #21"]

    def test_a_sentence_that_only_mentions_the_words_is_left_alone(self):
        body, kept = plain_edit.lift_kept_lines(
            "This is part of #21, and the Signed-off-by: line moved.", KEEP_ALL)
        assert kept == []
        assert "part of #21" in body

    def test_an_extra_pattern_is_kept_too(self):
        _, kept = plain_edit.lift_kept_lines(
            "Signed-off-by: someone\n", plain_edit.KEEP_PATTERNS + ["^Signed-off-by:"])
        assert kept == ["Signed-off-by: someone"]

    def test_placeholders_go_back_wherever_the_editor_left_them(self):
        body, kept = plain_edit.lift_kept_lines(DRAFT, KEEP_ALL)
        moved = "\n".join(reversed(body.split("\n")))
        restored, missing = plain_edit.restore_kept_lines(moved, kept)
        assert missing == []
        for line in kept:
            assert line in restored.split("\n")

    def test_a_dropped_placeholder_is_reported(self):
        body, kept = plain_edit.lift_kept_lines(DRAFT, KEEP_ALL)
        restored, missing = plain_edit.restore_kept_lines(body.replace("[[KEEP-2]]", ""), kept)
        assert missing == ["Signed-off-by: someone"]
        assert "Signed-off-by: someone" not in restored

    def test_a_placeholder_number_the_draft_never_had_stays_as_text(self):
        restored, missing = plain_edit.restore_kept_lines("[[KEEP-9]]", ["Part of #21"])
        assert restored == "[[KEEP-9]]"
        assert missing == ["Part of #21"]


class TestLostFacts:
    def test_nothing_is_lost_when_only_the_wording_changes(self):
        edit = ("Part of #21\n\nIn `app/run.py` the count drops from 12 to 3.\n\n"
                "Signed-off-by: someone\nTested-by: someone else\n")
        assert plain_edit.lost_facts(DRAFT, edit) == {"names": [], "numbers": []}

    def test_a_dropped_name_and_a_changed_number_are_listed(self):
        edit = "Part of #21\n\nThe count goes from 12 to 4 in the app runner.\n"
        assert plain_edit.lost_facts(DRAFT, edit) == {"names": ["app/run.py"], "numbers": ["3"]}

    def test_a_commit_hash_counts_as_a_number(self):
        assert plain_edit.lost_facts("Fixed in 5d0f3ab.", "Fixed.")["numbers"] == ["5d0f3ab"]


class TestReplyText:
    def test_default_model_is_opus(self):
        assert plain_edit.DEFAULT_MODEL == "opus"

    def test_shorthand_warnings_flag_claudish_tics_and_skip_kept_lines(self):
        sample = (
            'Closes #12: Operations gains "A slow run is reported".\n'
            "`DISPLAY_NAMES` gains `acme`.\n"
            "`RETRY_LIMIT = 5` is new.\n"
            "Every pin, the ones added after review included, passes.\n"
        )
        assert len(plain_edit.shorthand_warnings(sample)) == 3

    def test_shorthand_warnings_skip_lines_the_caller_asked_to_keep(self):
        sample = "`DISPLAY_NAMES` gains `acme`.\nSigned-off-by: `x` is new.\n"
        assert len(plain_edit.shorthand_warnings(sample, ["^Signed-off-by:"])) == 1

    def test_shorthand_warnings_skip_code_blocks(self):
        assert plain_edit.shorthand_warnings("```\n`A` gains `b`.\n```\n") == []

    def test_a_failed_vale_run_falls_back_to_the_patterns(self, monkeypatch):
        def refuse(*arguments, **keywords):
            raise plain_edit.vale_runner.ValeError("a rule won't load")

        monkeypatch.setattr(plain_edit.vale_runner, "find_vale", lambda: "/no/such/vale")
        monkeypatch.setattr(plain_edit.vale_runner, "lint_text", refuse)
        assert plain_edit.shorthand_warnings("`DISPLAY_NAMES` gains `acme`.\n") == [
            "changelog verb: '`DISPLAY_NAMES` gains'"]

    @pytest.mark.skipif(VALE is None, reason="Vale isn't installed")
    def test_with_vale_installed_the_shipped_rules_do_the_check(self, monkeypatch):
        monkeypatch.setattr(plain_edit.vale_runner, "find_vale", lambda: VALE)
        sample = (
            "`DISPLAY_NAMES` gains `acme`.\n\n"
            "Signed-off-by: `RETRY_LIMIT = 5` is new.\n\n"
            "```\n`A` gains `b`.\n```\n\n"
            "The cache is small. Its header says so.\n"
        )
        warnings = plain_edit.shorthand_warnings(sample, ["^Signed-off-by:"])
        # Only the first line counts: the kept line and the code block are skipped, and the
        # restart on "Its" is only a suggestion.
        assert warnings == ["Plainspoken.ChangelogVerb on line 1: 'gains'"]

    @pytest.mark.skipif(VALE is None, reason="Vale isn't installed")
    def test_a_long_sentence_is_named_by_its_opening_words(self, monkeypatch):
        monkeypatch.setattr(plain_edit.vale_runner, "find_vale", lambda: VALE)
        sentence = ("The runner writes its own settings into a temporary folder for each run "
                    "and points Vale at the rules that ship with the plugin so the results are "
                    "the same in every repo whatever settings file it has and whatever the "
                    "person has set in their own home folder today.\n")
        [warning] = plain_edit.shorthand_warnings(sentence)
        assert warning.startswith("Plainspoken.LongSentence on line 1: 'The runner writes")
        assert warning.endswith("...'")
        assert len(warning) < 120

    def test_reads_the_plain_result_object(self):
        assert plain_edit.reply_text(json.dumps({"type": "result", "result": "edited"})) == "edited"

    def test_reads_the_last_result_from_a_list_of_messages(self):
        output = json.dumps([{"type": "system"}, {"type": "assistant"},
                             {"type": "result", "result": "edited"}])
        assert plain_edit.reply_text(output) == "edited"

    def test_an_error_reply_raises(self):
        with pytest.raises(ValueError):
            plain_edit.reply_text(json.dumps(
                {"type": "result", "is_error": True, "result": "model not found"}))

    def test_an_empty_reply_raises(self):
        with pytest.raises(ValueError):
            plain_edit.reply_text(json.dumps([{"type": "system"}]))


class TestConfiguredKeepPatterns:
    def make_repo(self, tmp_path, config_text):
        (tmp_path / ".git").mkdir()
        if config_text is not None:
            (tmp_path / ".readability.toml").write_text(config_text, encoding="utf-8")
        draft = tmp_path / "draft.md"
        draft.write_text("hello\n", encoding="utf-8")
        return draft

    def test_no_config_means_no_extra_patterns(self, tmp_path):
        assert plain_edit.configured_keep_patterns(self.make_repo(tmp_path, None)) == []

    def test_a_config_without_the_key_means_no_extra_patterns(self, tmp_path):
        draft = self.make_repo(tmp_path, '[prose]\nvale = true\n')
        assert plain_edit.configured_keep_patterns(draft) == []

    def test_the_key_is_read_from_the_prose_table(self, tmp_path):
        draft = self.make_repo(
            tmp_path, '[prose]\nkeep_patterns = ["^Signed-off-by:", "^Co-authored-by:"]\n')
        assert plain_edit.configured_keep_patterns(draft) == ["^Signed-off-by:", "^Co-authored-by:"]

    def test_a_value_that_isnt_a_list_of_strings_raises(self, tmp_path):
        draft = self.make_repo(tmp_path, '[prose]\nkeep_patterns = "^Signed-off-by:"\n')
        with pytest.raises(ValueError, match="keep_patterns"):
            plain_edit.configured_keep_patterns(draft)

    def test_a_broken_config_raises_and_names_the_file(self, tmp_path):
        draft = self.make_repo(tmp_path, "[prose\n")
        with pytest.raises(ValueError, match=r"\.readability\.toml"):
            plain_edit.configured_keep_patterns(draft)

    def test_a_draft_in_a_folder_with_no_config_falls_back_to_the_working_folder(
            self, tmp_path, monkeypatch):
        repo = tmp_path / "repo"
        repo.mkdir()
        self.make_repo(repo, '[prose]\nkeep_patterns = ["^X:"]\n')
        elsewhere = tmp_path / "scratch"
        elsewhere.mkdir()
        (elsewhere / ".git").mkdir()
        monkeypatch.chdir(repo)
        assert plain_edit.configured_keep_patterns(elsewhere / "draft.md") == ["^X:"]

    def test_an_invalid_regex_is_named(self):
        with pytest.raises(ValueError, match="invalid|valid regex"):
            plain_edit.check_patterns(["^fine", "([unclosed"])


class FakeRun:
    """Stand in for subprocess.run and remember how the editor was started."""

    def __init__(self, stdout):
        self.stdout = stdout
        self.calls = []

    def __call__(self, command, **options):
        self.calls.append((command, options))
        return subprocess.CompletedProcess(command, 0, stdout=self.stdout, stderr="")


@pytest.fixture
def fake_claude(monkeypatch):
    monkeypatch.setattr(plain_edit.shutil, "which", lambda name: "/fake/bin/claude")


class TestRunEditor:
    def test_the_editor_runs_with_no_tools_in_an_empty_folder(self, monkeypatch, fake_claude):
        fake = FakeRun(json.dumps({"type": "result", "result": "edited"}))
        monkeypatch.setattr(plain_edit.subprocess, "run", fake)
        assert plain_edit.run_editor("the prompt", "opus") == "edited"
        command, options = fake.calls[0]
        assert command[:2] == ["/fake/bin/claude", "-p"]
        assert command[command.index("--model") + 1] == "opus"
        assert command[command.index("--tools") + 1] == ""
        for flag in ("--strict-mcp-config", "--no-session-persistence"):
            assert flag in command
        assert command[command.index("--output-format") + 1] == "json"
        assert options["input"] == "the prompt"
        assert options["timeout"] == plain_edit.TIMEOUT_SECONDS
        assert not Path(options["cwd"]).exists(), "the empty folder is removed afterwards"
        assert not (Path(options["cwd"]) / ".git").exists()

    def test_the_command_never_names_another_provider_or_key(self, monkeypatch, fake_claude):
        fake = FakeRun(json.dumps({"type": "result", "result": "edited"}))
        monkeypatch.setattr(plain_edit.subprocess, "run", fake)
        plain_edit.run_editor("p", "opus")
        command, options = fake.calls[0]
        assert "env" not in options, "the editor inherits the normal Claude login"
        assert not any("--settings" in part or "http" in part for part in command)

    def test_the_editor_loads_no_user_settings(self, monkeypatch, fake_claude):
        """Load only the empty folder's project settings, so no user hooks or styles reach it."""
        fake = FakeRun(json.dumps({"type": "result", "result": "edited"}))
        monkeypatch.setattr(plain_edit.subprocess, "run", fake)
        plain_edit.run_editor("p", "opus")
        command, _ = fake.calls[0]
        assert command[command.index("--setting-sources") + 1] == "project"

    def test_a_missing_claude_command_is_a_runtime_error(self, monkeypatch):
        monkeypatch.setattr(plain_edit.shutil, "which", lambda name: None)
        with pytest.raises(RuntimeError, match="isn't on PATH"):
            plain_edit.run_editor("p", "opus")

    def test_an_error_reply_becomes_a_runtime_error_that_names_the_model(
            self, monkeypatch, fake_claude):
        fake = FakeRun(json.dumps({"type": "result", "is_error": True, "result": "not logged in"}))
        monkeypatch.setattr(plain_edit.subprocess, "run", fake)
        with pytest.raises(RuntimeError, match="opus gave no edit: not logged in"):
            plain_edit.run_editor("p", "opus")


class TestMain:
    def run_main(self, monkeypatch, draft_path, *arguments):
        monkeypatch.setattr(plain_edit.sys, "argv", ["plain_edit.py", str(draft_path), *arguments])
        return plain_edit.main()

    def fake_editor(self, monkeypatch, reply):
        """Make the editor answer with `reply`, which may be a function of the prompt."""
        monkeypatch.setattr(
            plain_edit, "run_editor",
            lambda prompt, model: reply(prompt) if callable(reply) else reply)

    def make_draft(self, tmp_path, text=DRAFT):
        (tmp_path / ".git").mkdir(exist_ok=True)
        (tmp_path / ".readability.toml").write_text(REPO_CONFIG, encoding="utf-8")
        draft = tmp_path / "draft.md"
        draft.write_text(text, encoding="utf-8")
        return draft

    def test_exit_0_when_nothing_was_lost(self, tmp_path, monkeypatch, capsys):
        draft = self.make_draft(tmp_path)
        self.fake_editor(
            monkeypatch,
            "[[KEEP-1]]\n\nIn `app/run.py` the count drops from 12 to 3.\n\n"
            "[[KEEP-2]]\n[[KEEP-3]]\n")
        assert self.run_main(monkeypatch, draft) == 0
        written = (tmp_path / "draft.edited.md").read_text(encoding="utf-8")
        assert written.startswith("Part of #21\n")
        assert "Signed-off-by: someone" in written
        assert "is still there" in capsys.readouterr().out

    def test_exit_2_when_a_name_is_lost_and_the_edit_is_still_written(
            self, tmp_path, monkeypatch, capsys):
        draft = self.make_draft(tmp_path)
        self.fake_editor(
            monkeypatch, "[[KEEP-1]]\n\nThe count drops from 12 to 3.\n\n[[KEEP-2]]\n[[KEEP-3]]\n")
        assert self.run_main(monkeypatch, draft) == 2
        assert (tmp_path / "draft.edited.md").exists()
        assert "lost these names: app/run.py" in capsys.readouterr().out

    def test_exit_2_when_a_kept_line_is_dropped(self, tmp_path, monkeypatch, capsys):
        draft = self.make_draft(tmp_path)
        self.fake_editor(
            monkeypatch, "[[KEEP-1]]\n\nIn `app/run.py` the count drops from 12 to 3.\n")
        assert self.run_main(monkeypatch, draft) == 2
        assert "lost these kept lines" in capsys.readouterr().out

    def test_exit_1_when_the_editor_fails_and_nothing_is_written(
            self, tmp_path, monkeypatch, capsys):
        draft = self.make_draft(tmp_path)

        def fail(prompt, model):
            raise RuntimeError("opus gave no edit: nope")

        monkeypatch.setattr(plain_edit, "run_editor", fail)
        assert self.run_main(monkeypatch, draft) == 1
        assert not (tmp_path / "draft.edited.md").exists()
        assert "no edit was written" in capsys.readouterr().out

    def test_exit_1_when_the_editor_times_out(self, tmp_path, monkeypatch):
        draft = self.make_draft(tmp_path)

        def hang(prompt, model):
            raise subprocess.TimeoutExpired("claude", 1)

        monkeypatch.setattr(plain_edit, "run_editor", hang)
        assert self.run_main(monkeypatch, draft) == 1

    def test_exit_1_when_the_draft_is_missing(self, tmp_path, monkeypatch):
        assert self.run_main(monkeypatch, tmp_path / "nope.md") == 1

    def test_exit_1_when_a_keep_pattern_isnt_a_regex(self, tmp_path, monkeypatch, capsys):
        draft = self.make_draft(tmp_path)
        self.fake_editor(monkeypatch, "never reached")
        assert self.run_main(monkeypatch, draft, "--keep", "([bad") == 1
        assert "valid regex" in capsys.readouterr().out

    def test_a_command_line_mistake_exits_64_and_not_2(self, monkeypatch, capsys):
        """Keep exit 2 for an edit that lost something, so a typo can't look like one."""
        monkeypatch.setattr(plain_edit.sys, "argv", ["plain_edit.py", "--no-such-flag"])
        with pytest.raises(SystemExit) as caught:
            plain_edit.main()
        assert caught.value.code == plain_edit.USAGE_EXIT == 64
        assert "usage:" in capsys.readouterr().err

    def test_help_still_exits_0(self, monkeypatch):
        monkeypatch.setattr(plain_edit.sys, "argv", ["plain_edit.py", "--help"])
        with pytest.raises(SystemExit) as caught:
            plain_edit.main()
        assert caught.value.code == 0

    def test_the_docstring_lists_every_exit_code_and_no_unbacked_claims(self):
        doc = plain_edit.__doc__
        for code in ("0 means", "1 means", "2 means", "64 means"):
            assert code in doc
        assert "percent" not in doc and "every editor tested" not in doc

    def test_out_writes_somewhere_else(self, tmp_path, monkeypatch):
        draft = self.make_draft(tmp_path, "Plain text.\n")
        self.fake_editor(monkeypatch, "Plain text.\n")
        target = tmp_path / "BODY.md"
        assert self.run_main(monkeypatch, draft, "--out", str(target)) == 0
        assert target.read_text(encoding="utf-8") == "Plain text.\n"
        assert not (tmp_path / "draft.edited.md").exists()

    def test_a_pattern_from_the_config_is_lifted_before_the_edit(self, tmp_path, monkeypatch):
        (tmp_path / ".git").mkdir()
        (tmp_path / ".readability.toml").write_text(
            '[prose]\nkeep_patterns = ["^Signed-off-by:"]\n', encoding="utf-8")
        draft = tmp_path / "draft.md"
        draft.write_text("Hello.\nSigned-off-by: Someone Else\n", encoding="utf-8")
        seen = []

        def reply(prompt):
            seen.append(prompt)
            return "Hello.\n[[KEEP-1]]\n"

        self.fake_editor(monkeypatch, reply)
        assert self.run_main(monkeypatch, draft) == 0
        assert "Someone" not in seen[0], "the kept line never reaches the editor"
        edited = (tmp_path / "draft.edited.md").read_text(encoding="utf-8")
        assert "Signed-off-by: Someone" in edited

    def test_the_prompt_carries_the_method_and_the_body(self, tmp_path, monkeypatch):
        draft = self.make_draft(tmp_path, "Body text.\n")
        seen = []
        self.fake_editor(monkeypatch, lambda prompt: seen.append(prompt) or "Body text.\n")
        self.run_main(monkeypatch, draft)
        assert "<method>\n# Method: turn Claudish into plain English" in seen[0]
        assert "<body>\nBody text.\n\n</body>" in seen[0]


class TestShippedFiles:
    FILES = [
        "plainspoken/prose/plain_edit.py",
        "config/plain-english-method.md",
        "commands/plain-edit.md",
        "skills/plainspoken/SKILL.md",
        "scripts/plain_edit.sh",
    ]

    @pytest.mark.parametrize("name", FILES)
    def test_no_dash_characters_and_no_personal_paths_or_addresses(self, name):
        text = (REPO / name).read_text(encoding="utf-8")
        assert "\u2014" not in text and "\u2013" not in text
        personal = r"/Users/|/home/|[A-Za-z]:\\|\b[\w.+-]+@[\w-]+\.[A-Za-z]{2,}\b"
        assert re.search(personal, text) is None
        for sample in ("/Users/someone/x", "D:\\work", "someone@example.org"):
            assert re.search(personal, sample), "the check itself still catches each kind"

    def test_the_method_file_is_where_the_script_looks(self):
        assert plain_edit.METHOD_FILE == REPO / "config" / "plain-english-method.md"
        assert plain_edit.METHOD_FILE.is_file()

    def test_the_launcher_hands_the_module_to_run_sh(self):
        text = (REPO / "scripts" / "plain_edit.sh").read_text(encoding="utf-8")
        assert 'run.sh" plainspoken.prose.plain_edit "$@"' in text


class TestEditLosses:
    def test_the_edit_reports_names_numbers_and_kept_lines_by_kind(self, monkeypatch):
        monkeypatch.setattr(
            plain_edit, "run_editor", lambda prompt, model: "[[KEEP-1]]\n\nThe count drops.\n")
        _, lost = plain_edit.edit(DRAFT, "opus", KEEP_ALL)
        assert lost == plain_edit.LostFacts(
            names=("app/run.py",), numbers=("12", "3"),
            kept_lines=("Signed-off-by: someone", "Tested-by: someone else"))
        assert list(lost.by_kind()) == ["names", "numbers", "kept lines"]

    def test_a_kind_that_lost_nothing_is_left_out(self):
        assert plain_edit.LostFacts(numbers=("3",)).by_kind() == {"numbers": ("3",)}
        assert plain_edit.LostFacts().by_kind() == {}
