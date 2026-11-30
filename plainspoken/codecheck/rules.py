"""List every rule the code checker knows, with its family, severity and source.

The severities mean what the edit hook does with a new finding: `block` stops the edit and
`warn` lets it through with a note. A `ci` finding only shows up in the ratchet, because the rule
needs the whole repo to judge. Every rule belongs to exactly one family, and importing this
module fails if one doesn't, so a new rule can't slip into the report without a heading.
"""
from __future__ import annotations

from dataclasses import dataclass

BLOCK = "block"
WARN = "warn"
CI_ONLY = "ci"

CUSTOM = "custom"
RUFF = "ruff"

KEPT_PREFIX = "kept:"


@dataclass(frozen=True)
class Rule:
    """Describe one rule: its label, where it comes from and how hard it pushes back."""

    label: str
    family: str
    severity: str
    source: str
    description: str
    ruff_code: str = ""


FAMILIES = {
    "names": [
        "short-name",
        "abbreviation",
        "shadowed-name",
        "import-alias",
        "builtin-variable-shadowing",
        "builtin-argument-shadowing",
    ],
    "syntax": [
        "fstring-conditional",
        "assigned-lambda",
        "line-too-long",
    ],
    "docstrings": [
        "missing-docstring",
        "docstring-sections",
        "non-imperative-mood",
        "missing-terminal-punctuation",
        "unnecessary-multiline-docstring",
        "blank-line-before-function",
        "blank-line-after-function",
        "incorrect-blank-line-after-class",
        "missing-blank-line-after-summary",
        "docstring-tab-indentation",
        "under-indentation",
        "over-indentation",
        "new-line-after-last-paragraph",
        "surrounding-whitespace",
        "blank-line-before-class",
        "multi-line-summary-first-line",
    ],
    "comments": ["dash"],
    "size": ["long-function", "many-params", "deep-nesting"],
    "duplication": ["data-clump", "duplicate-code"],
    "ruff-hygiene": [
        "unused-import",
        "unused-variable",
        "mutable-argument-default",
        "bare-except",
        "blind-except",
        "try-except-pass",
    ],
}

# Each custom entry is (label, severity, description), and each ruff entry adds the ruff code
# before the description. The family comes from FAMILIES.
CUSTOM_TABLE = [
    ("short-name", BLOCK, "A bound name has one or two characters."),
    ("abbreviation", BLOCK, "A bound name is in the repo's rename glossary."),
    ("shadowed-name", BLOCK, "A bound name hides an imported module, a package or a builtin."),
    ("import-alias", BLOCK, "An import is renamed with `as` when nothing would clash."),
    ("fstring-conditional", BLOCK, "An f-string has an if/else inside its braces."),
    ("assigned-lambda", BLOCK, "A lambda is given a name instead of being a def."),
    ("missing-docstring", BLOCK, "A module or a function has no docstring."),
    ("docstring-sections", BLOCK, "A docstring has an Args, Returns, Raises or Yields block."),
    ("dash", BLOCK, "A docstring or a comment has an em dash or an en dash."),
    ("long-function", WARN, "A function body runs past 40 lines."),
    ("many-params", WARN, "A function takes more than 5 parameters."),
    ("deep-nesting", WARN, "A function nests its blocks 4 deep or more."),
    ("data-clump", CI_ONLY, "The same 3 or more parameters travel through 3 or more functions."),
    ("duplicate-code", CI_ONLY, "A run of 5 or more statements has the same shape somewhere else."),
]

RUFF_TABLE = [
    ("line-too-long", WARN, "E501", "A line is longer than 100 characters."),
    ("builtin-variable-shadowing", BLOCK, "A001", "A variable hides a builtin."),
    ("builtin-argument-shadowing", BLOCK, "A002", "An argument hides a builtin."),
    ("unused-import", WARN, "F401", "An import is never used."),
    ("unused-variable", WARN, "F841", "A local variable is assigned and never read."),
    ("mutable-argument-default", WARN, "B006", "An argument defaults to a list, dict or set."),
    ("bare-except", WARN, "E722", "An except clause names no error type."),
    ("blind-except", WARN, "BLE001", "An except clause catches every Exception."),
    ("try-except-pass", WARN, "S110", "An except clause does nothing but pass."),
    ("non-imperative-mood", WARN, "D401", "A docstring doesn't open with a command."),
    ("missing-terminal-punctuation", WARN, "D415", "A docstring's first line has no full stop."),
    ("unnecessary-multiline-docstring", WARN, "D200", "A one-line docstring spans lines."),
    ("blank-line-before-function", WARN, "D201", "A blank line sits before a docstring."),
    ("blank-line-after-function", WARN, "D202", "A blank line sits after a function docstring."),
    ("incorrect-blank-line-after-class", WARN, "D204", "No blank line follows a class docstring."),
    ("missing-blank-line-after-summary", WARN, "D205", "The summary line runs into the rest."),
    ("docstring-tab-indentation", WARN, "D206", "A docstring is indented with tabs."),
    ("under-indentation", WARN, "D207", "A docstring line is indented too little."),
    ("over-indentation", WARN, "D208", "A docstring line is indented too much."),
    ("new-line-after-last-paragraph", WARN, "D209", "Closing quotes share the last text line."),
    ("surrounding-whitespace", WARN, "D210", "A docstring starts or ends with spaces."),
    ("blank-line-before-class", WARN, "D211", "A blank line sits before a class docstring."),
    ("multi-line-summary-first-line", WARN, "D212", "A long docstring starts on line two."),
]


def find_family_of() -> dict[str, str]:
    """Map each label to its family, and fail if a label sits in two families or in none.

    It also fails when FAMILIES names a label that no rule has, so a renamed rule can't leave a
    stale entry behind.
    """
    family_of: dict[str, str] = {}
    for family, labels in FAMILIES.items():
        for label in labels:
            if label in family_of:
                home = family_of[label]
                raise ValueError(f"plainspoken rules: {label} is in {home} and {family}")
            family_of[label] = family
    table_labels = {entry[0] for entry in [*CUSTOM_TABLE, *RUFF_TABLE]}
    missing = sorted(table_labels - family_of.keys())
    if missing:
        raise ValueError(f"plainspoken rules: give these labels a family in FAMILIES: {missing}")
    stale = sorted(family_of.keys() - table_labels)
    if stale:
        raise ValueError(f"plainspoken rules: FAMILIES names labels with no rule: {stale}")
    return family_of


def build_rules() -> dict[str, Rule]:
    """Turn the two tables into Rule objects keyed by label, each with its family filled in."""
    family_of = find_family_of()
    built: dict[str, Rule] = {}
    for label, severity, description in CUSTOM_TABLE:
        built[label] = Rule(label, family_of[label], severity, CUSTOM, description)
    for label, severity, ruff_code, description in RUFF_TABLE:
        built[label] = Rule(label, family_of[label], severity, RUFF, description, ruff_code)
    return built


RULES = build_rules()
RUFF_LABELS = {rule.ruff_code: rule.label for rule in RULES.values() if rule.source == RUFF}
# The ruff codes the scanner asks for on the command line, so a repo with no ruff config of its own
# still gets every mapped rule, and one with its own selection doesn't drop any.
RUFF_CODES = tuple(sorted(RUFF_LABELS))


def base_label(label: str) -> str:
    """Return the rule label behind a finding label, so "kept:short-name" gives "short-name"."""
    return label.removeprefix(KEPT_PREFIX)


def is_known_label(label: str) -> bool:
    """Say whether a finding label is a rule, or a kept finding of a rule."""
    return base_label(label) in RULES


def source_of_label(label: str) -> str:
    """Return where a finding label's rule comes from, including a kept label's rule.

    A label no rule has any more counts as custom, so its old baseline entries show up as fixed.
    """
    rule = RULES.get(base_label(label))
    if rule is None:
        return CUSTOM
    return rule.source
