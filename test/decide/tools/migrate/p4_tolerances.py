"""Give each tolerance literal of the DECIDE Python tests the name of ``testkit/oracle/tolerance.py`` that fits it.

The input is the uses table: one row per tolerance use, as the tolerance map derives it from the tree (``file``,
``line``, ``kind``, ``setting``, ``src``, ``role``, ``names`` and ``effect`` are read; other columns are ignored).
``kind`` is ``approx``, ``isclose``, ``compare`` or ``helper_call`` (a helper's tolerance at one of its calls);
``names`` lists the use's parts, ``<form> <NAME>`` separated by ``;``, each naming the constant of tolerance.py whose
value the map found equal; ``src`` says what the use compares (``D`` DeciDB, ``O`` an oracle, ``L`` a literal, ``P``
Python arithmetic). A row whose ``effect`` is not ``same``, or a part whose name is not a constant of tolerance.py,
changes nothing.

The naming rule. A part's name fits its use unless the name's reason is the Gurobi oracle (``ORACLE_INTEGRALITY``,
``ORACLE_GAP``, ``SQUARE``, ``WHOLE``, ``BIG_M``) and neither side of the use is an oracle (no ``O`` in ``src``).
Each part is placed on the literals that hold its number:

- ``approx``: the ``rel`` or ``abs`` argument of the ``approx`` calls on the row's line; ``isclose``: ``rel_tol`` or
  ``abs_tol``. A part with no such argument uses the function's default and has no literal.
- ``compare``: the comparisons on the row's line (none inside ``approx`` or ``isclose``). Their tolerance terms are
  the nonzero numbers of magnitude at most 0.06, the names that say tolerance (``tol``, ``eps``) and the names
  imported from tolerance.py; in a comparison of ``abs(a - b)`` with none, every other number outside the ``abs``
  call.
- ``helper_call``: as its setting says, the default of the helper's tolerance parameter (``default``), the call's
  keyword (``tol=...``) or positional argument (``positional X``), or the comparison at a line of the helper's body
  (``fixed in the body (F:N)``).

A tolerance term that is a name is followed to what binds it: a parameter's default, the assignments in the
function that uses it, or else the module's assignments; a conditional takes both branches, and ``max`` or ``min``
their arguments. A ``1`` inside ``max`` is the floor of a scaled tolerance and is never placed. A literal is placed
when its value equals the name's exactly (float equality). Every literal takes one decision from all the parts placed
on it: the name, when every part names it and fits; the literal kept, with a trailing comment that says why the name
does not fit, when every part names it and none fits. Parts that disagree on one literal stop the run.

An edit replaces the literal's text by the name (``-1e-6`` becomes ``-SOLVER``) and adds the names to one
``from testkit.oracle.tolerance import ...`` per file (an existing one is extended, else one is added after the
module's last import before its first definition). A name that the module or a function around the literal already
binds (``symtable``) stops the run: the name there would read that binding, not the tolerance. A kept literal's
comment goes at the end of its line, or on a line of its own above it when the end of the line holds a comment or
the line would pass 120 columns.

Each changed file is checked before anything is written: its new AST must equal its old AST with each placed
literal turned into its name and the import added, and a file that was Black-clean is formatted with Black, with the
repository's options. A dry run prints the unified diff of every change and the placement of every part.

Usage, with the test environment's Python (it provides Black)::

    test/decide/.venv/bin/python3 -B p4_tolerances.py ROOT --uses USES.tsv            # dry run
    test/decide/.venv/bin/python3 -B p4_tolerances.py ROOT --uses USES.tsv --write    # apply it
    test/decide/.venv/bin/python3 -B p4_tolerances.py --self-test                     # the probes

ROOT is ``test/decide``, the folder the table's paths are relative to and that holds ``testkit/oracle/tolerance.py``.
The table must be derived from the tree it is run on: a row whose node is not on its line stops the run.
``--write`` runs only when git reports no unstaged change and no untracked file under ROOT outside this script's
folder. Exit status: 0 nothing to change, or every change written; 1 a dry run with changes pending; 2 a row whose
node is missing, parts that disagree, a name already bound, a file that does not parse or fails its self-check, or an
unstaged change for ``--write``; nothing is written then. ``--self-test [DIR]`` runs every probe folder in DIR
(``*.before`` inputs with their ``*.after`` results, a ``uses.tsv`` and ``expect.json``) and two checks in throwaway
git repositories; it exits 0 when all pass, else 1.
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import csv
import difflib
import functools
import io
import json
import os
import re
import shutil
import subprocess
import symtable
import sys
import tempfile
import tokenize
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

import black

OWN_FOLDER = Path(__file__).resolve().parent
BLACK_MODE = black.Mode(line_length=120, string_normalization=False)
NAMES_MODULE = "testkit/oracle/tolerance.py"
IMPORT_FROM = "testkit.oracle.tolerance"
ORACLE_REASONS = frozenset({"ORACLE_INTEGRALITY", "ORACLE_GAP", "SQUARE", "WHOLE", "BIG_M"})
KINDS = frozenset({"approx", "isclose", "compare", "helper_call"})
SMALL = 0.06
TOL_NAME = re.compile(r"(?i)(tol|(^|_)eps(ilon)?($|_))")
PART = re.compile(r"(?P<form>\w+) (?P<name>[A-Z][A-Z0-9_]*)(?: \(.*\))?")
HELPER = re.compile(r"(?P<helper>\w+)\(\) (?P<how>.+) -> \S+ \(def (?P<file>[^:()]+):(?P<line>\d+)\)")
KEYWORD = re.compile(r"(?P<keyword>\w+)=\S+")
POSITIONAL = re.compile(r"positional (?P<text>.+)")
BODY = re.compile(r"fixed in the body \([^:()]+:(?P<line>\d+)\)")
MAX_COLUMNS = 120
SOURCES = {"D": "DeciDB", "O": "the oracle", "L": "a literal", "P": "Python arithmetic"}
ROLES = {
    "bound": "a slack on DeciDB's rows",
    "zero": "a zero threshold",
    "separate": "a separation margin",
    "integral": "an integrality check",
}


class CodemodError(Exception):
    """A table or a file the script cannot apply safely; the run fails and writes nothing."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Part:
    """One part of a use: its form (``abs``, ``rel``, ``rel_tol``, ``abs_tol``, ``scaled``) and its name."""

    form: str
    name: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Row:
    """One row of the uses table, with the parts whose name is a constant of tolerance.py."""

    file: str
    line: int
    kind: str
    setting: str
    src: str
    role: str
    parts: tuple[Part, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class Decision:
    """What one part decides for a literal it is placed on: the name, or (``fits`` false) the literal kept, for the
    reason ``why``."""

    name: str
    fits: bool
    why: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Site:
    """A numeric literal: its file and the position of its node."""

    file: str
    line: int
    column: int
    end: int


@dataclass(frozen=True, slots=True, kw_only=True)
class Change:
    """A changed file: its old and new bytes, whether Black formatted it, and the counts of its edits."""

    file: str
    old: bytes
    new: bytes
    formatted: bool
    renamed: int
    kept: int


# ---------------------------------------------------------------------------------------------------------------
# The names and the table
# ---------------------------------------------------------------------------------------------------------------


def number(node: ast.AST, known: dict[str, float]) -> float | None:
    """The value of a number, an earlier name or a product of them (``N1_SOLVER = 2 * QUADRATIC``), or None."""
    if is_numeric(node):
        return node.value
    if isinstance(node, ast.Name):
        return known.get(node.id)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
        factors = number(node.left, known), number(node.right, known)
        return None if None in factors else factors[0] * factors[1]
    return None


def load_names(path: Path) -> dict[str, float]:
    """The numeric constants of tolerance.py (``NAME: Final = value`` at its top level), each with its value."""
    known: dict[str, float] = {}
    for node in ast.parse(path.read_bytes()).body:
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            value = number(node.value, known)
            if value is not None:
                known[node.target.id] = value
    return known


def parse_parts(text: str, names: dict[str, float]) -> tuple[Part, ...]:
    """The parts of a ``names`` cell that name a constant of tolerance.py."""
    parts = []
    for piece in text.split(";"):
        match = PART.fullmatch(piece.strip())
        if match and match["name"] in names:
            parts.append(Part(form=match["form"], name=match["name"]))
    return tuple(parts)


def load_rows(path: Path, names: dict[str, float]) -> tuple[list[Row], int]:
    """The rows of the table that can change a literal (``effect`` same, a known kind and at least one part), and
    the number of the others."""
    rows, others = [], 0
    with path.open(newline="", encoding="utf-8") as handle:
        for record in csv.DictReader(handle, delimiter="\t"):
            parts = parse_parts(record["names"], names)
            if record["effect"] != "same" or record["kind"] not in KINDS or not parts:
                others += 1
                continue
            rows.append(
                Row(
                    file=record["file"],
                    line=int(record["line"]),
                    kind=record["kind"],
                    setting=record["setting"],
                    src=record["src"],
                    role=record["role"],
                    parts=parts,
                )
            )
    return rows, others


def category(row: Row) -> str:
    """What a use compares, in words: its role, or its two sources."""
    if row.role in ROLES:
        return ROLES[row.role]
    sides = [SOURCES.get(letter) for letter in row.src.split("~")]
    if len(sides) == 2 and all(sides):
        return f"{sides[0]} against {sides[1]}"
    return "a comparison"


def decide(row: Row, part: Part) -> Decision:
    """The naming rule: an oracle-reason name fits only a use with an oracle on one side."""
    if part.name in ORACLE_REASONS and "O" not in row.src:
        return Decision(name=part.name, fits=False, why=category(row))
    return Decision(name=part.name, fits=True, why="")


# ---------------------------------------------------------------------------------------------------------------
# One parsed file
# ---------------------------------------------------------------------------------------------------------------


def call_name(node: ast.AST) -> str | None:
    """The name a call's function is written with: ``f`` for ``f(...)`` and ``m.f(...)``."""
    func = node.func if isinstance(node, ast.Call) else None
    if isinstance(func, ast.Name):
        return func.id
    return func.attr if isinstance(func, ast.Attribute) else None


def is_numeric(node: ast.AST) -> bool:
    """Whether the node is a number literal (not a bool)."""
    return isinstance(node, ast.Constant) and type(node.value) in (int, float)


class Source:
    """One parsed file: its bytes, its tree and each node's parent."""

    def __init__(self, file: str, data: bytes) -> None:
        self.file = file
        self.data = data
        self.tree = ast.parse(data)
        self.parent: dict[ast.AST, ast.AST] = {}
        for node in ast.walk(self.tree):
            for child in ast.iter_child_nodes(node):
                self.parent[child] = node

    def ancestors(self, node: ast.AST) -> Iterator[ast.AST]:
        """The node's parents, innermost first."""
        while node in self.parent:
            node = self.parent[node]
            yield node

    def nodes_at(self, line: int, kind: type, name: str | None = None) -> list[ast.AST]:
        """The nodes of type ``kind`` that start on ``line`` (calls: of the function ``name``)."""
        return [
            node
            for node in ast.walk(self.tree)
            if isinstance(node, kind) and node.lineno == line and (name is None or call_name(node) == name)
        ]

    def inside_judge_call(self, node: ast.AST) -> bool:
        """Whether a comparison holds or sits in an ``approx`` or ``isclose`` call, which its own row covers."""
        around = (call_name(parent) for parent in self.ancestors(node))
        within = (call_name(sub) for sub in ast.walk(node))
        return any(name in ("approx", "isclose") for name in [*around, *within])

    def function(self, line: int, name: str) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
        """The function ``name`` defined on ``line``."""
        found = [
            node
            for node in ast.walk(self.tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name and node.lineno == line
        ]
        return found[0] if found else None


def keyword(call: ast.Call, name: str, position: int | None = None) -> ast.expr | None:
    """The argument ``name`` of a call, given by keyword or at ``position``."""
    for item in call.keywords:
        if item.arg == name:
            return item.value
    if position is not None and len(call.args) > position:
        return call.args[position]
    return None


def defaults(function: ast.FunctionDef | ast.AsyncFunctionDef) -> dict[str, ast.expr]:
    """Each parameter of a function that has a default, with the default."""
    args = function.args
    positional = args.posonlyargs + args.args
    pairs = list(zip(positional[len(positional) - len(args.defaults) :], args.defaults))
    pairs += [(arg, default) for arg, default in zip(args.kwonlyargs, args.kw_defaults) if default is not None]
    return {arg.arg: default for arg, default in pairs}


def parameters(function: ast.AST) -> set[str]:
    """The parameter names of a function."""
    args = function.args
    return {arg.arg for arg in args.posonlyargs + args.args + args.kwonlyargs}


def own_statements(body: list[ast.stmt]) -> Iterator[ast.AST]:
    """The nodes of a block, nested blocks included, but not the bodies of the functions and classes it defines."""
    pending: list[ast.AST] = list(body)
    while pending:
        node = pending.pop()
        yield node
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            pending.extend(ast.iter_child_nodes(node))


def assigned_values(body: list[ast.stmt], name: str) -> list[ast.expr]:
    """The values a block assigns to ``name`` (``name = v`` and ``name: T = v``)."""
    values = []
    for node in own_statements(body):
        targets = node.targets if isinstance(node, ast.Assign) else []
        if isinstance(node, ast.AnnAssign) and node.value is not None:
            targets = [node.target]
        if any(isinstance(target, ast.Name) and target.id == name for target in targets):
            values.append(node.value)
    return values


def imported_names(tree: ast.Module) -> set[str]:
    """The names the module imports from tolerance.py under their own names, at its top level."""
    return {
        alias.name
        for node in tree.body
        if isinstance(node, ast.ImportFrom) and node.module == IMPORT_FROM
        for alias in node.names
        if alias.asname is None
    }


def walked(nodes: list[ast.AST]) -> Iterator[ast.AST]:
    """Every node under each of ``nodes``, itself included."""
    for node in nodes:
        yield from ast.walk(node)


def tolerance_parts(node: ast.AST) -> list[ast.AST]:
    """The parts of a tolerance expression that can hold its literals: a conditional's two branches and the
    arguments of ``max`` and ``min``."""
    if isinstance(node, ast.IfExp):
        return [node.body, node.orelse]
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("max", "min"):
        return list(node.args)
    return []


def binding_function(source: Source, name: ast.Name) -> ast.AST | None:
    """The innermost function around ``name`` that binds it, as a parameter or by assignment."""
    for scope in source.ancestors(name):
        if isinstance(scope, ast.Lambda) and name.id in parameters(scope):
            return scope
        if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if name.id in parameters(scope) or assigned_values(scope.body, name.id):
                return scope
    return None


def bound_values(source: Source, name: ast.Name) -> list[ast.expr]:
    """What ``name`` takes: the default of the parameter it is, the assignments of the function that binds it,
    else the module's assignments."""
    scope = binding_function(source, name)
    if scope is None:
        return assigned_values(source.tree.body, name.id)
    if name.id in parameters(scope):
        default = None if isinstance(scope, ast.Lambda) else defaults(scope).get(name.id)
        return [] if default is None else [default]
    return assigned_values(scope.body, name.id)


# ---------------------------------------------------------------------------------------------------------------
# Placing a part on its literals
# ---------------------------------------------------------------------------------------------------------------


class Placer:
    """Finds the literals that hold a use's tolerance, following names to what binds them."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.sources: dict[str, Source] = {}

    def source(self, file: str) -> Source:
        """The parsed file, read once."""
        if file not in self.sources:
            path = self.root / file
            if not path.is_file():
                raise CodemodError(f"{file}: no such file under ROOT")
            try:
                self.sources[file] = Source(file, path.read_bytes())
            except SyntaxError as error:
                raise CodemodError(f"{file}: does not parse: {error}") from error
        return self.sources[file]

    def operands(self, row: Row, part: Part) -> list[tuple[Source, ast.AST, bool]]:
        """The expressions that hold the part's tolerance, each with its file and whether it is a comparison
        (whose tolerance terms are picked out of it) rather than the tolerance itself."""
        source = self.source(row.file)
        if row.kind == "helper_call":
            return self.helper_operands(source, row)
        if row.kind == "compare":
            nodes = [node for node in source.nodes_at(row.line, ast.Compare) if not source.inside_judge_call(node)]
            return self.found(row, [(source, node, True) for node in nodes])
        calls = source.nodes_at(row.line, ast.Call, row.kind)
        self.found(row, calls)
        position = {"rel": 1, "abs": 2}.get(part.form) if row.kind == "approx" else None
        expressions = [keyword(call, part.form, position) for call in calls]
        return [(source, expression, False) for expression in expressions if expression is not None]

    def found(self, row: Row, nodes: list) -> list:
        """The nodes of a row, which must exist: a row with none was derived from another tree."""
        if not nodes:
            raise CodemodError(f"{row.file}:{row.line}: no {row.kind} node on this line; derive the table again")
        return nodes

    def helper_operands(self, source: Source, row: Row) -> list[tuple[Source, ast.AST, bool]]:
        """The expressions a helper call's setting names: a default, a keyword, a positional argument or a
        comparison in the helper's body."""
        match, home, function = self.helper(row)
        how = match["how"]
        if how == "default":
            return [(home, value, False) for name, value in defaults(function).items() if TOL_NAME.search(name)]
        if body := BODY.fullmatch(how):
            return [(home, node, True) for node in home.nodes_at(int(body["line"]), ast.Compare)]
        calls = self.found(row, source.nodes_at(row.line, ast.Call, match["helper"]))
        return [(source, value, False) for call in calls for value in self.call_arguments(call, how, row)]

    def helper(self, row: Row) -> tuple[re.Match, Source, ast.FunctionDef | ast.AsyncFunctionDef]:
        """A helper call's setting read, the file that defines the helper, and its definition."""
        match = HELPER.fullmatch(row.setting)
        if match is None:
            raise CodemodError(f"{row.file}:{row.line}: cannot read the helper setting {row.setting!r}")
        home = self.source(match["file"])
        function = home.function(int(match["line"]), match["helper"])
        if function is None:
            where = f"{match['file']}:{match['line']}"
            raise CodemodError(f"{row.file}:{row.line}: {match['helper']} is not defined at {where}")
        return match, home, function

    def call_arguments(self, call: ast.Call, how: str, row: Row) -> list[ast.expr]:
        """A call's argument that a helper setting names by keyword or by its text."""
        if named := KEYWORD.fullmatch(how):
            value = keyword(call, named["keyword"])
            return [] if value is None else [value]
        if given := POSITIONAL.fullmatch(how):
            return [arg for arg in call.args if ast.unparse(arg) == given["text"]]
        raise CodemodError(f"{row.file}:{row.line}: cannot read the helper setting {row.setting!r}")

    def terms(self, source: Source, compare: ast.Compare) -> Iterator[ast.AST]:
        """A comparison's tolerance terms: small floats, tolerance names and the names imported from tolerance.py,
        else, against ``abs(a - b)``, every other number outside the ``abs`` call."""
        operands = [compare.left, *compare.comparators]
        imported = imported_names(source.tree)
        found = [sub for sub in walked(operands) if self.is_term(sub, imported)]
        if found or not any(self.is_abs_difference(operand) for operand in operands):
            return iter(found)
        outside = [operand for operand in operands if call_name(operand) != "abs"]
        return (sub for sub in walked(outside) if is_numeric(sub))

    def is_term(self, node: ast.AST, imported: set[str]) -> bool:
        """A small float, a tolerance name or a name imported from tolerance.py."""
        return self.is_small_float(node) or self.is_tolerance_name(node) or getattr(node, "id", None) in imported

    @staticmethod
    def is_small_float(node: ast.AST) -> bool:
        """A number of magnitude at most 0.06, other than 0."""
        return is_numeric(node) and 0 < abs(node.value) <= SMALL

    @staticmethod
    def is_tolerance_name(node: ast.AST) -> bool:
        """A name that says tolerance."""
        return isinstance(node, ast.Name) and bool(TOL_NAME.search(node.id))

    @staticmethod
    def is_abs_difference(node: ast.AST) -> bool:
        """``abs(a - b)``."""
        return call_name(node) == "abs" and isinstance(node.args[0], ast.BinOp)

    @staticmethod
    def is_floor(source: Source, node: ast.AST) -> bool:
        """The ``1`` of ``max(1, ...)``: the floor of a scaled tolerance, not a tolerance."""
        parent = source.parent.get(node)
        return call_name(parent) == "max" and node.value == 1

    def literals(self, source: Source, node: ast.AST, seen: set) -> Iterator[tuple[Source, ast.AST]]:
        """The literals and the tolerance names a tolerance expression reaches."""
        if is_numeric(node) and not self.is_floor(source, node):
            yield source, node
        elif isinstance(node, ast.Name):
            yield from self.followed(source, node, seen)
        for child in tolerance_parts(node):
            yield from self.literals(source, child, seen)

    def followed(self, source: Source, name: ast.Name, seen: set) -> Iterator[tuple[Source, ast.AST]]:
        """What a name binds: a parameter's default, a function's assignments, else the module's, or, for a name
        imported from tolerance.py, the name itself."""
        if (source.file, name.id, name.lineno, name.col_offset) in seen:
            return
        seen.add((source.file, name.id, name.lineno, name.col_offset))
        if name.id in imported_names(source.tree):
            yield source, name
            return
        for value in bound_values(source, name):
            yield from self.literals(source, value, seen)

    def place(self, row: Row, part: Part, value: float) -> Placement:
        """Where the part's value is written: its literals, whether it is already named (a name it reaches is the
        part's own name, imported from tolerance.py), and whether the use states it at all."""
        reached: list[tuple[Source, ast.AST]] = []
        operands = self.operands(row, part)
        for source, operand, is_compare in operands:
            roots = self.terms(source, operand) if is_compare else iter([operand])
            for root in roots:
                reached.extend(self.literals(source, root, set()))
        literals = [(s, n) for s, n in reached if isinstance(n, ast.Constant) and float(n.value) == value]
        named = any(isinstance(n, ast.Name) and n.id == part.name for _, n in reached)
        return Placement(literals=literals, named=named, stated=bool(operands))


# ---------------------------------------------------------------------------------------------------------------
# The plan
# ---------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class Placement:
    """Where one part's value is written: its literals, each with its file; whether the part is already named;
    whether the use states a tolerance at all (one that does not takes its function's default)."""

    literals: list[tuple[Source, ast.AST]]
    named: bool
    stated: bool


@dataclass(slots=True)
class Plan:
    """Every literal's decisions; the parts already named; the parts that take a default; and the parts whose
    value is written as no literal (an expression), by row."""

    decisions: dict[Site, list[Decision]]
    named: int
    defaults: int
    unplaced: list[str]
    others: int = 0


def site_of(source: Source, node: ast.AST) -> Site:
    """The site of a literal node."""
    return Site(file=source.file, line=node.lineno, column=node.col_offset, end=node.end_col_offset)


def make_plan(root: Path, rows: list[Row], names: dict[str, float]) -> Plan:
    """Place every part of every row and collect the decisions by literal."""
    placer = Placer(root)
    plan = Plan(decisions=defaultdict(list), named=0, defaults=0, unplaced=[])
    for row in rows:
        for part in row.parts:
            placement = placer.place(row, part, names[part.name])
            for source, node in placement.literals:
                plan.decisions[site_of(source, node)].append(decide(row, part))
            if placement.literals:
                continue
            plan.named += placement.named
            plan.defaults += not placement.stated
            if placement.stated and not placement.named:
                plan.unplaced.append(f"{row.file}:{row.line} {part.form} {part.name} ({row.setting})")
    return plan


def resolved(site: Site, decisions: list[Decision]) -> Decision:
    """The one decision of a literal, or the disagreement that stops the run."""
    unique = set(decisions)
    names = {decision.name for decision in unique}
    fits = {decision.fits for decision in unique}
    if len(names) > 1 or len(fits) > 1:
        listed = ", ".join(sorted(f"{d.name} ({'fits' if d.fits else 'kept: ' + d.why})" for d in unique))
        raise CodemodError(f"{site.file}:{site.line}: the uses of one literal disagree: {listed}")
    why = "; ".join(sorted({decision.why for decision in unique if decision.why}))
    return Decision(name=names.pop(), fits=fits.pop(), why=why)


# ---------------------------------------------------------------------------------------------------------------
# Editing one file
# ---------------------------------------------------------------------------------------------------------------


def scope_tables(table: symtable.SymbolTable) -> Iterator[symtable.SymbolTable]:
    """Every table under ``table``, itself included."""
    yield table
    for child in table.get_children():
        yield from scope_tables(child)


def bound_names(source: Source, site: Site, name: str) -> bool:
    """Whether the module, or a function or class around the literal, already binds ``name`` (an import of it from
    tolerance.py aside)."""
    module = symtable.symtable(source.data.decode(), source.file, "exec")
    if name not in imported_names(source.tree) and binds(module, name):
        return True
    lines = enclosing_lines(source, site)
    around = [table for table in scope_tables(module) if table.get_type() != "module" and table.get_lineno() in lines]
    return any(binds(table, name) for table in around)


def binds(table: symtable.SymbolTable, name: str) -> bool:
    """Whether a scope binds ``name``: assigns, defines or imports it, or takes it as a parameter."""
    if name not in table.get_identifiers():
        return False
    symbol = table.lookup(name)
    return symbol.is_assigned() or symbol.is_imported() or symbol.is_parameter()


def enclosing_lines(source: Source, site: Site) -> set[int]:
    """The first lines of the functions, lambdas, classes and comprehensions around a literal, leaving out those
    whose header holds it: a default, a decorator or a base class is evaluated in the scope around the definition."""
    node = next(
        node
        for node in ast.walk(source.tree)
        if isinstance(node, ast.Constant) and (node.lineno, node.col_offset) == (site.line, site.column)
    )
    scopes = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef, ast.ListComp, ast.SetComp)
    scopes += (ast.DictComp, ast.GeneratorExp)
    around = [scope for scope in source.ancestors(node) if isinstance(scope, scopes)]
    return {scope.lineno for scope in around if node not in set(walked(header(scope)))}


def header(scope: ast.AST) -> list[ast.AST]:
    """The parts of a definition evaluated outside its scope: defaults, decorators and base classes."""
    args = getattr(scope, "args", None)
    found = [*getattr(scope, "decorator_list", []), *getattr(scope, "bases", []), *getattr(scope, "keywords", [])]
    if isinstance(args, ast.arguments):
        found += [*args.defaults, *(default for default in args.kw_defaults if default is not None)]
    return found


def line_starts(data: bytes) -> list[int]:
    """The byte offset of each line's start, 1-based through a leading 0."""
    starts = [0, 0]
    for index, byte in enumerate(data):
        if byte == 0x0A:
            starts.append(index + 1)
    return starts


def comment_lines(data: bytes) -> dict[int, bool]:
    """For each physical line: whether it ends in a comment or a backslash (no trailing comment can go there)."""
    blocked: dict[int, bool] = {}
    for token in tokenize.tokenize(io.BytesIO(data).readline):
        if token.type == tokenize.COMMENT:
            blocked[token.start[0]] = True
    for number_, line in enumerate(data.split(b"\n"), start=1):
        if line.rstrip().endswith(b"\\"):
            blocked[number_] = True
    return blocked


def comment_edit(data: bytes, starts: list[int], line: int, text: str, blocked: bool) -> tuple[int, int, bytes]:
    """The edit that adds ``# text`` for the literal on ``line``: at the end of the line, or on its own line above
    it when the end of the line is taken or the line would pass 120 columns."""
    end = data.find(b"\n", starts[line])
    end = len(data) if end < 0 else end
    physical = data[starts[line] : end]
    comment = f"  # {text}".encode()
    if not blocked and len(physical.decode()) + len(comment.decode()) <= MAX_COLUMNS:
        return end, end, comment
    indent = physical[: len(physical) - len(physical.lstrip())]
    return starts[line], starts[line], indent + comment.lstrip() + b"\n"


def keep_comment(decision: Decision) -> str:
    """Why a kept literal takes no name: its use has no oracle side, which its only equal name's reason needs."""
    return f"{decision.why}: no oracle side, so not {decision.name}"


def import_edit(source: Source, names: set[str], starts: list[int]) -> tuple[tuple[int, int, bytes], ast.Module]:
    """The edit that imports ``names`` from tolerance.py, and the old tree with that import made."""
    expected = ast.parse(source.data)
    existing = [
        node
        for node in expected.body
        if isinstance(node, ast.ImportFrom) and node.module == IMPORT_FROM and node.level == 0
    ]
    if existing:
        return extended_import(existing[0], names, starts), expected
    index = import_index(expected)
    every = sorted(names, key=import_order)
    statement = ast.ImportFrom(module=IMPORT_FROM, names=[ast.alias(name=name) for name in every], level=0)
    expected.body.insert(index, statement)
    text = f"from {IMPORT_FROM} import {', '.join(every)}\n".encode()
    if index == 0:
        return (0, 0, text), expected
    offset = starts[expected.body[index - 1].end_lineno + 1]
    return (offset, offset, text), expected


def extended_import(node: ast.ImportFrom, names: set[str], starts: list[int]) -> tuple[int, int, bytes]:
    """The edit that adds ``names`` to an existing import of tolerance.py; ``node`` is changed to match."""
    aliases = [(alias.name, alias.asname) for alias in node.names] + [(name, None) for name in names]
    every = sorted(aliases, key=lambda alias: (import_order(alias[0]), alias[1] or ""))
    node.names = [ast.alias(name=name, asname=asname) for name, asname in every]
    text = f"from {IMPORT_FROM} import {', '.join(ast.unparse(alias) for alias in node.names)}".encode()
    return starts[node.lineno] + node.col_offset, starts[node.end_lineno] + node.end_col_offset, text


def import_order(name: str) -> tuple[int, str]:
    """isort's order of imported names: constants, then classes, then the rest, each sorted."""
    return (0 if name.isupper() else 1 if name[:1].isupper() else 2, name)


def import_index(tree: ast.Module) -> int:
    """Where a new import goes: after the module's last top-level import before its first definition, else after
    its docstring."""
    index = 0
    for position, node in enumerate(tree.body):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            break
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            index = position + 1
    if index == 0 and tree.body and isinstance(tree.body[0], ast.Expr) and isinstance(tree.body[0].value, ast.Constant):
        index = 1
    return index


class Renamed(ast.NodeTransformer):
    """The old tree with each placed literal turned into its name."""

    def __init__(self, renames: dict[tuple[int, int], str]) -> None:
        self.renames = renames

    def visit_Constant(self, node: ast.Constant) -> ast.AST:
        name = self.renames.get((node.lineno, node.col_offset))
        return node if name is None else ast.Name(id=name, ctx=ast.Load())


def applied(data: bytes, edits: list[tuple[int, int, bytes]]) -> bytes:
    """``data`` with each edit made, the last first."""
    for start, end, text in sorted(edits, key=lambda edit: (edit[0], edit[1]), reverse=True):
        data = data[:start] + text + data[end:]
    return data


def is_black_clean(text: str) -> bool:
    """Whether Black, with the repository's options, leaves the text as it is."""
    try:
        return black.format_str(text, mode=BLACK_MODE) == text
    except black.InvalidInput:
        return False


def edit_file(source: Source, decisions: dict[Site, Decision]) -> Change:
    """Rename and comment one file's literals, add its import, and check the result."""
    starts = line_starts(source.data)
    edits, renames, comments = [], {}, defaultdict(list)
    for site, decision in sorted(decisions.items(), key=lambda item: (item[0].line, item[0].column)):
        if not decision.fits:
            comments[site.line].append(keep_comment(decision))
            continue
        if bound_names(source, site, decision.name):
            raise CodemodError(f"{source.file}:{site.line}: {decision.name} is already bound in its scope")
        edits.append((starts[site.line] + site.column, starts[site.line] + site.end, decision.name.encode()))
        renames[(site.line, site.column)] = decision.name
    added = comment_edits(source.data, starts, comments)
    expected = ast.parse(source.data)
    missing = set(renames.values()) - imported_names(source.tree)
    if missing:
        edit, expected = import_edit(source, missing, starts)
        edits.append(edit)
    expected = Renamed(renames).visit(expected)
    new = applied(source.data, edits + added)
    return finished(source, new, expected, renamed=len(renames), kept=sum(map(len, comments.values())))


def comment_edits(data: bytes, starts: list[int], comments: dict[int, list[str]]) -> list[tuple[int, int, bytes]]:
    """One comment per line that holds kept literals, its reasons joined, unless the line already says it."""
    blocked = comment_lines(data)
    lines = data.split(b"\n")
    edits = []
    for line, texts in sorted(comments.items()):
        text = "; ".join(dict.fromkeys(texts))
        if text.encode() not in lines[line - 1] and (line < 2 or text.encode() not in lines[line - 2]):
            edits.append(comment_edit(data, starts, line, text, blocked.get(line, False)))
    return edits


def finished(source: Source, new: bytes, expected: ast.Module, *, renamed: int, kept: int) -> Change:
    """Format the edited file when it was Black-clean, and check its tree against the planned one."""
    formatted = is_black_clean(source.data.decode())
    if formatted:
        new = black.format_str(new.decode(), mode=BLACK_MODE).encode()
    if ast.dump(ast.parse(new)) != ast.dump(expected):
        raise CodemodError(f"{source.file}: self-check: the edited tree is not the planned one")
    return Change(file=source.file, old=source.data, new=new, formatted=formatted, renamed=renamed, kept=kept)


# ---------------------------------------------------------------------------------------------------------------
# A run over ROOT
# ---------------------------------------------------------------------------------------------------------------


def split_lines(text: str) -> list[str]:
    """Lines with their endings; a missing final newline is added for the diff."""
    lines = text.splitlines(keepends=True)
    return [line if line.endswith("\n") else line + "\n" for line in lines]


def diff(change: Change) -> Iterator[str]:
    """The unified diff of a change, with three lines of context."""
    old, new = split_lines(change.old.decode()), split_lines(change.new.decode())
    yield from difflib.unified_diff(old, new, f"a/{change.file}", f"b/{change.file}", n=3)


def plan_changes(root: Path, uses: Path) -> tuple[list[Change], Plan]:
    """Plan every row and edit every file the plan touches."""
    names = load_names(root / NAMES_MODULE)
    rows, others = load_rows(uses, names)
    plan = make_plan(root, rows, names)
    plan.others = others
    by_file: dict[str, dict[Site, Decision]] = defaultdict(dict)
    for site, decisions in plan.decisions.items():
        by_file[site.file][site] = resolved(site, decisions)
    placer_sources = {file: Source(file, (root / file).read_bytes()) for file in by_file}
    changes = [edit_file(placer_sources[file], by_file[file]) for file in sorted(by_file)]
    return [change for change in changes if change.new != change.old], plan


def report(changes: list[Change], plan: Plan) -> list[str]:
    """The summary: each file's renamed and kept literals, and the parts that placed no literal."""
    lines = [f"{change.file}: renamed {change.renamed}, kept with a comment {change.kept}" for change in changes]
    renamed = Counter(d.name for ds in plan.decisions.values() for d in set(ds) if d.fits)
    lines.append(f"Literals: {len(plan.decisions)}; renamed by name: {dict(sorted(renamed.items()))}")
    lines.append(f"Rows that name no constant of tolerance.py or change no value: {plan.others}")
    lines.append(f"Parts already named: {plan.named}")
    lines.append(f"Parts that take their function's default: {plan.defaults}")
    lines.append(f"Parts whose value is no literal (an expression): {len(plan.unplaced)}")
    lines += [f"  {entry}" for entry in plan.unplaced]
    unformatted = [change.file for change in changes if not change.formatted]
    lines.append(f"Changed files left as edited (not Black-clean before): {len(unformatted)}")
    return lines + [f"  {file}" for file in unformatted]


def run(root: Path, uses: Path, write: bool) -> int:
    """Plan, check, print the diffs (dry run) and the summary, and write when asked and when nothing failed."""
    try:
        changes, plan = plan_changes(root, uses)
    except (CodemodError, SyntaxError, UnicodeDecodeError, OSError, KeyError) as error:
        print(f"p4_tolerances: FAILED, nothing written:\n{error}", file=sys.stderr)
        return 2
    if not write:
        for change in changes:
            sys.stdout.writelines(diff(change))
    print("\n".join(report(changes, plan)))
    if not changes:
        print("Nothing to rename.")
        return 0
    if not write:
        print(f"Dry run: {len(changes)} files would change. Run again with --write to apply.")
        return 1
    for change in changes:
        (root / change.file).write_bytes(change.new)
    print(f"Wrote {len(changes)} files.")
    return 0


def own_folder_under(root: Path) -> Path | None:
    """This script's folder, when it lies under ``root``."""
    return OWN_FOLDER if OWN_FOLDER.is_relative_to(root) else None


def dirty_tree(root: Path) -> str | None:
    """Why ``--write`` must not run on ``root``, or None: git must report no unstaged change and no untracked file
    under ``root`` outside this script's folder; staged changes are fine."""
    pathspec = ["."]
    own = own_folder_under(root)
    if own is not None:
        pathspec.append(f":(exclude){own.relative_to(root).as_posix()}")
    status = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=all", "--", *pathspec],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
    )
    if status.returncode != 0:
        return f"--write needs ROOT inside a git work tree: {status.stderr.strip()}"
    unstaged = [line for line in status.stdout.splitlines() if line[1] != " "]
    if unstaged:
        return "--write needs every change under ROOT staged or committed; git status shows:\n" + "\n".join(unstaged)
    return None


# ---------------------------------------------------------------------------------------------------------------
# Self-test
# ---------------------------------------------------------------------------------------------------------------

GIT_PROBE = "import pytest\n\n\ndef test_g(x):\n    assert x == pytest.approx(1.0, abs=1e-6)\n"
GIT_PROBE_AFTER = (
    "import pytest\nfrom testkit.oracle.tolerance import SOLVER\n\n\n"
    "def test_g(x):\n    assert x == pytest.approx(1.0, abs=SOLVER)\n"
)
GIT_USES = "file\tline\tkind\trole\tsetting\tsrc\tnames\teffect\ntest_g.py\t5\tapprox\tequal\tapprox(abs=1e-6)\tD~L\tabs SOLVER\tsame\n"


def captured(function: Callable[..., int], *arguments: object) -> tuple[int, str, str]:
    """Call ``function`` with its output captured; return its exit status, stdout and stderr."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        status = function(*arguments)
    return status, out.getvalue(), err.getvalue()


def names_module() -> Path:
    """The suite's tolerance.py, which every probe reads its names from."""
    return OWN_FOLDER.parent.parent / NAMES_MODULE


def materialize(case: Path, root: Path) -> dict[str, bytes]:
    """Copy a probe's inputs into ``root`` (``X.before`` as ``X``, ``uses.tsv`` as it is) beside tolerance.py, the
    suite's own unless the probe brings one (``tolerance.py.module``); return each Python file's bytes by name."""
    (root / NAMES_MODULE).parent.mkdir(parents=True)
    own = case / "tolerance.py.module"
    shutil.copyfile(own if own.exists() else names_module(), root / NAMES_MODULE)
    files = {}
    for path in sorted(case.iterdir()):
        if path.suffix == ".before":
            name = path.name.removesuffix(".before")
            files[name] = path.read_bytes()
            (root / name).write_bytes(files[name])
    shutil.copyfile(case / "uses.tsv", root / "uses.tsv")
    return files


def missing_text(output: str, expected: Sequence[str], stream: str) -> str | None:
    """The first expected text that ``output`` lacks, as a problem, or None."""
    absent = next((text for text in expected if text not in output), None)
    return None if absent is None else f"{stream} lacks {absent!r}; it was:\n{output}"


def probe_problem(case: Path) -> str | None:
    """Run one probe folder and compare with its expectation; return what went wrong, or None."""
    expect = json.loads((case / "expect.json").read_text())
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary).resolve()
        files = materialize(case, root)
        problem = dry_run_problem(root, expect)
        if problem is None and expect["exit"] == 1:
            problem = written_problem(case, root, files)
        unchanged = {name for name in files if not (case / f"{name}.after").exists()}
        changed = sorted(name for name in unchanged if (root / name).read_bytes() != files[name])
        return problem or (f"files changed that should not: {', '.join(changed)}" if changed else None)


def dry_run_problem(root: Path, expect: dict) -> str | None:
    """A dry run must exit as expected and print the expected texts."""
    status, out, err = captured(run, root, root / "uses.tsv", False)
    if status != expect["exit"]:
        return f"dry run exited {status}, expected {expect['exit']}:\n{err or out}"
    return missing_text(out, expect.get("stdout", []), "stdout") or missing_text(
        err, expect.get("stderr", []), "stderr"
    )


def written_problem(case: Path, root: Path, files: dict[str, bytes]) -> str | None:
    """After a dry run with changes, --write must give every ``X.after``."""
    status, out, err = captured(run, root, root / "uses.tsv", True)
    if status != 0:
        return f"--write exited {status}:\n{err or out}"
    for name in files:
        after = case / f"{name}.after"
        if after.exists() and (root / name).read_bytes() != after.read_bytes():
            return f"{name} differs from {after.name}:\n{(root / name).read_text()}"
    return None


def git_env() -> dict[str, str]:
    """The environment of the self-test's git commands: no user or system configuration."""
    return {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def git(root: Path, *arguments: str) -> None:
    """Run git in ``root`` with no user or system configuration, failing loudly."""
    configuration = ["-c", "user.name=probe", "-c", "user.email=probe@example.invalid", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", *configuration, *arguments], cwd=root, check=True, capture_output=True, env=git_env())


def committed_repository(root: Path) -> Path:
    """Make ``root`` a git repository whose one commit holds ``GIT_PROBE`` and tolerance.py; return the table's
    path, outside the repository."""
    (root / NAMES_MODULE).parent.mkdir(parents=True)
    shutil.copyfile(names_module(), root / NAMES_MODULE)
    (root / "test_g.py").write_text(GIT_PROBE)
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "probe")
    uses = root.parent / "uses.tsv"
    uses.write_text(GIT_USES)
    return uses


def dirty_tree_problem() -> str | None:
    """--write must refuse a tree with an untracked file and write nothing."""
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary).resolve() / "repository"
        root.mkdir()
        uses = committed_repository(root)
        (root / "notes.txt").write_text("untracked\n")
        status, out, err = captured(main, [str(root), "--uses", str(uses), "--write"])
        if status != 2 or "staged or committed" not in err:
            return f"expected exit 2 for an untracked file, got {status}:\n{err or out}"
        return None if (root / "test_g.py").read_text() == GIT_PROBE else "a dirty tree was written"


def clean_tree_problem() -> str | None:
    """--write must rewrite a clean tree."""
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary).resolve() / "repository"
        root.mkdir()
        uses = committed_repository(root)
        status, out, err = captured(main, [str(root), "--uses", str(uses), "--write"])
        if status != 0:
            return f"expected exit 0 on a clean tree, got {status}:\n{err or out}"
        return None if (root / "test_g.py").read_text() == GIT_PROBE_AFTER else "test_g.py was not rewritten"


def outside_git_problem() -> str | None:
    """--write must refuse a ROOT outside a git work tree."""
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary).resolve()
        status, out, err = captured(main, [str(root), "--uses", str(root / "uses.tsv"), "--write"])
        return None if status == 2 and "inside a git work tree" in err else f"expected exit 2, got {status}:\n{err}"


def installed_problem() -> str | None:
    """Run from ROOT/tools/migrate as an untracked file, the script must leave its own folder out of the
    clean-tree check and rewrite the rest."""
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary).resolve() / "repository"
        root.mkdir()
        uses = committed_repository(root)
        installed = root / "tools" / "migrate" / Path(__file__).name
        installed.parent.mkdir(parents=True)
        shutil.copyfile(__file__, installed)
        command = [sys.executable, "-B", str(installed), str(root), "--uses", str(uses), "--write"]
        completed = subprocess.run(command, capture_output=True, text=True, check=False, env=git_env())
        if completed.returncode != 0:
            return f"the installed copy exited {completed.returncode}:\n{completed.stderr or completed.stdout}"
        return None if (root / "test_g.py").read_text() == GIT_PROBE_AFTER else "test_g.py was not rewritten"


def arguments_problem() -> str | None:
    """ROOT needs --uses, and --self-test takes neither."""
    for argv in (["root"], ["--self-test", "probes", "root"]):
        with contextlib.redirect_stderr(io.StringIO()):
            try:
                parse_args(argv)
            except SystemExit as stop:
                if stop.code == 2:
                    continue
        return f"{argv} was accepted"
    return None


def self_test(folder: Path) -> int:
    """Run every probe in ``folder``, the git checks and the argument check; print one line each; return 0 when
    all pass."""
    if not folder.is_dir():
        print(f"p4_tolerances: the probe folder {folder} does not exist", file=sys.stderr)
        return 1
    checks: list[tuple[str, Callable[[], str | None]]] = [
        (case.name, functools.partial(probe_problem, case)) for case in sorted(folder.iterdir()) if case.is_dir()
    ]
    checks += [("git: --write refuses an untracked file", dirty_tree_problem)]
    checks += [("git: --write rewrites a clean tree", clean_tree_problem)]
    checks += [("git: --write refuses a ROOT outside git", outside_git_problem)]
    checks += [("git: run from ROOT/tools/migrate", installed_problem)]
    checks += [("arguments: ROOT needs --uses; --self-test takes no ROOT", arguments_problem)]
    failed = 0
    for name, check in checks:
        problem = check()
        failed += problem is not None
        print(f"ok    {name}" if problem is None else f"FAIL  {name}: {problem}")
    print(f"p4_tolerances self-test: {len(checks) - failed} of {len(checks)} passed")
    return 1 if failed else 0


# ---------------------------------------------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------------------------------------------


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    """The command line: ROOT, --uses and --write, or --self-test."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("root", metavar="ROOT", type=Path, nargs="?", help="test/decide")
    parser.add_argument("--uses", type=Path, help="the uses table derived from ROOT")
    parser.add_argument("--write", action="store_true", help="edit the files (default: print the diffs and the plan)")
    parser.add_argument(
        "--self-test",
        type=Path,
        nargs="?",
        const=OWN_FOLDER / "probes" / "p4_tolerances",
        metavar="DIR",
        help="run the probes in DIR (default: probes/p4_tolerances beside this file)",
    )
    args = parser.parse_args(argv)
    if args.self_test is not None and (args.root is not None or args.write or args.uses is not None):
        parser.error("--self-test takes no ROOT, --uses or --write")
    if args.self_test is None and (args.root is None or args.uses is None):
        parser.error("ROOT and --uses are required")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    """Run the script or its self-test; return the exit status."""
    args = parse_args(argv)
    if args.self_test is not None:
        return self_test(args.self_test.resolve())
    root = args.root.resolve()
    problem = dirty_tree(root) if args.write else None
    if problem is not None:
        print(f"p4_tolerances: {problem}\np4_tolerances: nothing was written", file=sys.stderr)
        return 2
    return run(root, args.uses.resolve(), args.write)


if __name__ == "__main__":
    sys.exit(main())
