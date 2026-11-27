"""Check that scripts/run.sh runs a module from the plugin folder with no install step."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
RUN_SH = REPO_ROOT / "scripts" / "run.sh"
RUN_MODULE = REPO_ROOT / "scripts" / "run_module.py"


def launcher_commands() -> list[list[str]]:
    """Return the ways to start a module: through run_module.py, and through run.sh."""
    commands = [[sys.executable, "-I", str(RUN_MODULE)]]
    if shutil.which("bash") and sys.platform != "win32":
        commands.append(["bash", str(RUN_SH)])
    return commands


@pytest.fixture(params=launcher_commands(), ids=lambda command: Path(command[-1]).name)
def launcher(request):
    """Run each test through every way of starting a module."""
    return request.param


def test_plugin_package_imports_from_another_folder(tmp_path, launcher):
    result = subprocess.run(
        [*launcher, "plainspoken.config"], capture_output=True, cwd=tmp_path, timeout=30
    )
    assert (result.returncode, result.stdout, result.stderr) == (0, b"", b"")


def test_arguments_and_stdin_reach_the_module(tmp_path, launcher):
    result = subprocess.run(
        [*launcher, "json.tool", "--compact"],
        input=b'{"a": [1, 2]}',
        capture_output=True,
        cwd=tmp_path,
        timeout=30,
    )
    assert result.returncode == 0
    assert json.loads(result.stdout) == {"a": [1, 2]}


@pytest.mark.parametrize("arguments", [[], ["plainspoken.no_such_module"], ["no_such_package.x"]])
def test_missing_module_gives_one_line(tmp_path, launcher, arguments):
    result = subprocess.run([*launcher, *arguments], capture_output=True, cwd=tmp_path, timeout=30)
    assert result.returncode == 1
    assert result.stdout == b""
    assert len(result.stderr.decode("utf-8").strip().splitlines()) == 1


@pytest.mark.skipif(shutil.which("bash") is None or sys.platform == "win32", reason="needs bash")
@pytest.mark.parametrize("entry", ["", ".", "tools"], ids=["empty", "dot", "relative"])
def test_run_sh_skips_a_python3_in_a_relative_path_entry(tmp_path, entry):
    """Leave out PATH entries that point into the working folder, which could hold a python3."""
    planted_folder = tmp_path / (entry or ".")
    planted_folder.mkdir(exist_ok=True)
    planted = planted_folder / "python3"
    planted.write_text(f"#!/bin/sh\ntouch '{tmp_path}/planted-python-ran'\nexit 0\n", "utf-8")
    planted.chmod(0o755)
    path = f"{entry}:{os.environ['PATH']}"
    result = subprocess.run(
        ["bash", str(RUN_SH), "plainspoken.config"], capture_output=True, cwd=tmp_path,
        env={**os.environ, "PATH": path}, timeout=30,
    )
    assert not (tmp_path / "planted-python-ran").exists()
    assert (result.returncode, result.stdout, result.stderr) == (0, b"", b"")


@pytest.mark.skipif(shutil.which("bash") is None or sys.platform == "win32", reason="needs bash")
def test_run_sh_with_only_relative_path_entries_runs_nothing(tmp_path):
    """Stop with one line when no PATH entry is absolute, since an empty PATH means this folder."""
    planted = tmp_path / "python3"
    planted.write_text(f"#!/bin/sh\ntouch '{tmp_path}/planted-python-ran'\nexit 0\n", "utf-8")
    planted.chmod(0o755)
    result = subprocess.run(
        ["/bin/bash", str(RUN_SH), "plainspoken.config"], capture_output=True, cwd=tmp_path,
        env={**os.environ, "PATH": "."}, timeout=30,
    )
    assert not (tmp_path / "planted-python-ran").exists()
    assert result.returncode == 1
    assert b"no Python 3.11 or newer" in result.stdout
