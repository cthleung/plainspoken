"""Check the rules that need every scanned file at once: data clumps and duplicate code.

Both rules only mean something across the whole repo, so they run in CI and in the ratchet, and a
scan of a few paths only compares those paths with each other.
"""
from __future__ import annotations

import ast
import copy
from collections import deque
from dataclasses import dataclass
from itertools import combinations

from plainspoken.codecheck.file_rules import SELF_NAMES
from plainspoken.codecheck.parsing import FUNCTION_TYPES, Finding, ParsedFile

CLUMP_SIZE = 3
CLUMP_FUNCTIONS = 3
DUPLICATE_RUN = 5
LISTED_PARTNERS = 5
PLACEHOLDER = "_"
TEST_PREFIX = "test_"
BLOCK_FIELDS = ("body", "orelse", "finalbody")


@dataclass(frozen=True)
class Signature:
    """Record one function's parameter names, where the function is and whether it's a test."""

    path: str
    scope: str
    line: int
    names: frozenset[str]
    is_test: bool = False


@dataclass(frozen=True)
class Clump:
    """Record a set of parameter names that several functions share."""

    names: frozenset[str]
    members: frozenset[int]


@dataclass
class Block:
    """Record one list of statements, the file it's in and the block statement that holds it."""

    path: str
    statements: list[ast.stmt]
    parent: int | None
    parent_position: int | None
    shapes: list[str]


def list_signatures(parsed_files: list[ParsedFile]) -> list[Signature]:
    """Return every function's named parameters, leaving out `self`, `cls`, `_` and star ones.

    A function named `test_` something in a tests folder is marked as a test. A function nested
    inside a test is a helper, so only its own name counts.
    """
    signatures = []
    for parsed in parsed_files:
        in_tests = parsed.settings.is_test_path(parsed.path)
        for definition in parsed.definitions:
            node = definition.node
            if not isinstance(node, FUNCTION_TYPES):
                continue
            arguments = node.args
            every_arg = [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]
            names = frozenset(arg.arg for arg in every_arg) - {*SELF_NAMES, PLACEHOLDER}
            is_test = in_tests and node.name.startswith(TEST_PREFIX)
            signature = Signature(parsed.path, definition.qualname, node.lineno, names, is_test)
            signatures.append(signature)
    return signatures


def find_clumps(signatures: list[Signature]) -> list[Clump]:
    """Return every set of 3 or more names that 3 or more signatures all contain.

    Counting every 3-name combination finds clumps inside longer signatures too, and joining the
    combinations that share the same functions gives the largest set those functions share.
    """
    members_of: dict[tuple[str, ...], set[int]] = {}
    for position, signature in enumerate(signatures):
        for trio in combinations(sorted(signature.names), CLUMP_SIZE):
            members_of.setdefault(trio, set()).add(position)
    names_of: dict[frozenset[int], set[str]] = {}
    for trio, members in members_of.items():
        if len(members) >= CLUMP_FUNCTIONS:
            names_of.setdefault(frozenset(members), set()).update(trio)
    return [Clump(frozenset(names), members) for members, names in names_of.items()]


def pick_clump(clumps: list[Clump]) -> Clump:
    """Return the clump with the most names, breaking ties by the names in order."""
    return max(clumps, key=rank_clump)


def rank_clump(clump: Clump) -> tuple[int, int, list[str]]:
    """Rank a clump by how many names it has and how many functions share it."""
    return (len(clump.names), len(clump.members), sorted(clump.names, reverse=True))


def check_data_clumps(parsed_files: list[ParsedFile]) -> list[Finding]:
    """Flag every function whose parameters include a clump, once each, naming the shared set.

    Test functions are never flagged, because pytest hands them their fixtures by parameter name,
    so their parameters can't become one object. They still count toward a clump, so a fixture or
    helper that shares their parameters is flagged as usual.
    """
    signatures = list_signatures(parsed_files)
    clumps_of: dict[int, list[Clump]] = {}
    for clump in find_clumps(signatures):
        for position in clump.members:
            clumps_of.setdefault(position, []).append(clump)
    findings = []
    for position, clumps in sorted(clumps_of.items()):
        signature = signatures[position]
        if signature.is_test:
            continue
        clump = pick_clump(clumps)
        detail = f"{', '.join(sorted(clump.names))} (in {len(clump.members)} functions)"
        findings.append(
            Finding("data-clump", signature.path, signature.scope, detail, signature.line)
        )
    return findings


class ShapeMaker(ast.NodeTransformer):
    """Replace every name, parameter, attribute and constant with a placeholder."""

    def visit_Name(self, node: ast.Name) -> ast.Name:
        """Blank out a variable name."""
        node.id = PLACEHOLDER
        return node

    def visit_arg(self, node: ast.arg) -> ast.arg:
        """Blank out a parameter name and walk its annotation."""
        node.arg = PLACEHOLDER
        self.generic_visit(node)
        return node

    def visit_Attribute(self, node: ast.Attribute) -> ast.Attribute:
        """Blank out an attribute name and walk the object it hangs off."""
        node.attr = PLACEHOLDER
        self.generic_visit(node)
        return node

    def visit_Constant(self, node: ast.Constant) -> ast.Constant:
        """Blank out a constant."""
        node.value = PLACEHOLDER
        node.kind = None
        return node


def make_shape(statement: ast.stmt) -> str:
    """Return a statement's shape: its ast.dump with every name and constant blanked out."""
    blank = ShapeMaker().visit(copy.deepcopy(statement))
    return ast.dump(blank)


def list_blocks(parsed_files: list[ParsedFile]) -> list[Block]:
    """Return every statement list in the files, parents before the blocks inside them."""
    blocks: list[Block] = []
    for parsed in parsed_files:
        add_file_blocks(parsed, blocks)
    return blocks


def add_file_blocks(parsed: ParsedFile, blocks: list[Block]) -> None:
    """Add one file's statement lists to blocks, walking outer blocks before inner ones.

    A docstring at the top of a block is left out, since it's text and not a statement to copy.
    """
    pending: deque[tuple[ast.AST, int | None, int | None]] = deque()
    pending.append((parsed.tree, None, None))
    while pending:
        node, parent, parent_position = pending.popleft()
        for statements in list_statement_lists(node):
            if statements and is_lone_string(statements[0]):
                statements = statements[1:]
            shapes = [make_shape(statement) for statement in statements]
            blocks.append(Block(parsed.path, statements, parent, parent_position, shapes))
            own_index = len(blocks) - 1
            pending.extend((statement, own_index, position) for position, statement in
                           enumerate(statements))


def list_statement_lists(node: ast.AST) -> list[list[ast.stmt]]:
    """Return the statement lists directly inside a node, including handler and case bodies."""
    statement_lists = []
    for field_name in BLOCK_FIELDS:
        statements = getattr(node, field_name, None)
        if isinstance(statements, list) and statements and isinstance(statements[0], ast.stmt):
            statement_lists.append(statements)
    for handler in getattr(node, "handlers", []):
        statement_lists.append(handler.body)
    for case in getattr(node, "cases", []):
        statement_lists.append(case.body)
    return statement_lists


def find_duplicate_windows(blocks: list[Block]) -> dict[tuple[int, int], list[tuple[int, int]]]:
    """Map each run of 5 statements that appears elsewhere to the other places it appears.

    Two windows in the same block only count when they don't overlap, so six same-shaped lines in
    a row don't match themselves.
    """
    places_of: dict[tuple[str, ...], list[tuple[int, int]]] = {}
    for block_index, block in enumerate(blocks):
        for start in range(len(block.statements) - DUPLICATE_RUN + 1):
            if is_declarations(block.statements[start:start + DUPLICATE_RUN]):
                continue
            window = tuple(block.shapes[start:start + DUPLICATE_RUN])
            places_of.setdefault(window, []).append((block_index, start))
    partners: dict[tuple[int, int], list[tuple[int, int]]] = {}
    for places in places_of.values():
        for place in places:
            others = [other for other in places if not overlaps(place, other)]
            if others:
                partners[place] = others
    return partners


def is_declarations(statements: list[ast.stmt]) -> bool:
    """Say whether statements only declare things: docstrings, imports, fields and constants.

    Every module opens with the same docstring-and-imports shape, and any five dataclass fields or
    named constants match once names are blanked out. None of that is code anyone could pull into
    a function, so a run made only of those doesn't count.
    """
    return all(is_declaration(statement) for statement in statements)


def is_declaration(statement: ast.stmt) -> bool:
    """Say whether a statement is an import, a lone string, a bare annotation or a constant."""
    if isinstance(statement, (ast.Import, ast.ImportFrom)):
        return True
    if isinstance(statement, ast.Expr):
        return is_lone_string(statement)
    if isinstance(statement, (ast.Assign, ast.AnnAssign)):
        return statement.value is None or is_constant_value(statement.value)
    return False


def is_lone_string(statement: ast.stmt) -> bool:
    """Say whether a statement is just a string, like a docstring."""
    return isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Constant)


def is_constant_value(node: ast.AST) -> bool:
    """Say whether a value is built only from constants, all the way down.

    That covers literals, negative numbers and tuples, lists, sets and dicts of those. It also
    covers arithmetic and joins like `1024 ** 3` or `"a" + "b"`, f-strings made only of constants,
    and calls like `re.compile("x")` or `frozenset({"a"})`, where the function is a plain or
    dotted name and every argument is a constant. A block of module constants often holds values
    like these, and treating them as code would match every other such block once the names are
    blanked out.
    """
    if isinstance(node, ast.Constant):
        return True
    if isinstance(node, ast.UnaryOp):
        return is_constant_value(node.operand)
    if isinstance(node, ast.BinOp):
        return is_constant_value(node.left) and is_constant_value(node.right)
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return all(is_constant_value(element) for element in node.elts)
    if isinstance(node, ast.Dict):
        # A `**other` entry has no key, and its value has to be a constant like any other.
        return all(is_constant_value(key) for key in node.keys if key is not None) and all(
            is_constant_value(value) for value in node.values)
    if isinstance(node, ast.JoinedStr):
        return all(is_constant_value(part) for part in node.values)
    if isinstance(node, ast.FormattedValue):
        return is_constant_value(node.value) and (
            node.format_spec is None or is_constant_value(node.format_spec))
    if isinstance(node, ast.Call):
        return is_constant_call(node)
    return False


def is_constant_call(node: ast.Call) -> bool:
    """Say whether a call names its function plainly and passes only constants."""
    return (is_dotted_name(node.func)
            and all(is_constant_value(argument) for argument in node.args)
            and all(is_constant_value(keyword.value) for keyword in node.keywords))


def is_dotted_name(node: ast.AST) -> bool:
    """Say whether a node is a name like `Path` or a chain of attributes like `re.compile`."""
    while isinstance(node, ast.Attribute):
        node = node.value
    return isinstance(node, ast.Name)


def overlaps(place: tuple[int, int], other: tuple[int, int]) -> bool:
    """Say whether two windows are the same window or overlap inside one block."""
    return place[0] == other[0] and abs(place[1] - other[1]) < DUPLICATE_RUN


def group_runs(starts: list[int]) -> list[tuple[int, int]]:
    """Join window starts that follow each other into runs, as (first start, last start)."""
    runs: list[tuple[int, int]] = []
    for start in sorted(starts):
        if runs and start == runs[-1][1] + 1:
            runs[-1] = (runs[-1][0], start)
        else:
            runs.append((start, start))
    return runs


def describe_partners(blocks: list[Block], partners: list[tuple[int, int]]) -> str:
    """List the other places a run appears as sorted "path:line" entries, the first few only."""
    spots = sorted({
        f"{blocks[block_index].path}:{blocks[block_index].statements[start].lineno}"
        for block_index, start in partners
    })
    if len(spots) <= LISTED_PARTNERS:
        return ", ".join(spots)
    extra = len(spots) - LISTED_PARTNERS
    return f"{', '.join(spots[:LISTED_PARTNERS])} and {extra} more"


def check_duplicate_code(parsed_files: list[ParsedFile]) -> list[Finding]:
    """Flag each place where a run of 5 or more statements has the same shape as another place.

    A run inside a statement that is already part of a reported run isn't reported again, so one
    copied function gives one finding per copy instead of one per nested block.
    """
    blocks = list_blocks(parsed_files)
    partners = find_duplicate_windows(blocks)
    covered: dict[int, set[int]] = {}
    findings = []
    for block_index, block in enumerate(blocks):
        covered[block_index] = set()
        if is_inside_covered(blocks, covered, block):
            covered[block_index] = set(range(len(block.statements)))
            continue
        starts = [start for owner, start in partners if owner == block_index]
        for first, last in group_runs(starts):
            covered[block_index].update(range(first, last + DUPLICATE_RUN))
            statement = block.statements[first]
            others = describe_partners(blocks, partners[(block_index, first)])
            detail = f"{last - first + DUPLICATE_RUN} statements, also at {others}"
            findings.append(Finding("duplicate-code", block.path, "", detail, statement.lineno))
    return findings


def is_inside_covered(blocks: list[Block], covered: dict[int, set[int]], block: Block) -> bool:
    """Say whether a block sits inside a statement that a reported run already covers."""
    if block.parent is None:
        return False
    return block.parent_position in covered.get(block.parent, set())


def check_repo(parsed_files: list[ParsedFile]) -> list[Finding]:
    """Run both repo-wide rules over the files, comparing the code and the tests apart.

    A test often repeats the lines or the parameters of the code it checks, so comparing the two
    would flag the code for matching its own tests. Each side is only compared with itself, which
    also lets a clean-up of the tests lower their counts without touching the code.
    """
    findings = []
    for group in split_code_from_tests(parsed_files):
        findings += check_group(group)
    return findings


def split_code_from_tests(parsed_files: list[ParsedFile]) -> list[list[ParsedFile]]:
    """Split the files into the code and the tests, leaving out a group with no files."""
    tests = [parsed for parsed in parsed_files if parsed.settings.is_test_path(parsed.path)]
    code = [parsed for parsed in parsed_files if not parsed.settings.is_test_path(parsed.path)]
    return [group for group in (code, tests) if group]


def check_group(parsed_files: list[ParsedFile]) -> list[Finding]:
    """Run both repo-wide rules over one group of files, and fill in each duplicate's scope."""
    by_path = {parsed.path: parsed for parsed in parsed_files}
    findings = check_data_clumps(parsed_files)
    for finding in check_duplicate_code(parsed_files):
        scope = by_path[finding.path].find_scope(finding.line)
        findings.append(Finding(finding.rule, finding.path, scope, finding.detail, finding.line))
    return findings
