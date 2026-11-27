"""Check that the ratchet only writes or deletes files it made, wherever the baseline points."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from plainspoken.codecheck.baseline_file import is_old_baseline_file
from plainspoken.codecheck.repo_settings import find_baseline_dir
from plainspoken.config import ConfigError, load_config, stays_inside


def make_repo(tmp_path: Path, baseline: str) -> Path:
    """Build a repo folder whose config points the baseline at the given path."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".readability.toml").write_text(
        f'[code]\nfolders = ["pkg"]\nbaseline = "{baseline}"\n', encoding="utf-8"
    )
    return repo


def test_an_empty_json_file_is_never_taken_for_an_old_baseline(tmp_path: Path) -> None:
    stranger = tmp_path / "pkg.json"
    stranger.write_text("{}", encoding="utf-8")
    assert not is_old_baseline_file(stranger)


def test_a_file_with_counts_under_its_own_name_still_counts_as_old(tmp_path: Path) -> None:
    old = tmp_path / "pkg.json"
    old.write_text(json.dumps({"pkg/x.py": {"short-name": 1}}), encoding="utf-8")
    assert is_old_baseline_file(old)


@pytest.mark.parametrize("path", [".", "", "./", "pkg/..", "/abs", "../up", "C:\\counts"])
def test_the_repo_folder_itself_and_anything_outside_it_are_refused(path: str) -> None:
    assert not stays_inside(path)


def test_a_folder_below_the_repo_is_allowed() -> None:
    assert stays_inside(".readability/baseline")


@pytest.mark.skipif(os.name == "nt", reason="making a symlink needs extra rights on Windows")
def test_a_link_that_leads_out_of_the_repo_is_refused(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    repo = make_repo(tmp_path, "counts")
    (repo / "counts").symlink_to(outside, target_is_directory=True)
    readability = load_config(repo / ".readability.toml")
    with pytest.raises(ConfigError):
        find_baseline_dir(readability)
    assert list(outside.iterdir()) == []
