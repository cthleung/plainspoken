"""Check one file at a time for the syntax, docstring, dash and size rules.

The name rules live in name_rules.py and the rules that need the whole repo live in repo_rules.py.
"""
from __future__ import annotations

import ast
import re

from plainspoken.codecheck.parsing import (
    FUNCTION_TYPES,
    MODULE_SCOPE,
    Definition,
    Finding,
    ParsedFile,
    read_keeps,
)
from plainspoken.codecheck.rules import RULES

EM_DASH = "\u2014"
EN_DASH = "\u2013"
DASHES = (EM_DASH, EN_DASH)

LONG_FUNCTION_LINES = 40
MANY_PARAMS = 5
DEEP_NESTING = 4
SELF_NAMES = ("self", "cls")

# Section lines in the Google and numpy styles. A colon right after the word is what makes it a
# section, so "It returns the path" or "Returns are counted" passes.
SECTION_PATTERN = re.compile(r"^\s*(?:(?:Args|Arguments|Returns|Raises|Yields):|Parameters\s*$)")

NESTING_TYPES = (
    ast.If, ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith, ast.Try, ast.TryStar,
    ast.Match,
)


def find_docstring_node(node: ast.AST) -> ast.Constant | None:
    """Return the string constant that is a module's, class's or function's docstring, if any."""
    body = getattr(node, "body", None)
    if not body or not isinstance(body[0], ast.Expr):
        return None
    value = body[0].value
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        return value
    return None


def list_docstrings(parsed: ParsedFile) -> list[tuple[ast.Constant, str]]:
    """Return every docstring in the file with the scope it belongs to."""
    docstrings = []
    module_docstring = find_docstring_node(parsed.tree)
    if module_docstring is not None:
        docstrings.append((module_docstring, MODULE_SCOPE))
    for definition in parsed.definitions:
        docstring = find_docstring_node(definition.node)
        if docstring is not None:
            docstrings.append((docstring, definition.qualname))
    return docstrings


def list_docstring_keeps(parsed: ParsedFile) -> list[tuple[ast.Constant, dict[int, set[str]]]]:
    """Return each docstring that has keeps on the comment lines just above it, mapped by line.

    No comment can go inside a docstring, and ruff reports its docstring rules on the docstring's
    first line, so a keep for a docstring finding sits on its own line above the opening quotes.
    A docstring has to start on its own line, so one on the same line as its def never takes
    the comments above the def. It also needs nothing after its closing quotes, because a keep
    above it covers that whole last line. Only rules the scanner knows count, so a keep line with
    a made-up label can't hide a line from the long-function rule.
    """
    line_keeps = read_keeps(parsed.comments)
    comment_lines = parsed.find_comment_lines()
    found = []
    for docstring, _ in list_docstrings(parsed):
        if not stands_alone(parsed, docstring):
            continue
        keeps_above = {}
        line = docstring.lineno - 1
        while line in comment_lines:
            known_rules = line_keeps.get(line, set()) & RULES.keys()
            if known_rules:
                keeps_above[line] = known_rules
            line -= 1
        if keeps_above:
            found.append((docstring, keeps_above))
    return found


def stands_alone(parsed: ParsedFile, docstring: ast.Constant) -> bool:
    """Say whether a docstring has its lines to itself, with nothing before or after its quotes."""
    # ast counts columns in UTF-8 bytes, so each line is cut as bytes.
    if parsed.lines[docstring.lineno - 1].encode()[:docstring.col_offset].strip():
        return False
    closing_line = parsed.lines[(docstring.end_lineno or docstring.lineno) - 1]
    return not closing_line.encode()[docstring.end_col_offset:].strip()


def check_fstring_conditionals(parsed: ParsedFile) -> list[Finding]:
    """Flag every if/else inside an f-string's braces, at the line where the f-string starts.

    The f-string's own line is used because Python 3.11 and 3.12 disagree about the line numbers
    of nodes inside a multi-line f-string.
    """
    findings = []
    pending: list[ast.AST] = [parsed.tree]
    while pending:
        node = pending.pop()
        if isinstance(node, ast.JoinedStr):
            count = sum(isinstance(inner, ast.IfExp) for inner in ast.walk(node))
            for _ in range(count):
                findings.append(parsed.make_finding("fstring-conditional", node.lineno, "if/else"))
            continue
        pending.extend(ast.iter_child_nodes(node))
    return findings


def check_assigned_lambdas(parsed: ParsedFile) -> list[Finding]:
    """Flag a lambda assigned to a plain name, with or without an annotation."""
    findings = []
    for node in ast.walk(parsed.tree):
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        else:
            continue
        if not isinstance(node.value, ast.Lambda):
            continue
        for target in targets:
            if isinstance(target, ast.Name):
                detail = f"{target.id} = lambda"
                findings.append(parsed.make_finding("assigned-lambda", node.lineno, detail))
    return findings


def check_missing_docstrings(parsed: ParsedFile) -> list[Finding]:
    """Flag a module or a function with no docstring, including private and nested functions.

    A file with no statements at all is left alone, since an empty `__init__.py` has nothing to
    describe.
    """
    findings = []
    if parsed.tree.body and find_docstring_node(parsed.tree) is None:
        findings.append(parsed.make_finding("missing-docstring", 1, "module", MODULE_SCOPE))
    for definition in parsed.definitions:
        node = definition.node
        if isinstance(node, FUNCTION_TYPES) and find_docstring_node(node) is None:
            finding = parsed.make_finding(
                "missing-docstring", node.lineno, "function", definition.qualname
            )
            findings.append(finding)
    return findings


def check_docstring_text(parsed: ParsedFile) -> list[Finding]:
    """Flag docstrings with Args, Returns, Raises or Yields sections, and docstrings with dashes."""
    findings = []
    for docstring, scope in list_docstrings(parsed):
        section_reported = False
        for offset, text in enumerate(docstring.value.split("\n")):
            line = docstring.lineno + offset
            if not section_reported and SECTION_PATTERN.match(text):
                detail = text.strip()
                findings.append(parsed.make_finding("docstring-sections", line, detail, scope))
                section_reported = True
            if any(dash in text for dash in DASHES):
                findings.append(parsed.make_finding("dash", line, "dash in a docstring", scope))
    return findings


def check_comment_dashes(parsed: ParsedFile) -> list[Finding]:
    """Flag every comment with an em dash or an en dash in it."""
    return [
        parsed.make_finding("dash", line, "dash in a comment")
        for line, text in parsed.comments
        if any(dash in text for dash in DASHES)
    ]


def count_body_lines(parsed: ParsedFile, node: ast.AST, keep_lines: set[int]) -> int:
    """Count a function's body lines, leaving out its docstring, blank lines and docstring keeps.

    The keep lines just above a nested function's docstring are notes to the scanner rather than
    code, so they don't make the function around them any longer. Every other comment still
    counts, whether it looks like a keep or not.
    """
    body = node.body
    if find_docstring_node(node) is not None:
        body = body[1:]
    if not body:
        return 0
    first = body[0].lineno
    rows = enumerate(parsed.lines[first - 1:node.end_lineno], start=first)
    return sum(1 for line, row in rows if row.strip() and line not in keep_lines)


def count_params(node: ast.AST) -> int:
    """Count a function's parameters, including `*args` and `**kwargs` but not `self` or `cls`."""
    arguments = node.args
    positional = [*arguments.posonlyargs, *arguments.args]
    count = len(positional) + len(arguments.kwonlyargs)
    count += int(arguments.vararg is not None) + int(arguments.kwarg is not None)
    if positional and positional[0].arg in SELF_NAMES:
        count -= 1
    return count


def is_elif(parent: ast.If, child: ast.AST) -> bool:
    """Say whether an if inside another if's else is really an elif.

    The AST stores an elif as an if inside the else, and the only sign is that it starts in the
    same column as the if above it.
    """
    return (
        len(parent.orelse) == 1
        and isinstance(child, ast.If)
        and child.col_offset == parent.col_offset
    )


def list_child_blocks(statement: ast.AST, level: int) -> list[tuple[list[ast.AST], int]]:
    """Return the statement lists inside a block statement, each with the depth it sits at."""
    if isinstance(statement, ast.Match):
        return [(case.body, level) for case in statement.cases]
    blocks = [(statement.body, level)]
    if isinstance(statement, ast.If) and statement.orelse:
        orelse_level = level - 1 if is_elif(statement, statement.orelse[0]) else level
        blocks.append((statement.orelse, orelse_level))
    else:
        blocks.append((getattr(statement, "orelse", []), level))
        blocks.append((getattr(statement, "finalbody", []), level))
        blocks.extend((handler.body, level) for handler in getattr(statement, "handlers", []))
    return blocks


def measure_nesting(statements: list[ast.AST], depth: int) -> tuple[int, int]:
    """Return how deep blocks nest in these statements, and the first line that gets that deep.

    Nested functions and classes are measured on their own, so they don't add to this depth.
    """
    deepest, deepest_line = depth, 0
    for statement in statements:
        if not isinstance(statement, NESTING_TYPES):
            continue
        level = depth + 1
        if level > deepest:
            deepest, deepest_line = level, statement.lineno
        for block, block_level in list_child_blocks(statement, level):
            inner, inner_line = measure_nesting(block, block_level)
            if inner > deepest:
                deepest, deepest_line = inner, inner_line
    return deepest, deepest_line


def check_function_size(
    parsed: ParsedFile, definition: Definition, keep_lines: set[int]
) -> list[Finding]:
    """Flag one function for a long body, too many parameters or deep nesting."""
    node = definition.node
    scope = definition.qualname
    findings = []
    body_lines = count_body_lines(parsed, node, keep_lines)
    if body_lines > LONG_FUNCTION_LINES:
        detail = f"{body_lines} lines"
        findings.append(parsed.make_finding("long-function", node.lineno, detail, scope))
    params = count_params(node)
    if params > MANY_PARAMS:
        detail = f"{params} parameters"
        findings.append(parsed.make_finding("many-params", node.lineno, detail, scope))
    deepest, deepest_line = measure_nesting(node.body, 0)
    if deepest >= DEEP_NESTING:
        detail = f"{deepest} deep at line {deepest_line}"
        findings.append(parsed.make_finding("deep-nesting", node.lineno, detail, scope))
    return findings


def check_sizes(parsed: ParsedFile) -> list[Finding]:
    """Run the size rules over every function in the file."""
    keep_lines = {line for _, keeps in list_docstring_keeps(parsed) for line in keeps}
    findings = []
    for definition in parsed.definitions:
        if isinstance(definition.node, FUNCTION_TYPES):
            findings += check_function_size(parsed, definition, keep_lines)
    return findings


def check_file(parsed: ParsedFile) -> list[Finding]:
    """Run every rule in this module over one file."""
    findings = check_fstring_conditionals(parsed)
    findings += check_assigned_lambdas(parsed)
    findings += check_missing_docstrings(parsed)
    findings += check_docstring_text(parsed)
    findings += check_comment_dashes(parsed)
    findings += check_sizes(parsed)
    return findings
