"""Hold the pieces every code rule shares: a finding, a parsed file and where each line sits.

The custom rules and the ruff bridge both hand back Finding objects, and both need to know which
function or class a line belongs to, so the shared code lives here instead of in either of them.
"""
from __future__ import annotations

import ast
import io
import re
import tokenize
import warnings
from dataclasses import dataclass, field
from pathlib import Path

from plainspoken.codecheck.repo_settings import CodeSettings, make_memory_settings
from plainspoken.config import relative_posix

MODULE_SCOPE = "<module>"
DEFINITION_TYPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
FUNCTION_TYPES = (ast.FunctionDef, ast.AsyncFunctionDef)

# A keep needs a reason after a spaced hyphen, so "# style: keep short-name" alone keeps nothing.
KEEP_PATTERN = re.compile(r"style:\s*keep\s+([a-z][a-z0-9-]*)\s+-\s+\S")
# The only places Python ends a line. `str.splitlines` also breaks on characters like U+2028, which
# can sit inside a string, and that would put every later line out of step with ast and tokenize.
LINE_END_PATTERN = re.compile(r"\r\n|\r|\n")


@dataclass(frozen=True)
class Finding:
    """Describe one problem the checker found, at one line of one file."""

    rule: str
    path: str
    scope: str
    detail: str
    line: int

    def to_json(self) -> dict:
        """Return the finding as a plain dict, ready for json.dumps."""
        return {
            "rule": self.rule,
            "path": self.path,
            "scope": self.scope,
            "detail": self.detail,
            "line": self.line,
        }


@dataclass(frozen=True)
class Definition:
    """Pair a function or class node with its dotted name, like "Report.build" or "main.say"."""

    node: ast.AST
    qualname: str


@dataclass
class ParsedFile:
    """Keep a file's source, its tree and the facts every rule asks about it.

    Parsing once and handing this one object to each rule keeps every rule's signature to a single
    argument, which also keeps the checker from tripping its own data-clump rule. The repo's
    settings sit on the same object for the same reason, since the name rules need its glossary
    and its root.
    """

    path: str
    source: str
    tree: ast.Module
    lines: list[str]
    comments: list[tuple[int, str]]
    settings: CodeSettings
    definitions: list[Definition] = field(default_factory=list)

    def find_scope(self, line: int) -> str:
        """Return the dotted name of the innermost function or class around a line."""
        best = MODULE_SCOPE
        best_size = None
        for definition in self.definitions:
            start = definition.node.lineno
            end = definition.node.end_lineno or start
            if start <= line <= end and (best_size is None or end - start <= best_size):
                best = definition.qualname
                best_size = end - start
        return best

    def make_finding(self, rule: str, line: int, detail: str, scope: str = "") -> Finding:
        """Build a Finding for this file, working out the scope from the line when none is given."""
        return Finding(rule, self.path, scope or self.find_scope(line), detail, line)

    def find_comment_lines(self) -> set[int]:
        """Return the lines that hold a comment and nothing else."""
        return {line for line, _ in self.comments if self.lines[line - 1].lstrip().startswith("#")}


def read_comments(source: str) -> list[tuple[int, str]]:
    """Return every real comment in the source as (line, text), skipping hashes inside strings."""
    comments = []
    try:
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if token.type == tokenize.COMMENT:
                comments.append((token.start[0], token.string))
    except (tokenize.TokenError, SyntaxError):
        return comments
    return comments


def list_definitions(tree: ast.Module) -> list[Definition]:
    """Return every function and class in the tree with its dotted name, including nested ones."""
    definitions: list[Definition] = []
    pending = [(child, "") for child in tree.body]
    while pending:
        node, prefix = pending.pop()
        children = list(ast.iter_child_nodes(node))
        qualname = prefix
        if isinstance(node, DEFINITION_TYPES):
            qualname = f"{prefix}.{node.name}" if prefix else node.name
            definitions.append(Definition(node, qualname))
        pending.extend((child, qualname) for child in children)
    definitions.sort(key=sort_definition_key)
    return definitions


def sort_definition_key(definition: Definition) -> tuple[int, int, str]:
    """Order definitions by where they start in the file, so every run lists them the same way."""
    return (definition.node.lineno, definition.node.col_offset, definition.qualname)


def parse_file(source: str, path: str, settings: CodeSettings | None = None) -> ParsedFile:
    """Parse a source file into a ParsedFile, keeping quiet about syntax warnings.

    Newer Pythons warn about things like invalid escape sequences while parsing, and those
    warnings have nothing to do with style. Without settings, the file is judged with an empty
    glossary from the working folder. The lines are split only where Python ends a line, so line
    numbers stay the same as the ones ast and tokenize give.
    """
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tree = ast.parse(source, filename=path)
    comments = read_comments(source)
    lines = LINE_END_PATTERN.split(source)
    parsed = ParsedFile(path, source, tree, lines, comments, settings or make_memory_settings())
    parsed.definitions = list_definitions(tree)
    return parsed


def read_keeps(comments: list[tuple[int, str]]) -> dict[int, set[str]]:
    """Map each line to the rules its `# style: keep <rule> - <reason>` comment keeps."""
    keeps: dict[int, set[str]] = {}
    for line, text in comments:
        for match in KEEP_PATTERN.finditer(text):
            keeps.setdefault(line, set()).add(match.group(1))
    return keeps


def sort_key(finding: Finding) -> tuple[str, int, str, str, str]:
    """Order findings by file, line and rule, so the output never depends on set order."""
    return (finding.path, finding.line, finding.rule, finding.detail, finding.scope)


def to_repo_path(path: Path, root: Path) -> str:
    """Return a path relative to the repo root in posix form, or the full path if it's outside."""
    inside = relative_posix(path, root)
    return path.resolve().as_posix() if inside is None else inside
