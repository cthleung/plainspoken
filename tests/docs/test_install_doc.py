"""Check that the install page and the README only name things that exist in the repo."""
import re
import tomllib
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
INSTALL = (REPO / "docs" / "install.md").read_text(encoding="utf-8")
README = (REPO / "README.md").read_text(encoding="utf-8")


def read_console_scripts() -> set[str]:
    """Return the command names pyproject.toml installs."""
    pyproject = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    return set(pyproject["project"]["scripts"])


def test_every_plainspoken_command_in_the_docs_is_installed():
    named = set(re.findall(r"\bplainspoken-[a-z-]+\b", INSTALL + README))
    assert named <= read_console_scripts()


def test_every_module_the_docs_run_exists():
    for module in re.findall(r"run\.sh\"? (plainspoken(?:\.[a-z_]+)+)", INSTALL):
        assert (REPO / (module.replace(".", "/") + ".py")).is_file(), module


def test_hook_ids_in_the_docs_exist_in_the_hook_file():
    hooks = yaml.safe_load((REPO / ".pre-commit-hooks.yaml").read_text(encoding="utf-8"))
    hook_ids = {hook["id"] for hook in hooks}
    assert "plainspoken-scan" in hook_ids
    assert "id: plainspoken-scan" in INSTALL


def test_relative_links_point_at_real_files():
    for text, base in ((INSTALL, REPO / "docs"), (README, REPO)):
        for target in re.findall(r"\]\(((?!https?:)[^)#]+)\)", text):
            assert (base / target).is_file(), target


def test_the_toml_sample_in_the_docs_parses_and_is_known_to_the_config_reader():
    from plainspoken.config import KNOWN_KEYS

    block = re.search(r"```toml\n(.*?)```", INSTALL, re.DOTALL).group(1)
    tables = tomllib.loads(block)
    for table, keys in tables.items():
        assert table in KNOWN_KEYS, table
        for key in keys:
            assert key in KNOWN_KEYS[table], key


def test_the_docs_have_no_em_or_en_dashes():
    for text in (INSTALL, README):
        assert "\u2014" not in text and "\u2013" not in text
