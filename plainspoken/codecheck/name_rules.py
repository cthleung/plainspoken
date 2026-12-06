"""Check the names a file binds: short names, glossary abbreviations, shadowed names and aliases.

The glossary and the frozen names come from the repo's `.readability.toml`, through the settings
each parsed file holds. A frozen name is read by something outside the Python code, so none of
these rules ever asks to rename one.
"""
from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

from plainspoken.codecheck.parsing import MODULE_SCOPE, Finding, ParsedFile

ALLOWED_SHORT_NAMES = {"_", "ok"}
SHORT_LIMIT = 2

# The builtins people reuse most often by accident. The list is fixed here instead of read from the
# running Python, so 3.11 and 3.15 give the same answer.
SHADOWED_BUILTINS = {
    "id", "type", "hash", "list", "dict", "str", "input", "max", "min", "sum", "len", "filter",
    "map", "format", "open", "file", "iter", "next", "vars", "dir", "object", "range", "set",
    "tuple", "bytes", "all", "any",
}

IMPORT_KIND = "import"
CLASS_KIND = "class"


@dataclass(frozen=True)
class Binding:
    """Record one name the code binds, where it was bound and what bound it."""

    name: str
    line: int
    scope: str
    kind: str
    in_class_body: bool


@dataclass(frozen=True)
class ImportEntry:
    """Record one imported name: what it would be called without `as` and what it's called now."""

    natural: str
    bound: str
    line: int


class BindingCollector(ast.NodeVisitor):
    """Walk a tree and collect every name it binds, with the scope each one is bound in."""

    def __init__(self) -> None:
        """Start at module level with nothing collected yet."""
        self.bindings: list[Binding] = []
        self.scopes: list[tuple[str, str]] = []

    def current_scope(self) -> str:
        """Return the dotted name of the scope being walked, or "<module>" at the top."""
        if not self.scopes:
            return MODULE_SCOPE
        return ".".join(name for name, _ in self.scopes)

    def add(self, name: str, line: int, kind: str) -> None:
        """Record a binding in the scope being walked."""
        in_class_body = bool(self.scopes) and self.scopes[-1][1] == CLASS_KIND
        self.bindings.append(Binding(name, line, self.current_scope(), kind, in_class_body))

    def visit_definition(self, node: ast.AST, kind: str) -> None:
        """Record a def or class name in the outer scope, then walk its inside in its own scope."""
        self.add(node.name, node.lineno, kind)
        self.scopes.append((node.name, kind))
        self.generic_visit(node)
        self.scopes.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        """Record a function and walk its body."""
        self.visit_definition(node, "function")

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        """Record an async function and walk its body."""
        self.visit_definition(node, "function")

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        """Record a class and walk its body."""
        self.visit_definition(node, CLASS_KIND)

    def visit_arg(self, node: ast.arg) -> None:
        """Record a parameter of a function or a lambda."""
        self.add(node.arg, node.lineno, "argument")
        self.generic_visit(node)

    def visit_Name(self, node: ast.Name) -> None:
        """Record a name being stored, which covers assignments, loops, with-as and walruses."""
        if isinstance(node.ctx, ast.Store):
            self.add(node.id, node.lineno, "assignment")

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        """Record the name an except clause binds, then walk the handler."""
        if node.name:
            self.add(node.name, node.lineno, "except")
        self.generic_visit(node)

    def visit_alias(self, node: ast.alias) -> None:
        """Record an import's `as` name, since only an alias is a name the author chose."""
        if node.asname:
            self.add(node.asname, node.lineno, IMPORT_KIND)

    def visit_MatchAs(self, node: ast.MatchAs) -> None:
        """Record the name a match pattern captures."""
        if node.name:
            self.add(node.name, node.lineno, "match")
        self.generic_visit(node)

    def visit_MatchStar(self, node: ast.MatchStar) -> None:
        """Record the name a starred match pattern captures."""
        if node.name:
            self.add(node.name, node.lineno, "match")

    def visit_MatchMapping(self, node: ast.MatchMapping) -> None:
        """Record the name a mapping pattern's `**rest` captures."""
        if node.rest:
            self.add(node.rest, node.lineno, "match")
        self.generic_visit(node)


def collect_bindings(parsed: ParsedFile) -> list[Binding]:
    """Return every name the file binds, in the order the walk meets them."""
    collector = BindingCollector()
    collector.visit(parsed.tree)
    return collector.bindings


def is_short(name: str) -> bool:
    """Say whether a name is one or two characters and not one of the allowed ones."""
    return len(name) <= SHORT_LIMIT and name not in ALLOWED_SHORT_NAMES


def is_module_path(base: Path, parts: list[str]) -> bool:
    """Say whether a dotted path under a folder in the repo is a module or a package."""
    target = base.joinpath(*parts)
    return target.with_suffix(".py").is_file() or (target / "__init__.py").is_file()


def find_import_base(parsed: ParsedFile, node: ast.ImportFrom) -> Path:
    """Return the folder a from-import starts in: the repo root, or the file's own package."""
    root = parsed.settings.root
    base = root
    if node.level:
        base = (root / parsed.path).parent
        for _ in range(node.level - 1):
            base = base.parent
    return base


def list_imported_modules(parsed: ParsedFile) -> set[str]:
    """Return the names of modules the file imports, as the file would refer to them.

    A from-import counts the package it starts from, the module it reads from, and any imported
    name that is itself a module in this repo, like `config` in `from shared import config`. That
    means a parameter called `store` only hides something in a file that imports from the store
    package, and a file that never imports it can use the word freely.
    """
    modules: set[str] = set()
    for node in ast.walk(parsed.tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                modules.add(alias.name.split(".")[0])
                modules.add(alias.name.split(".")[-1])
        elif isinstance(node, ast.ImportFrom):
            modules.update(list_from_import_modules(parsed, node))
    return modules


def list_from_import_modules(parsed: ParsedFile, node: ast.ImportFrom) -> set[str]:
    """Return the module names one from-import brings in, judged by the files in the repo."""
    module_parts = node.module.split(".") if node.module else []
    modules = {module_parts[0], module_parts[-1]} if module_parts else set()
    base = find_import_base(parsed, node)
    for alias in node.names:
        if alias.name != "*" and is_module_path(base, [*module_parts, alias.name]):
            modules.add(alias.name)
    return modules


def check_short_names(parsed: ParsedFile, bindings: list[Binding]) -> list[Finding]:
    """Flag every bound name of one or two characters, except `_` and `ok`."""
    return [
        Finding("short-name", parsed.path, binding.scope, binding.name, binding.line)
        for binding in bindings
        if is_short(binding.name)
    ]


def check_abbreviations(parsed: ParsedFile, bindings: list[Binding]) -> list[Finding]:
    """Flag bound names the glossary lists, leaving the short ones to the short-name rule."""
    glossary = parsed.settings.glossary
    return [
        Finding("abbreviation", parsed.path, binding.scope, binding.name, binding.line)
        for binding in bindings
        if binding.name in glossary and not is_short(binding.name)
    ]


def describe_shadow(binding: Binding, modules: set[str], package_names: frozenset[str]) -> str:
    """Say what a binding hides, or return an empty string when it hides nothing.

    Imports are what gets hidden, never the thing hiding, and a name in a class body is an
    attribute, so neither counts.
    """
    if binding.kind == IMPORT_KIND or binding.in_class_body or is_short(binding.name):
        return ""
    if binding.name in modules and binding.name in package_names:
        return f"{binding.name} hides the {binding.name} package, which this file imports"
    if binding.name in modules:
        return f"{binding.name} hides an imported module"
    if binding.name in SHADOWED_BUILTINS:
        return f"{binding.name} hides a builtin"
    return ""


def check_shadowed_names(parsed: ParsedFile, bindings: list[Binding]) -> list[Finding]:
    """Flag bound names that hide a module or package the file imports, or a builtin."""
    modules = list_imported_modules(parsed)
    findings = []
    for binding in bindings:
        detail = describe_shadow(binding, modules, parsed.settings.package_names)
        if detail:
            findings.append(
                Finding("shadowed-name", parsed.path, binding.scope, detail, binding.line)
            )
    return findings


def list_import_entries(parsed: ParsedFile) -> list[ImportEntry]:
    """Return every imported name in the file with its natural name and its bound name."""
    entries = []
    for node in ast.walk(parsed.tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                natural = alias.name.split(".")[-1] if alias.asname else alias.name.split(".")[0]
                entries.append(ImportEntry(natural, alias.asname or natural, node.lineno))
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                entries.append(ImportEntry(alias.name, alias.asname or alias.name, node.lineno))
    return entries


def check_import_aliases(parsed: ParsedFile) -> list[Finding]:
    """Flag imports renamed with `as`, unless the plain name would clash with another import."""
    entries = list_import_entries(parsed)
    findings = []
    for entry in entries:
        if entry.bound == entry.natural:
            continue
        clashes = any(
            other is not entry and entry.natural in (other.natural, other.bound)
            for other in entries
        )
        if not clashes:
            detail = f"{entry.natural} imported as {entry.bound}"
            findings.append(parsed.make_finding("import-alias", entry.line, detail))
    return findings


def check_names(parsed: ParsedFile) -> list[Finding]:
    """Run every name rule over one file, leaving the config's frozen names alone."""
    frozen = parsed.settings.frozen
    bindings = [binding for binding in collect_bindings(parsed) if binding.name not in frozen]
    findings = check_short_names(parsed, bindings)
    findings += check_abbreviations(parsed, bindings)
    findings += check_shadowed_names(parsed, bindings)
    findings += check_import_aliases(parsed)
    return findings

