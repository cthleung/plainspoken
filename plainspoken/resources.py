"""Find the files plainspoken ships beside its code: the Vale rules, the edit method and the review.

A checkout and the Claude Code plugin folder keep them at the top of the repo, in `styles/`,
`config/` and `review/`, because Vale, the rule tests and the reviewer agent look for them there. A
wheel has no repo around it, so pyproject.toml packs the same files under `plainspoken/shipped/`,
and this module looks there when the checkout copy isn't around.
"""
from __future__ import annotations

from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
CHECKOUT_ROOT = PACKAGE_DIR.parent
SHIPPED_DIR = PACKAGE_DIR / "shipped"


def find_shipped(relative: str) -> Path:
    """Return where a shipped file or folder is, looking in the checkout first and the wheel second.

    `relative` is a path from the top of the repo, like "review/gold-set.md". When neither copy
    exists, the checkout path comes back, so the caller's own error names the usual place.
    """
    for base in (CHECKOUT_ROOT, SHIPPED_DIR):
        candidate = base / relative
        if candidate.exists():
            return candidate
    return CHECKOUT_ROOT / relative


def find_styles_dir() -> Path:
    """Return the folder Vale reads as its StylesPath, which holds the Plainspoken style folder."""
    return find_shipped("styles/Plainspoken").parent
