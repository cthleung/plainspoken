"""Check that a plain pip install carries everything the commands read, and that the versions agree.

pre-commit installs plainspoken with pip, so the wheel has to hold the Vale rules, the edit method
and the reviewer's files that a checkout keeps at the top of the repo. Building a wheel needs
setuptools, which the tests don't install, so these tests read pyproject.toml's packing lists and
check them against the files instead.
"""
from __future__ import annotations

import json
import tomllib
from pathlib import Path

import yaml

from plainspoken import resources
from plainspoken.codecheck import gate
from plainspoken.prose import vale_runner

REPO = Path(__file__).resolve().parents[2]
PYPROJECT = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
SETUPTOOLS = PYPROJECT["tool"]["setuptools"]


def test_the_plugin_marketplace_and_package_versions_match():
    plugin = json.loads((REPO / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    marketplace = json.loads(
        (REPO / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8")
    )
    [entry] = marketplace["plugins"]
    assert plugin["version"] == entry["version"] == PYPROJECT["project"]["version"]


def test_every_python_package_is_listed():
    """List every folder with an __init__.py, since the packages are named one by one."""
    found = {
        path.parent.relative_to(REPO).as_posix().replace("/", ".")
        for path in (REPO / "plainspoken").rglob("__init__.py")
    }
    assert found <= set(SETUPTOOLS["packages"])


def test_every_shipped_folder_is_packed_and_its_globs_match_files():
    for package, folder in SETUPTOOLS["package-dir"].items():
        assert package in SETUPTOOLS["packages"], package
        for pattern in SETUPTOOLS["package-data"][package]:
            assert sorted((REPO / folder).glob(pattern)), f"{folder}/{pattern} matches nothing"


def test_every_vale_rule_is_packed():
    globs = SETUPTOOLS["package-data"]["plainspoken.shipped.styles.Plainspoken"]
    folder = REPO / SETUPTOOLS["package-dir"]["plainspoken.shipped.styles.Plainspoken"]
    packed = {path.name for pattern in globs for path in folder.glob(pattern)}
    assert packed == {path.name for path in (REPO / "styles" / "Plainspoken").iterdir()}


def test_the_commands_read_the_files_the_wheel_packs():
    """Point each shipped path the code reads at a file the packing lists cover."""
    packed_roots = {folder.split("/")[0] for folder in SETUPTOOLS["package-dir"].values()}
    for relative in ("styles/Plainspoken", "config/plain-english-method.md", "review/gold-set.md"):
        assert relative.split("/")[0] in packed_roots
        assert resources.find_shipped(relative) == REPO / relative


def test_find_shipped_falls_back_to_the_wheel_copy(tmp_path, monkeypatch):
    checkout = tmp_path / "site-packages"
    shipped = checkout / "plainspoken" / "shipped"
    (shipped / "review").mkdir(parents=True)
    (shipped / "review" / "gold-set.md").write_text("# Gold set\n", encoding="utf-8")
    monkeypatch.setattr(resources, "CHECKOUT_ROOT", checkout)
    monkeypatch.setattr(resources, "SHIPPED_DIR", shipped)
    assert resources.find_shipped("review/gold-set.md") == shipped / "review" / "gold-set.md"
    assert resources.find_shipped("review/missing.md") == checkout / "review" / "missing.md"


def test_the_pre_commit_hooks_run_the_packaged_commands():
    hooks = yaml.safe_load((REPO / ".pre-commit-hooks.yaml").read_text(encoding="utf-8"))
    entries = {hook["id"]: hook["entry"] for hook in hooks}
    assert entries == {
        "plainspoken-scan": "plainspoken-gate --when commit",
        "plainspoken-prose": "plainspoken-prose --configured-only",
    }
    assert all(hook["language"] == "python" for hook in hooks)


def test_both_hook_commands_are_silent_in_a_repo_without_a_config(tmp_path, monkeypatch, capsys):
    (tmp_path / ".git").mkdir()
    notes = tmp_path / "notes.md"
    notes.write_text("It runs. It stops here now.\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert gate.main(["--when", "commit"]) == 0
    assert vale_runner.main(["--configured-only", str(notes)]) == 0
    assert capsys.readouterr() == ("", "")
