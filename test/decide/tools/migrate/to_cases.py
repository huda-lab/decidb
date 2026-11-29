"""Add a case table beside the hand-built oracle tests of the engine's shape (Phase 6).

For each test file FILE (a path under ROOT/suites), each module-level test of the engine's shape
(``testkit/cases/engine.py``) is restated as a ``RawCase`` row, and one block is appended to the file: the module
constants the rows name, a ``_model_<name>`` function per row (and its ``_coeff_<name>`` or ``_total_<name>``), the
``CASES`` table, and ``test_case``, parametrized over ``CASES`` with each row's id, the old test's name. The imports of
``RawCase``, ``run`` and, where the file lacks it, ``pytest`` are inserted after the file's last leading import. No line
already in the file changes: the old tests stay beside their rows. A test of another shape stays a function and is
listed as kept, with the reason.

The engine's shape, read from the syntax tree:

1. The parameters are ``decidb_cli, duckdb_conn, oracle_solver``. A decorator is a mark, ``pytest.mark.<name>`` or a
   call of one, which the row carries as ``pytest.param(case, marks=[...])``; ``parametrize``, ``usefixtures`` and
   ``large_scale`` (whose case would gain a twin) keep the test a function. The body starts with an optional docstring
   and string assignments, ``NAME = <a string, or an f-string over earlier ones>``.
2. Then either the steps, in order: ``R, C = decidb_cli.execute(<a string name>)``;
   ``D = duckdb_conn.execute(<a string, an f-string or a string name>).fetchall()``; statements that do not name
   ``oracle_solver``; ``oracle_solver.create_model(<a string>)``; the model's statements;
   ``RES = oracle_solver.solve()``; index lines; and last ``compare_solutions(R, C, RES, D, [<strings>],
   coeff_fn=<a lambda>)``.
3. Or nested functions and one call ``H(decidb_cli, duckdb_conn, oracle_solver, <keywords>)`` of a module function
   ``H`` whose body is those steps over its parameters: ``R, C = cli.execute(P)``, ``D = conn.execute(P).fetchall()``,
   ``solver.create_model(P)``, ``P(solver, D, ...)``, ``RES = solver.solve()`` and ``compare_solutions(R, C, RES, D,
   [<strings>], decidb_objective_fn=P)``, after an optional docstring. The call passes every keyword parameter: the
   queries as string names, the label as a string, the model and the objective as nested functions.

``compare_solutions`` is ``testkit.judge.answer``'s, imported at module level under that name.

A row holds the source text of the old values: ``sql``, ``data_sql`` and ``label``; a string name an f-string reads
becomes the module constant ``_<NAME>_<LOCAL>`` (``NAME`` the test's name without ``test_``, ``LOCAL`` the local without
``_sql``: ``data_sql`` gives ``_<NAME>_DATA``), which the f-string names. The model is ``_model_<name>(oracle_solver,
D)``, the lines between the fetch and ``solve()`` less ``create_model``'s (through a helper: the nested model function's
body, with its first two parameters, which the engine passes). The restatement is ``coeff=lambda C: <the lambda>``
(``coeff``), or ``_coeff_<name>(C)``, the index lines and then ``return <the lambda>`` (``coeff_lines``), or
``_total_<name>``, the nested objective function (``total``). ``decisions`` is written when it is not ``("x",)``. Source
text is copied by line ranges, so comments travel with it; the docstring (a ``#`` line per line), the comments that do
not travel and the module's comments just above the test become ``#`` lines above its row.

A moved body, index line or lambda may read its parameters, the names it binds, builtins and module globals. One that
reads another local of the test, rebinds a name the later steps read, or returns, yields or declares a name global or
nonlocal keeps the test a function, as does a string assignment neither query reads.

Before anything is written, each row is checked: every moved body, value and lambda parses to the old one's tree (the
f-string renames applied); the new module is the old one's nodes, in order, with the imports and the block added; its
table names each converted test when the file is planned again; and a Black-clean file stays so. The block is
formatted with Black, which sets the indentation of the moved lines.

The twin module ``test_<name>_strict.py`` beside a file: each entry of ``DEFECTS`` or ``UNJUDGED`` that names a
converted test, by its name or its twin's node id, gains a copy under the case twin's node id,
``<twin>::test_case[<name>]``, with the entry's own source text, so the case twin keeps its test's twin's outcome and a
test with no twin gets a case twin that runs as it is. A table that is not a dict literal and names a converted test
stops the run.

``--map MAP.json`` writes the map and ``MAP.md`` beside it (with ``--marks``, the collected marks of the START tests,
as ``{"tests": {node id: {"marks": [...]}}}``, and ``--start``, START's commit): each row's old id and twin id, case id
and twin id, label, decisions, restatement and marks, and the kept tests.

Usage, from the repository root, with the test environment's Python (it provides Black)::

    test/decide/.venv/bin/python3 -B test/decide/tools/migrate/to_cases.py ROOT FILE...            # dry run
    test/decide/.venv/bin/python3 -B test/decide/tools/migrate/to_cases.py ROOT FILE... --write
    test/decide/.venv/bin/python3 -B test/decide/tools/migrate/to_cases.py --self-test             # the probes

A file that already holds a ``CASES`` table with a row for each of its convertible tests has nothing to add, so a second
run finds nothing to change. Exit status: 0 nothing to change, or the changes written; 1 a dry run with changes; 2 a
file the script cannot edit safely (it does not parse, its block fails a check, a name the block adds is bound, a
``CASES`` table lacks a convertible test, a twin table cannot take its entries, a mark is missing from ``--marks``), or
``--write`` on a tree with an unstaged change or an untracked file; nothing is written then. ``--self-test`` runs the
script on its probes and exits 0 when every probe gives its expected result.
"""

from __future__ import annotations

import argparse
import ast
import copy
import io
import json
import sys
import tempfile
import tokenize
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from unittest import mock

import black

import codemod_kit as kit

FIXTURES = ("decidb_cli", "duckdb_conn", "oracle_solver")
CHECK_MODULE = "testkit.judge.answer"
REFUSED_MARKS = frozenset({"parametrize", "usefixtures", "large_scale"})
TABLES = ("DEFECTS", "UNJUDGED")
#: The imports the block needs: each line and the name it binds.
IMPORTS = (
    ("import pytest", "pytest"),
    ("from testkit.cases.case import RawCase", "RawCase"),
    ("from testkit.cases.engine import run", "run"),
)
TEST_CASE = '''\
@pytest.mark.parametrize("case", CASES, ids=lambda case: case.id)
def test_case(case, decidb_cli, duckdb_conn, oracle_solver):
    run(case, decidb_cli, duckdb_conn, oracle_solver)
'''
_SUCCESSOR = "test_case"


class Kept(Exception):
    """A test that stays a function, and why."""


class Refusal(Exception):
    """A file the script cannot edit safely, and why: the run stops and writes nothing."""


def dump(node: ast.AST) -> str:
    return ast.dump(node, include_attributes=False)


# --------------------------------------------------------------------------- names


def names_of(node: ast.Import | ast.ImportFrom) -> set[tuple[str, str | None]]:
    return {(alias.name, alias.asname) for alias in node.names}


def _bound_by(child: ast.AST) -> set[str]:
    """The names one node binds by itself: a stored or deleted name, an import, a class's name, a function's name and
    its named parameters (a ``*`` or ``**`` one left out, which can only keep a test a function)."""
    if isinstance(child, ast.Name):
        return set() if isinstance(child.ctx, ast.Load) else {child.id}
    if isinstance(child, (ast.Import, ast.ImportFrom)):
        return {(asname or name).split(".")[0] for name, asname in names_of(child)}
    if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        arguments = child.args
        named = {a.arg for a in arguments.posonlyargs + arguments.args + arguments.kwonlyargs}
        return named | ({child.name} if not isinstance(child, ast.Lambda) else set())
    return {child.name} if isinstance(child, ast.ClassDef) else set()


def stores(nodes: Iterable[ast.AST]) -> set[str]:
    """Every name the nodes, or a node inside them, bind."""
    return {name for node in nodes for child in ast.walk(node) for name in _bound_by(child)}


def loads(nodes: Iterable[ast.AST]) -> set[str]:
    """Every name the nodes use; a caller takes away the names they bind (``stores``)."""
    return {n.id for node in nodes for n in ast.walk(node) if isinstance(n, ast.Name)}


_ESCAPES = (ast.Return, ast.Yield, ast.YieldFrom, ast.Await, ast.Global, ast.Nonlocal)
_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)


def escapes(nodes: Iterable[ast.AST]) -> bool:
    """Whether a statement returns, yields, awaits or declares a name global or nonlocal outside a nested scope."""
    todo = list(nodes)
    while todo:
        node = todo.pop()
        if isinstance(node, _ESCAPES):
            return True
        todo += [] if isinstance(node, _SCOPES) else list(ast.iter_child_nodes(node))
    return False


def read_locals(nodes: list[ast.AST], taken: set[str], test_locals: set[str]) -> list[str]:
    """The locals of the test that ``nodes`` read and neither take nor bind."""
    return sorted((loads(nodes) - taken - stores(nodes)) & test_locals)


# --------------------------------------------------------------------------- the file


@dataclass
class File:
    """One test file: its name under ROOT, text, tree, bytes and comment tokens."""

    name: str
    text: str
    tree: ast.Module
    source: kit.Source
    comments: list[tuple[int, int, str]]

    @classmethod
    def read(cls, name: str, text: str) -> File:
        try:
            tree = ast.parse(text)
        except SyntaxError as error:
            raise Refusal(f"{name}:{error.lineno}: does not parse") from None
        tokens = tokenize.generate_tokens(io.StringIO(text).readline)
        comments = [(t.start[0], t.start[1], t.string) for t in tokens if t.type == tokenize.COMMENT]
        return cls(name, text, tree, kit.Source(text.encode()), comments)

    @property
    def lines(self) -> list[str]:
        return kit.split_lines(self.text)

    def segment(self, node: ast.AST, renames: dict[str, str] | None = None) -> str:
        """The node's source text, each name of ``renames`` in it replaced."""
        start, end = self.source.start(node), self.source.end(node)
        renames = renames or {}
        edits = [
            (self.source.start(n) - start, self.source.end(n) - start, renames[n.id].encode())
            for n in ast.walk(node)
            if isinstance(n, ast.Name) and n.id in renames
        ]
        return kit.applied(self.source.data[start:end], edits).decode()

    def globals(self) -> set[str]:
        return stores([n for n in self.tree.body if not isinstance(n, _SCOPES)]) | {
            n.name for n in self.tree.body if isinstance(n, _SCOPES)
        }

    def imports(self, module: str | None, name: str) -> bool:
        """Whether a module-level ``from module import name`` (``import name`` for no module) binds ``name``."""
        kind = ast.Import if module is None else ast.ImportFrom
        return any(
            isinstance(n, kind) and getattr(n, "module", None) == module and (name, None) in names_of(n)
            for n in self.tree.body
        )

    def comments_in(self, lines: Iterable[int]) -> set[int]:
        wanted = set(lines)
        return {i for i, (line, _, _) in enumerate(self.comments) if line in wanted}

    def comments_within(self, node: ast.AST) -> set[int]:
        start, end = (node.lineno, node.col_offset), (node.end_lineno, node.end_col_offset)
        return {i for i, (line, col, _) in enumerate(self.comments) if start <= (line, col) < end}


# --------------------------------------------------------------------------- the steps


def docstring_end(body: list[ast.stmt]) -> int:
    match body:
        case [ast.Expr(value=ast.Constant(value=str())), *_]:
            return 1
    return 0


def leading_strings(body: list[ast.stmt]) -> tuple[dict[str, ast.expr], int]:
    """The string assignments after the docstring, each name with its value, and the index after them."""
    index, found = docstring_end(body), {}
    while index < len(body):
        match body[index]:
            case ast.Assign(targets=[ast.Name(id=name)], value=value) if is_string(value, set(found)):
                found[name] = value
                index += 1
            case _:
                break
    return found, index


def _field(part: ast.expr, known: set[str]) -> bool:
    match part:
        case ast.Constant():
            return True
        case ast.FormattedValue(value=ast.Name(id=name), conversion=-1, format_spec=None):
            return name in known
    return False


def is_string(node: ast.expr, known: set[str]) -> bool:
    """A string, or an f-string whose fields are names of ``known`` with no conversion or format."""
    match node:
        case ast.Constant(value=str()):
            return True
        case ast.JoinedStr(values=parts):
            return all(_field(part, known) for part in parts)
    return False


def execute_of(stmt: ast.stmt, cli: str) -> tuple[str, str, ast.expr]:
    match stmt:
        case ast.Assign(
            targets=[ast.Tuple(elts=[ast.Name(id=rows), ast.Name(id=cols)])],
            value=ast.Call(func=ast.Attribute(value=ast.Name(id=owner), attr="execute"), args=[arg], keywords=[]),
        ) if owner == cli:
            return rows, cols, arg
    raise Kept(f"line {stmt.lineno}: not `R, C = {cli}.execute(<query>)`")


def fetch_of(stmt: ast.stmt, conn: str) -> tuple[str, ast.expr]:
    match stmt:
        case ast.Assign(
            targets=[ast.Name(id=data)],
            value=ast.Call(
                func=ast.Attribute(
                    value=ast.Call(
                        func=ast.Attribute(value=ast.Name(id=owner), attr="execute"), args=[arg], keywords=[]
                    ),
                    attr="fetchall",
                ),
                args=[],
                keywords=[],
            ),
        ) if owner == conn:
            return data, arg
    raise Kept(f"line {stmt.lineno}: not `D = {conn}.execute(<query>).fetchall()`")


def create_of(stmt: ast.stmt, solver: str) -> ast.expr | None:
    """The argument of ``solver.create_model(<one argument>)`` as a statement, else None."""
    match stmt:
        case ast.Expr(
            value=ast.Call(func=ast.Attribute(value=ast.Name(id=owner), attr="create_model"), args=[arg], keywords=[])
        ) if owner == solver:
            return arg
    return None


def solve_of(stmt: ast.stmt, solver: str) -> str | None:
    """The name ``RES = solver.solve()`` assigns, else None."""
    match stmt:
        case ast.Assign(
            targets=[ast.Name(id=result)],
            value=ast.Call(func=ast.Attribute(value=ast.Name(id=owner), attr="solve"), args=[], keywords=[]),
        ) if owner == solver:
            return result
    return None


def check_of(stmt: ast.stmt, names: list[str], keyword: str) -> tuple[ast.expr, list[str]]:
    """``compare_solutions(*names, [<strings>], keyword=...)``: the keyword's value and the decisions."""
    match stmt:
        case ast.Expr(
            value=ast.Call(
                func=ast.Name(id="compare_solutions"),
                args=[ast.Name(id=a), ast.Name(id=b), ast.Name(id=c), ast.Name(id=d), ast.List(elts=elts)],
                keywords=[ast.keyword(arg=arg, value=value)],
            )
        ) if [a, b, c, d] == names and arg == keyword and all(map(is_constant_string, elts)):
            return value, [e.value for e in elts]
    raise Kept(
        f"line {stmt.lineno}: the last statement is not compare_solutions({', '.join(names)}, [...], {keyword}=)"
    )


def is_constant_string(node: ast.expr) -> bool:
    match node:
        case ast.Constant(value=str()):
            return True
    return False


def index_of(stmts: list[ast.stmt], found, after: int, what: str) -> int:
    """The index of the first statement from ``after`` on for which ``found`` is not None."""
    for index in range(after, len(stmts)):
        if found(stmts[index]) is not None:
            return index
    raise Kept(f"no {what} in its place")


@dataclass
class Steps:
    """A test's steps: the names it binds, its queries, label, statements and restatement."""

    rows: str
    cols: str
    data: str
    result: str
    sql: ast.expr
    data_sql: ast.expr
    label: ast.expr
    decisions: list[str]
    restatement: ast.expr
    fetch: ast.stmt | None = None
    create: ast.stmt | None = None
    solve: ast.stmt | None = None
    check: ast.stmt | None = None
    model: list[ast.stmt] = field(default_factory=list)  # between the fetch and solve(), less create_model
    index: list[ast.stmt] = field(default_factory=list)


def plain_steps(body: list[ast.stmt], start: int) -> Steps:
    """The steps of a test from ``body[start]`` on, the fixtures named as the engine names them."""
    cli, conn, solver = FIXTURES
    rows, cols, sql = execute_of(body[start], cli)
    data, data_sql = fetch_of(body[start + 1], conn)
    create = index_of(body, lambda s: create_of(s, solver), start + 2, f"{solver}.create_model(<label>)")
    solve = index_of(body, lambda s: solve_of(s, solver), create + 1, f"RES = {solver}.solve()")
    result = solve_of(body[solve], solver)
    restatement, decisions = check_of(body[-1], [rows, cols, result, data], "coeff_fn")
    if loads(body[start + 2 : create]) & {solver}:
        raise Kept("a statement before create_model names oracle_solver")
    steps = Steps(rows, cols, data, result, sql, data_sql, create_of(body[create], solver), decisions, restatement)
    steps.fetch, steps.create, steps.solve, steps.check = body[start + 1], body[create], body[solve], body[-1]
    steps.model = body[start + 2 : create] + body[create + 1 : solve]
    steps.index = body[solve + 1 : -1]
    return steps


@dataclass
class Helper:
    """A module function whose body is the engine's steps: the keyword parameter of each part, the decisions, and how
    many arguments it passes the model."""

    keywords: dict[str, str]  # part -> its keyword parameter: sql, data_sql, label, model, total
    decisions: list[str]
    model_arity: int


def parameters(arguments: ast.arguments, count: int, keywords: bool = False) -> list[str] | None:
    """The names of ``count`` plain positional parameters, when the function takes nothing else (but keywords without
    defaults, when ``keywords``), or None."""
    match arguments:
        case ast.arguments(posonlyargs=[], args=named, vararg=None, kwonlyargs=kwonly, kwarg=None, defaults=[]) if (
            len(named) == count and (keywords or not kwonly)
        ):
            return [a.arg for a in named]
    return None


def helper_of(node: ast.FunctionDef) -> Helper:
    named = parameters(node.args, 3, keywords=True)
    if named is None:
        raise Kept(f"its helper {node.name} does not take three fixtures and its keywords")
    cli, conn, solver = named
    body = node.body[docstring_end(node.body) :]
    if len(body) != 6:
        raise Kept(f"its helper {node.name} is not the engine's six steps")
    rows, cols, sql = execute_of(body[0], cli)
    data, data_sql = fetch_of(body[1], conn)
    model, arity = model_call(body[3], solver, data, {rows, cols})
    result = solve_of(body[4], solver)
    total, decisions = check_of(body[5], [rows, cols, result, data], "decidb_objective_fn")
    parts = {"sql": sql, "data_sql": data_sql, "label": create_of(body[2], solver), "model": model, "total": total}
    keywords = {part: getattr(value, "id", None) for part, value in parts.items()}
    if sorted(map(str, keywords.values())) != sorted(a.arg for a in node.args.kwonlyargs):
        raise Kept(f"its helper {node.name} does not take each step's part as its own keyword")
    return Helper(keywords, decisions, arity)


def helper_call(
    fn: ast.FunctionDef, start: int, helper: Helper
) -> tuple[dict[str, ast.FunctionDef], dict[str, ast.expr | None]]:
    """The test's nested functions, and the value its last statement, the helper call, passes for each part."""
    call = fn.body[-1].value
    nested = {n.name: n for n in fn.body[start:-1] if isinstance(n, ast.FunctionDef)}
    given = {k.arg: k.value for k in call.keywords}
    fixtures = [getattr(a, "id", None) for a in call.args]
    if len(nested) != len(fn.body) - start - 1 or fixtures != list(FIXTURES):
        raise Kept("its helper call is not the three fixtures after strings and nested functions")
    if set(given) != set(helper.keywords.values()):
        raise Kept("its helper call does not pass each of the helper's keywords")
    return nested, {part: given.get(keyword) for part, keyword in helper.keywords.items()}


def model_call(stmt: ast.stmt, solver: str, data: str, others: set[str]) -> tuple[ast.expr, int]:
    """``P(solver, data, ...)``, the further arguments among ``others``: the callee and the argument count."""
    match stmt:
        case ast.Expr(
            value=ast.Call(func=ast.Name() as callee, args=[ast.Name(id=s), ast.Name(id=d), *rest], keywords=[])
        ):
            if (s, d) == (solver, data) and {getattr(arg, "id", None) for arg in rest} <= others:
                return callee, 2 + len(rest)
    raise Kept(f"line {stmt.lineno}: not a call of the model on the solver and the rows")


# --------------------------------------------------------------------------- one test, one row


@dataclass
class Row:
    """One converted test: its row's fields, the functions and constants it adds, its header and its map entry."""

    name: str
    marks: list[ast.expr]
    fields: list[tuple[str, str, str]] = field(default_factory=list)  # keyword, source text, the tree it parses to
    functions: list[tuple[str, str, list[str]]] = field(default_factory=list)  # name, text, its body's trees
    constants: dict[str, tuple[str, str]] = field(default_factory=dict)  # name -> source text, tree
    header: list[str] = field(default_factory=list)
    label: str = ""
    decisions: list[str] = field(default_factory=list)
    restate: str = ""
    travelled: set[int] = field(default_factory=set)  # the comments the copied text carries

    @property
    def stem(self) -> str:
        return self.name.removeprefix("test_")

    def function(self, kind: str, text: str, expected: list[ast.AST]) -> str:
        name = f"_{kind}_{self.stem}"
        self.functions.append((name, text, [dump(node) for node in expected]))
        return name


class Converter:
    """Restates the tests of one file as rows."""

    def __init__(self, file: File) -> None:
        self.file = file
        self.functions = {n.name: n for n in file.tree.body if isinstance(n, ast.FunctionDef)}

    def row(self, fn: ast.FunctionDef, banner: list[str]) -> Row:
        row = Row(fn.name, self.marks(fn))
        if parameters(fn.args, 3) != list(FIXTURES):
            raise Kept(f"its parameters are not {', '.join(FIXTURES)}")
        if not self.file.imports(CHECK_MODULE, "compare_solutions"):
            raise Kept(f"compare_solutions is not {CHECK_MODULE}'s")
        strings, start = leading_strings(fn.body)
        if isinstance(fn, ast.AsyncFunctionDef) or len(fn.body) < start + 2:
            raise Kept("it is async, or has too few statements for the engine's steps")
        helper = self.helper_called(fn.body[-1])
        if helper is None:
            self.plain(row, fn, strings, start)
        else:
            self.through_helper(row, fn, strings, start, helper)
        row.header = banner + docstring_lines(fn) + self.unmoved_comments(fn, row.travelled)
        return row

    def helper_called(self, stmt: ast.stmt) -> ast.FunctionDef | None:
        match stmt:
            case ast.Expr(value=ast.Call(func=ast.Name(id=name))) if name in self.functions:
                return self.functions[name]
        return None

    def marks(self, fn: ast.FunctionDef) -> list[ast.expr]:
        for decorator in fn.decorator_list:
            match decorator.func if isinstance(decorator, ast.Call) else decorator:
                case ast.Attribute(value=ast.Attribute(value=ast.Name(id="pytest"), attr="mark"), attr=name):
                    if name in REFUSED_MARKS:
                        raise Kept(f"it is marked {name}")
                case _:
                    raise Kept(f"line {decorator.lineno}: a decorator that is not a mark")
        return list(fn.decorator_list)

    # ------------------------------------------------------------------ the values

    def values(self, row: Row, strings: dict[str, ast.expr], parts: dict[str, ast.expr | None]) -> None:
        """The ``sql``, ``data_sql`` and ``label`` fields, and the module constants their f-strings read."""
        nodes = {part: self.value(strings, part, node) for part, node in parts.items()}
        renames = {name: constant_name(row.name, name) for name in read_by_fstrings(strings, nodes.values())}
        named = {node.id for node in parts.values() if isinstance(node, ast.Name)}
        unread = sorted(set(strings) - set(renames) - named)
        if unread:
            raise Kept(f"it assigns {', '.join(unread)}, which neither query reads")
        for name in sorted(renames, key=list(strings).index):
            value = strings[name]
            row.constants[renames[name]] = (self.file.segment(value, renames), dump(rename(value, renames)))
        for part, node in nodes.items():
            row.fields.append((part, self.file.segment(node, renames), dump(rename(node, renames))))
        row.label = nodes["label"].value

    @staticmethod
    def value(strings: dict[str, ast.expr], part: str, node: ast.expr | None) -> ast.expr:
        """The node that holds a part's value: a string name's value, or the node itself."""
        if isinstance(node, ast.Name) and node.id in strings and part != "label":
            return strings[node.id]
        if is_string(node, set(strings)) and (part != "label" or isinstance(node, ast.Constant)):
            return node
        raise Kept(f"its {part} is not a string of the test")

    # ------------------------------------------------------------------ plain

    def plain(self, row: Row, fn: ast.FunctionDef, strings: dict[str, ast.expr], start: int) -> None:
        steps = plain_steps(fn.body, start)
        if not isinstance(steps.sql, ast.Name):
            raise Kept("DeciDB's query is not a string name of the test")
        self.values(row, strings, {"sql": steps.sql, "data_sql": steps.data_sql, "label": steps.label})
        test_locals = stores([fn])
        later = {steps.rows, steps.cols, steps.data, steps.result, *FIXTURES}
        if not steps.model:
            raise Kept("its model has no statements")
        self.movable("its model", steps.model, {FIXTURES[2], steps.data}, test_locals, later)
        lines = [n for n in range(steps.fetch.end_lineno + 1, steps.solve.lineno) if n not in range_of(steps.create)]
        text = f"def _model_{row.stem}({FIXTURES[2]}, {steps.data}):\n" + self.copied(lines, row)
        row.fields.append(("model", row.function("model", text, steps.model), dump(ast.Name(f"_model_{row.stem}"))))
        self.coefficients(row, steps, test_locals, later)
        row.decisions = steps.decisions

    def coefficients(self, row: Row, steps: Steps, test_locals: set[str], later: set[str]) -> None:
        lam, cols = steps.restatement, steps.cols
        if not isinstance(lam, ast.Lambda):
            raise Kept(f"line {steps.check.lineno}: coeff_fn is not a lambda")
        self.movable("its index lines", steps.index, {cols}, test_locals, later)
        self.movable("its coeff_fn", [lam], {cols} | stores(steps.index), test_locals, later)
        row.travelled |= self.file.comments_within(lam)
        factory = ast.Lambda(
            ast.arguments(posonlyargs=[], args=[ast.arg(cols)], kwonlyargs=[], kw_defaults=[], defaults=[]), lam
        )
        if not steps.index:
            row.fields.append(("coeff", f"lambda {cols}: {self.file.segment(lam)}", dump(factory)))
            row.restate = "coeff"
            return
        lines = range(steps.solve.end_lineno + 1, steps.check.lineno)
        text = f"def _coeff_{row.stem}({cols}):\n{self.copied(lines, row)}    return {self.file.segment(lam)}\n"
        name = row.function("coeff", text, steps.index + [ast.Return(lam)])
        row.fields.append(("coeff", name, dump(ast.Name(name))))
        row.restate = "coeff_lines"

    @staticmethod
    def movable(what: str, nodes: list[ast.AST], taken: set[str], test_locals: set[str], later: set[str]) -> None:
        """Keep the test a function when ``nodes``, moved out of it, would read or rebind its locals, or leave it."""
        read = read_locals(nodes, taken, test_locals)
        rebound = sorted(stores(nodes) & later)
        if read:
            raise Kept(f"{what} reads {', '.join(read)}, a local of the test")
        if rebound:
            raise Kept(f"{what} rebinds {', '.join(rebound)}")
        if escapes(nodes):
            raise Kept(f"{what} leaves it")

    # ------------------------------------------------------------------ through a helper

    def through_helper(
        self, row: Row, fn: ast.FunctionDef, strings: dict[str, ast.expr], start: int, helper_def: ast.FunctionDef
    ) -> None:
        helper = helper_of(helper_def)
        nested, parts = helper_call(fn, start, helper)
        self.values(row, strings, {part: parts[part] for part in ("sql", "data_sql", "label")})
        model, total = (nested.get(getattr(parts[part], "id", None)) for part in ("model", "total"))
        if model is None or total is None or len(nested) != 2 or model is total:
            raise Kept("its helper call does not pass its two nested functions as the model and the objective")
        test_locals = stores([fn])
        for kind, node, arity in (("model", model, helper.model_arity), ("total", total, 2)):
            name = self.moved(row, kind, node, arity, test_locals)
            row.fields.append((kind, name, dump(ast.Name(name))))
        row.decisions, row.restate = helper.decisions, "total"

    def moved(self, row: Row, kind: str, node: ast.FunctionDef, arity: int, test_locals: set[str]) -> str:
        """A nested function moved to module level as ``_<kind>_<stem>``, with the two parameters the engine passes."""
        params = parameters(node.args, arity)
        if node.decorator_list or params is None:
            raise Kept(f"line {node.lineno}: {node.name} does not take what the helper passes it")
        read = read_locals(node.body, set(params[:2]), test_locals | set(params[2:]))
        if read:
            raise Kept(f"{node.name} reads {', '.join(read)}, which the engine does not pass it")
        header = [node.lineno] + [n.end_lineno for n in ast.walk(node.args) if hasattr(n, "end_lineno")]
        lines = range(min(max(header) + 1, node.body[0].lineno), node.end_lineno + 1)  # from the line after the header
        text = f"def _{kind}_{row.stem}({', '.join(params[:2])}):\n" + self.copied(lines, row)
        return row.function(kind, text, node.body)

    # ------------------------------------------------------------------ text and comments

    def copied(self, lines: Iterable[int], row: Row) -> str:
        """The file's ``lines`` (1-based) at their own indentation, which Black sets in the block (a string's lines keep
        theirs), blank ones at either end dropped (each range holds a statement); their comments travel with them."""
        lines = list(lines)
        row.travelled |= self.file.comments_in(lines)
        picked = [self.file.lines[line - 1] for line in lines]
        while not picked[0].strip():
            picked.pop(0)
        while not picked[-1].strip():
            picked.pop()
        return "".join(picked)

    def unmoved_comments(self, fn: ast.FunctionDef, travelled: set[int]) -> list[str]:
        first = min([fn.lineno] + [d.lineno for d in fn.decorator_list])
        span = range(first, fn.end_lineno + 1)
        return [text for i, (line, _, text) in enumerate(self.file.comments) if line in span and i not in travelled]


def docstring_lines(fn: ast.FunctionDef) -> list[str]:
    text = ast.get_docstring(fn, clean=True)
    return [f"# {line}".rstrip() for line in text.splitlines()] if text else []


def read_by_fstrings(strings: dict[str, ast.expr], nodes: Iterable[ast.expr]) -> set[str]:
    """The string names the f-strings among ``nodes``, and those of the names they read, read (a string reads none)."""
    todo, found = list(nodes), set()
    while todo:
        node = todo.pop()
        for name in loads([node]):
            found.add(name)
            todo.append(strings[name])
    return found


def range_of(node: ast.AST) -> range:
    return range(node.lineno, node.end_lineno + 1)


def constant_name(test: str, local: str) -> str:
    return f"_{test.removeprefix('test_').upper()}_{local.upper().removesuffix('_SQL')}"


class _Renamer(ast.NodeTransformer):
    def __init__(self, renames: dict[str, str]) -> None:
        self.renames = renames

    def visit_Name(self, node: ast.Name) -> ast.Name:
        return ast.Name(self.renames.get(node.id, node.id), node.ctx)


def rename(node: ast.AST, renames: dict[str, str]) -> ast.AST:
    return _Renamer(renames).visit(copy.deepcopy(node))


# --------------------------------------------------------------------------- the block


def row_text(row: Row, file: File) -> str:
    fields = "".join(f"        {keyword}={text},\n" for keyword, text, _ in row.fields)
    if row.decisions != ["x"]:
        names = [f'"{decision}"' for decision in row.decisions]
        fields += f"        decisions=({', '.join(names)}{',' if len(names) == 1 else ''}),\n"
    case = f'RawCase(\n        "{row.name}",\n{fields}    )'
    if row.marks:
        case = f"pytest.param({case}, marks=[{', '.join(file.segment(mark) for mark in row.marks)}])"
    return "".join(f"    {line}\n" for line in row.header) + f"    {case},\n"


def block_text(rows: list[Row], file: File) -> str:
    """The block appended to the file, before Black."""
    parts = [f"{name} = ({text})\n" for row in rows for name, (text, _) in row.constants.items()]
    parts += [text for row in rows for _, text, _ in row.functions]
    parts.append("CASES = [\n" + "".join(row_text(row, file) for row in rows) + "]\n")
    return "\n\n".join(parts + [TEST_CASE])


def expected_fields(row: Row) -> dict[str, str]:
    expected = {keyword: tree for keyword, _, tree in row.fields}
    if row.decisions != ["x"]:
        expected["decisions"] = dump(ast.Tuple([ast.Constant(d) for d in row.decisions], ast.Load()))
    return expected


def marked_call(row: Row, element: ast.expr) -> ast.expr | None:
    """A parsed row's call: the row itself for a test without marks, else the call a ``pytest.param`` with the test's
    marks wraps (None when the row is not that)."""
    if not row.marks:
        return element
    match element:
        case ast.Call(
            func=ast.Attribute(attr="param"),
            args=[call],
            keywords=[ast.keyword(arg="marks", value=ast.List(elts=marks))],
        ) if [dump(m) for m in marks] == [dump(m) for m in row.marks]:
            return call
    return None


def check_row(row: Row, element: ast.expr) -> str | None:
    """What is wrong with a parsed row, or None."""
    call = marked_call(row, element)
    if call is None:
        return f"{row.name}: it is not a pytest.param with the test's marks"
    keywords = {k.arg: dump(k.value) for k in call.keywords}
    if dump(call.func) != dump(ast.Name("RawCase")) or [dump(a) for a in call.args] != [dump(ast.Constant(row.name))]:
        return f"{row.name}: the row is not RawCase({row.name!r}, ...)"
    if keywords != expected_fields(row):
        return f"{row.name}: a field is not the old value's tree"
    return None


def body_problems(defs: dict[str, ast.FunctionDef], rows: list[Row]) -> list[str]:
    return [
        f"{name}: its body is not the old statements' tree"
        for row in rows
        for name, _, expected in row.functions
        if [dump(s) for s in defs[name].body] != expected
    ]


def constant_problems(assigned: dict[str, ast.expr], rows: list[Row]) -> list[str]:
    return [
        f"{name}: not the old string's tree"
        for row in rows
        for name, (_, expected) in row.constants.items()
        if dump(assigned[name]) != expected
    ]


def check_block(block: str, rows: list[Row]) -> None:
    """Each moved body, constant and field parses to the old tree; the table and test_case are as planned."""
    tree = ast.parse(block)
    defs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    assigned = {n.targets[0].id: n.value for n in tree.body if isinstance(n, ast.Assign)}
    problems = body_problems(defs, rows) + constant_problems(assigned, rows)
    elements = assigned["CASES"].elts
    problems += [p for row, element in zip(rows, elements) if (p := check_row(row, element)) is not None]
    if len(elements) != len(rows) or dump(defs[_SUCCESSOR]) != dump(ast.parse(TEST_CASE).body[0]):
        problems.append("the table or test_case is not as planned")
    if problems:
        raise Refusal("self-check: " + "; ".join(problems))


def added_names(rows: list[Row]) -> set[str]:
    names = {name for row in rows for name in row.constants} | {name for row in rows for name, _, _ in row.functions}
    return names | {"CASES", _SUCCESSOR}


def import_point(tree: ast.Module) -> int:
    """The line after which the imports go: the end of the module's leading imports, after its docstring."""
    start = docstring_end(tree.body)
    end = tree.body[0].end_lineno if start else 0
    for node in tree.body[start:]:
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            break
        end = node.end_lineno
    return end


def imports_needed(file: File) -> list[str]:
    """The import lines to add: those the file lacks; a name it binds otherwise stops the run."""
    bound, needed = file.globals(), []
    for line, name in IMPORTS:
        module = None if name == "pytest" else line.split()[1]
        if file.imports(module, name):
            continue
        if name in bound:
            raise Refusal(f"{file.name}: binds {name}, which the block imports")
        needed.append(line)
    return needed


def check_module(file: File, new: str, imports: list[str], point: int, block: str) -> None:
    """The edited module is the old one's nodes, the imports after its leading ones, and the block's nodes."""
    old_nodes = [dump(n) for n in file.tree.body]
    at = sum(1 for n in file.tree.body if n.end_lineno <= point)
    expected = old_nodes[:at] + [dump(ast.parse(line).body[0]) for line in imports] + old_nodes[at:]
    expected += [dump(n) for n in ast.parse(block).body]
    if [dump(n) for n in ast.parse(new).body] != expected:
        raise Refusal(f"{file.name}: self-check: the module is not its old nodes with the imports and the block")


def edited(file: File, rows: list[Row]) -> str:
    """The file with the imports and the block added; every check run."""
    clash = sorted(added_names(rows) & file.globals())
    if clash:
        raise Refusal(f"{file.name}: already binds {', '.join(clash)}")
    if not file.text.endswith("\n"):
        raise Refusal(f"{file.name}: does not end with a newline")
    imports = imports_needed(file)
    block = black.format_str(block_text(rows, file), mode=kit.BLACK_MODE)
    check_block(block, rows)
    point, lines = import_point(file.tree), file.lines
    new = "".join(lines[:point] + [f"{line}\n" for line in imports] + lines[point:]) + "\n\n" + block
    check_module(file, new, imports, point, block)
    if kit.is_black_clean(file.text) and not kit.is_black_clean(new):
        raise Refusal(f"{file.name}: self-check: the file is Black-clean, and the edited file is not")
    return new


# --------------------------------------------------------------------------- a file's plan


@dataclass
class Plan:
    """What the run does to one file and its twin module."""

    name: str
    old: str
    new: str | None
    rows: list[Row]
    kept: list[tuple[str, str]]
    twin: str | None = None  # the twin module's name, when there is one
    twin_old: str | None = None
    twin_new: str | None = None
    unjudged_names: set[str] = field(default_factory=set)  # the converted tests UNJUDGED leaves without a twin


def table_ids(tree: ast.Module) -> list[str] | None:
    """The ids of the module's ``CASES`` table, or None when it has none."""
    for node in tree.body:
        match node:
            case ast.Assign(targets=[ast.Name(id="CASES")], value=ast.List(elts=elts)):
                return [ids for e in elts for ids in row_id(e)]
    return None


def row_id(element: ast.expr) -> list[str]:
    match element:
        case ast.Call(func=ast.Attribute(attr="param"), args=[inner, *_]):
            return row_id(inner)
        case ast.Call(func=ast.Name(id="RawCase"), args=[ast.Constant(value=str() as name), *_]):
            return [name]
    return []


def banner(file: File, fn: ast.FunctionDef) -> list[str]:
    """The module's comments between the node before ``fn`` and ``fn``."""
    first = min([fn.lineno] + [d.lineno for d in fn.decorator_list])
    before = max([0] + [n.end_lineno for n in file.tree.body if n.end_lineno < first])
    return [text for line, _, text in file.comments if before < line < first]


def tests_of(file: File, table: list[str] | None) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    """The module's test functions, its table's test_case left out; a name defined twice stops the run."""
    tests = [
        n
        for n in file.tree.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        and n.name.startswith("test")
        and (table is None or n.name != _SUCCESSOR)
    ]
    twice = sorted({n.name for n in tests if [t.name for t in tests].count(n.name) > 1})
    if twice:
        raise Refusal(f"{file.name}: defines {', '.join(twice)} twice")
    return tests


def plan_text(name: str, text: str) -> tuple[str | None, list[Row], list[tuple[str, str]]]:
    """The edited text (None when nothing is added), the rows and the kept tests of one file."""
    file = File.read(name, text)
    table = table_ids(file.tree)
    converter, rows, kept = Converter(file), [], []
    for fn in tests_of(file, table):
        try:
            rows.append(converter.row(fn, banner(file, fn)))
        except Kept as why:
            kept.append((fn.name, str(why)))
    missing = [row.name for row in rows if table is not None and row.name not in table]
    if missing:
        raise Refusal(f"{name}: has a CASES table without {', '.join(missing)}; add them by hand")
    return (edited(file, rows) if rows and table is None else None), rows, kept


def plan_file(root: Path, name: str) -> Plan:
    path = root / name
    if path.suffix != ".py" or not path.is_file() or not path.resolve().is_relative_to((root / kit.SCANNED).resolve()):
        raise Refusal(f"{name}: not a Python file under {kit.SCANNED}/")
    text = path.read_text(encoding="utf-8")
    new, rows, kept = plan_text(name, text)
    if new is not None:
        plan_text(name, new)  # the edited file's table names each converted test, or the run stops
    plan = Plan(name, text, new, rows, kept)
    twin_plan(root, plan)
    return plan


# --------------------------------------------------------------------------- the twin module


def twin_name(name: str) -> str:
    return name.removesuffix(".py") + "_strict.py"


def case_twin_id(plan: Plan, test: str) -> str:
    return f"{plan.twin}::{_SUCCESSOR}[{test}]"


def table_keys(value: ast.expr, where: str) -> list[str]:
    """The keys of a twin table: a dict literal's string keys, or what any other expression evaluates to."""
    if isinstance(value, ast.Dict) and all(is_constant_string(k) for k in value.keys):
        return [k.value for k in value.keys]
    try:
        return list(eval(compile(ast.Expression(value), where, "eval"), {"Defect": lambda *a, **k: None}))
    except Exception as error:  # noqa: BLE001 - any failure to read the table stops the run
        raise Refusal(f"{where}: cannot read its table: {error}") from None


def twin_entries(plan: Plan, file: File, value: ast.expr, where: str) -> list[tuple[str, ast.expr]]:
    """The entries a table gains: one per entry that names a converted test and has no case-twin entry yet."""
    keys, entries = table_keys(value, where), []
    for row in plan.rows:
        found = [key for key in (f"{plan.twin}::{row.name}", row.name) if key in keys]
        if not found or case_twin_id(plan, row.name) in keys:
            continue
        if not isinstance(value, ast.Dict):
            raise Refusal(
                f"{where}: its table names {row.name} and is not a dict literal; add the case's entry by hand"
            )
        entries.append((case_twin_id(plan, row.name), value.values[keys.index(found[0])]))
    return entries


def twin_plan(root: Path, plan: Plan) -> None:
    """The twin module's entries for the plan's rows, and which converted tests UNJUDGED leaves without a twin."""
    name = twin_name(plan.name)
    if not plan.rows or not (root / name).is_file():
        return
    plan.twin = name
    file = File.read(name, (root / name).read_text(encoding="utf-8"))
    edits, added = [], {}
    for node in file.tree.body:
        match node:
            case ast.Assign(targets=[ast.Name(id=table)], value=value) if table in TABLES:
                entries = twin_entries(plan, file, value, f"{name}: {table}")
                edits += [entry_edit(file, value, entries)] if entries else []
                added[table] = {key: dump(source) for key, source in entries}
                plan.unjudged_names |= set(table_keys(value, name)) if table == "UNJUDGED" else set()
    plan.twin_old = file.text
    if edits:
        new = black.format_str(kit.applied(file.text.encode(), edits).decode(), mode=kit.BLACK_MODE)
        check_twin(file, File.read(name, new), added)
        plan.twin_new = new


def entry_edit(file: File, value: ast.Dict, entries: list[tuple[str, ast.expr]]) -> kit.Edit:
    """The entries inserted after the table's last one (a table with an entry to copy is not empty)."""
    text = "".join(f", {json.dumps(key)}: {file.segment(source)}" for key, source in entries)
    return (file.source.end(value.values[-1]), file.source.end(value.values[-1]), text.encode())


def _tables(file: File) -> tuple[dict[str, dict[str, str]], list[str]]:
    """The module's dict-literal twin tables, entry by entry, and the dumps of its other nodes."""
    tables, others = {}, []
    for node in file.tree.body:
        match node:
            case ast.Assign(targets=[ast.Name(id=table)], value=ast.Dict(keys=keys, values=values)) if table in TABLES:
                tables[table] = {getattr(k, "value", None): dump(v) for k, v in zip(keys, values)}
            case _:
                others.append(dump(node))
    return tables, others


def check_twin(old: File, new: File, added: dict[str, dict[str, str]]) -> None:
    """The twin module is the old one with each table's added entries, each the tree of the entry it copies."""
    (before, others), (after, new_others) = _tables(old), _tables(new)
    expected = {table: entries | added.get(table, {}) for table, entries in before.items()}
    if after != expected or others != new_others:
        raise Refusal(f"{new.name}: self-check: the twin module is not the old one with the added entries")


# --------------------------------------------------------------------------- the map


def map_entries(plan: Plan, marks: dict[str, dict]) -> list[dict]:
    entries = []
    for row in plan.rows:
        old_id = f"{plan.name}::{row.name}"
        if old_id not in marks:
            raise Refusal(f"--marks has no entry for {old_id}")
        has_twin = plan.twin is not None and row.name not in plan.unjudged_names
        entries.append(
            {
                "file": plan.name,
                "old": row.name,
                "old_id": old_id,
                "case_id": f"{plan.name}::{_SUCCESSOR}[{row.name}]",
                "old_twin_id": f"{plan.twin}::{row.name}" if has_twin else None,
                "case_twin_id": case_twin_id(plan, row.name) if plan.twin else None,
                "label": row.label,
                "decisions": row.decisions,
                "restate": row.restate,
                "marks": marks[old_id]["marks"],
            }
        )
    return entries


def write_map(path: Path, start: str, plans: list[Plan], marks_path: Path) -> None:
    marks = json.loads(marks_path.read_text())
    marks = marks.get("tests", marks)
    cases = [entry for plan in plans for entry in map_entries(plan, marks)]
    kept = [f"{plan.name}::{name}" for plan in plans for name, _ in plan.kept]
    path.write_text(json.dumps({"start": start, "cases": cases, "kept": kept}, indent=1) + "\n")
    lines = [f"# Case map from {start}", "", f"{len(cases)} cases, {len(kept)} tests kept as functions.", ""]
    lines += [
        "| case id | old twin | case twin | label | decisions | restate | marks |",
        "|---|---|---|---|---|---|---|",
    ]
    lines += [
        f"| `{c['case_id']}` | `{c['old_twin_id']}` | `{c['case_twin_id']}` | `{c['label']}` | "
        f"{', '.join(c['decisions'])} | {c['restate']} | {', '.join(c['marks'])} |"
        for c in cases
    ]
    lines += ["", "## Kept", ""] + [f"- `{plan.name}::{n}`: {why}" for plan in plans for n, why in plan.kept]
    path.with_suffix(".md").write_text("\n".join(lines) + "\n")


# --------------------------------------------------------------------------- the run


def summary(plans: list[Plan]) -> list[str]:
    lines = []
    for plan in plans:
        twin = "" if plan.twin_new is None else f"; {plan.twin} gains entries"
        held = " (already in CASES)" if plan.new is None and plan.rows else ""
        lines.append(f"{plan.name}: {len(plan.rows)} cases{held}{twin}")
        lines += [f"  kept {name}: {why}" for name, why in plan.kept]
    return lines


def changed_files(plans: list[Plan]) -> list[tuple[str, str, str]]:
    found = [(p.name, p.old, p.new) for p in plans if p.new is not None]
    return found + [(p.twin, p.twin_old, p.twin_new) for p in plans if p.twin_new is not None]


def run(root: Path, names: list[str], write: bool, map_args: tuple[Path, str, Path] | None) -> int:
    try:
        plans = [plan_file(root, name) for name in names]
        if map_args is not None:
            write_map(map_args[0], map_args[1], plans, map_args[2])
    except (Refusal, OSError, ValueError) as error:
        print(f"refused, nothing written: {error}", file=sys.stderr)
        return 2
    changes = changed_files(plans)
    if not write:
        for name, old, new in changes:
            sys.stdout.writelines(
                kit.diff(kit.Change(name=name, plan=kit.Plan(), old=old.encode(), new=new.encode(), formatted=True))
            )
    print("\n".join(summary(plans)))
    if not changes:
        print("Nothing to change.")
        return 0
    if not write:
        print(f"Dry run: {len(changes)} files would change. Run again with --write to apply.")
        return 1
    for name, _, new in changes:
        (root / name).write_text(new, encoding="utf-8")
    print(f"Wrote {len(changes)} files.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("root", type=Path, nargs="?", metavar="ROOT", help=f"the folder that holds {kit.SCANNED}/")
    parser.add_argument("files", nargs="*", metavar="FILE", help="the test files, as paths under ROOT")
    parser.add_argument("--write", action="store_true", help="edit the files (default: print the diffs and the plan)")
    parser.add_argument("--map", type=Path, help="write the map here, and MAP.md beside it")
    parser.add_argument("--marks", type=Path, help="the collected marks of the tests (with --map)")
    parser.add_argument("--start", help="the commit the tests are read from (with --map)")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        if args.root is not None or args.write:
            parser.error("--self-test takes no ROOT and no --write")
        return self_test()
    if not args.files or len({args.map is None, args.marks is None, args.start is None}) != 1:  # FILE needs ROOT
        parser.error("give ROOT and FILE..., and --map with --marks and --start, or --self-test")
    root = args.root.resolve()
    problem = kit.dirty_tree(root) if args.write else None
    if problem is not None:
        print(f"refused, nothing written: {problem}", file=sys.stderr)
        return 2
    map_args = None if args.map is None else (args.map, args.start, args.marks)
    return run(root, args.files, args.write, map_args)


# --------------------------------------------------------------------------- self-test

_ENGINE = '''\
def _engine(cli, conn, solver, *, label, query, rows_sql, build, total):
    """The engine's steps."""
    rows, cols = cli.execute(query)
    data = conn.execute(rows_sql).fetchall()
    solver.create_model(label)
    build(solver, data, cols, rows)
    result = solver.solve()
    compare_solutions(rows, cols, result, data, ["x", "w"], decidb_objective_fn=total)
'''

_EVERY_SHAPE = f'''\
"""A probe module."""

import pytest
from testkit.judge.answer import compare_solutions
from testkit.oracle.model import VarType, ObjSense


{_ENGINE}

# A banner over the first test.


@pytest.mark.smoke
# between the mark and the def
@pytest.mark.filterwarnings("ignore")
def test_first(decidb_cli, duckdb_conn, oracle_solver):
    """The first test.

    Its second paragraph.
    """
    base = "SELECT 1 AS id, 2.0 AS v"  # the rows
    sql = f"""
        SELECT id, v, x FROM ({{base}}) DECIDE x(BOOL) MAXIMIZE SUM(x * v)
    """
    decidb_rows, decidb_cols = decidb_cli.execute(sql)
    # before the fetch
    data = duckdb_conn.execute(f"SELECT id, v FROM ({{base}})").fetchall()
    n = len(data)  # before the model
    oracle_solver.create_model("first")
    # in the model

    def scale(value):
        return 2.0 * value

    for row in data:
        oracle_solver.add_variable(f"x_{{row[0]}}", VarType.BINARY)
    oracle_solver.set_objective({{f"x_{{row[0]}}": scale(row[1]) / n for row in data}}, ObjSense.MAXIMIZE)
    result = oracle_solver.solve()

    # in the index lines
    v_idx = decidb_cols.index("v")

    compare_solutions(
        decidb_rows,
        decidb_cols,
        result,
        data,
        ["x"],
        # above the lambda
        coeff_fn=lambda row: {{"x": float(row[v_idx])}},  # beside it
    )


def test_second(decidb_cli, duckdb_conn, oracle_solver):
    sql = "SELECT id, y FROM t DECIDE y(BOOL) MAXIMIZE SUM(y)"
    rows, cols = decidb_cli.execute(sql)
    data = duckdb_conn.execute("SELECT id FROM t").fetchall()
    oracle_solver.create_model("second")
    oracle_solver.add_variable("y_0", VarType.BINARY)
    oracle_solver.set_objective({{"y_0": 1.0}}, ObjSense.MAXIMIZE)
    res = oracle_solver.solve()
    compare_solutions(rows, cols, res, data, ["y"], coeff_fn=lambda r: {{"y": 1.0}})


def test_third(decidb_cli, duckdb_conn, oracle_solver):
    """Through the helper."""
    data_sql = "SELECT 1 AS id, 2.0 AS v"
    decide_sql = """SELECT id, v, x FROM t DECIDE x(BOOL) MAXIMIZE SUM(x * v)"""

    def build(oracle, data, cols, rows):
        # in the nested model
        name = """x_0
        """.strip()
        oracle.add_variable(name, VarType.BINARY)

        oracle.set_objective({{"x_0": data[0][1]}}, ObjSense.MAXIMIZE)

    def objective(rs, cs):
        return sum(float(r[cs.index("x")]) * float(r[cs.index("v")]) for r in rs)

    _engine(
        decidb_cli,
        duckdb_conn,
        oracle_solver,
        label="third",
        query=decide_sql,
        rows_sql=data_sql,
        build=build,
        total=objective,
    )


def test_kept(decidb_cli):
    assert decidb_cli
'''

_EVERY_SHAPE_TWIN = '''\
"""A twin."""

from suites.pkg import test_a as _module
from testkit.plugins.twins import Defect, twins

REASON = "no twin"
DEFECTS = {"test_first": Defect("BUG-1", "a wrong answer")}
UNJUDGED = {"suites/pkg/test_a_strict.py::test_second": "it runs as it is", "test_third": REASON}

globals().update(twins(_module, defects=DEFECTS, unjudged=UNJUDGED))
'''

_EVERY_SHAPE_BLOCK = '''\
_FIRST_BASE = "SELECT 1 AS id, 2.0 AS v"


def _model_first(oracle_solver, data):
    n = len(data)  # before the model
    # in the model

    def scale(value):
        return 2.0 * value

    for row in data:
        oracle_solver.add_variable(f"x_{row[0]}", VarType.BINARY)
    oracle_solver.set_objective({f"x_{row[0]}": scale(row[1]) / n for row in data}, ObjSense.MAXIMIZE)


def _coeff_first(decidb_cols):
    # in the index lines
    v_idx = decidb_cols.index("v")
    return lambda row: {"x": float(row[v_idx])}


def _model_second(oracle_solver, data):
    oracle_solver.add_variable("y_0", VarType.BINARY)
    oracle_solver.set_objective({"y_0": 1.0}, ObjSense.MAXIMIZE)


def _model_third(oracle, data):
    # in the nested model
    name = """x_0
        """.strip()
    oracle.add_variable(name, VarType.BINARY)

    oracle.set_objective({"x_0": data[0][1]}, ObjSense.MAXIMIZE)


def _total_third(rs, cs):
    return sum(float(r[cs.index("x")]) * float(r[cs.index("v")]) for r in rs)


CASES = [
    # A banner over the first test.
    # The first test.
    #
    # Its second paragraph.
    # between the mark and the def
    # the rows
    # before the fetch
    # above the lambda
    # beside it
    pytest.param(
        RawCase(
            "test_first",
            sql=f"""
        SELECT id, v, x FROM ({_FIRST_BASE}) DECIDE x(BOOL) MAXIMIZE SUM(x * v)
    """,
            data_sql=f"SELECT id, v FROM ({_FIRST_BASE})",
            label="first",
            model=_model_first,
            coeff=_coeff_first,
        ),
        marks=[pytest.mark.smoke, pytest.mark.filterwarnings("ignore")],
    ),
    RawCase(
        "test_second",
        sql="SELECT id, y FROM t DECIDE y(BOOL) MAXIMIZE SUM(y)",
        data_sql="SELECT id FROM t",
        label="second",
        model=_model_second,
        coeff=lambda cols: lambda r: {"y": 1.0},
        decisions=("y",),
    ),
    # Through the helper.
    RawCase(
        "test_third",
        sql="""SELECT id, v, x FROM t DECIDE x(BOOL) MAXIMIZE SUM(x * v)""",
        data_sql="SELECT 1 AS id, 2.0 AS v",
        label="third",
        model=_model_third,
        total=_total_third,
        decisions=("x", "w"),
    ),
]


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.id)
def test_case(case, decidb_cli, duckdb_conn, oracle_solver):
    run(case, decidb_cli, duckdb_conn, oracle_solver)
'''

_EVERY_SHAPE_AFTER = (
    _EVERY_SHAPE.replace(
        "from testkit.oracle.model import VarType, ObjSense\n",
        "from testkit.oracle.model import VarType, ObjSense\n"
        "from testkit.cases.case import RawCase\nfrom testkit.cases.engine import run\n",
    )
    + "\n\n"
    + _EVERY_SHAPE_BLOCK
)

_EVERY_SHAPE_TWIN_AFTER = _EVERY_SHAPE_TWIN.replace(
    'DEFECTS = {"test_first": Defect("BUG-1", "a wrong answer")}\n'
    'UNJUDGED = {"suites/pkg/test_a_strict.py::test_second": "it runs as it is", "test_third": REASON}\n',
    """DEFECTS = {
    "test_first": Defect("BUG-1", "a wrong answer"),
    "suites/pkg/test_a_strict.py::test_case[test_first]": Defect("BUG-1", "a wrong answer"),
}
UNJUDGED = {
    "suites/pkg/test_a_strict.py::test_second": "it runs as it is",
    "test_third": REASON,
    "suites/pkg/test_a_strict.py::test_case[test_second]": "it runs as it is",
    "suites/pkg/test_a_strict.py::test_case[test_third]": REASON,
}
""",
)

_MIN_HEAD = '''\
import pytest
from testkit.judge.answer import compare_solutions


'''
_MIN = '''\
def test_a(decidb_cli, duckdb_conn, oracle_solver):
    sql = "Q"
    decidb_rows, decidb_cols = decidb_cli.execute(sql)
    data = duckdb_conn.execute("D").fetchall()
    oracle_solver.create_model("a")
    oracle_solver.add_variable("x_0")
    result = oracle_solver.solve()
    compare_solutions(decidb_rows, decidb_cols, result, data, ["x"], coeff_fn=lambda row: {"x": 1.0})
'''
_HELPER = '''\
def test_a(decidb_cli, duckdb_conn, oracle_solver):
    data_sql = "D"
    decide_sql = "Q"

    def build(oracle, data, cols, rows):
        oracle.add_variable("x_0")

    def objective(rs, cs):
        return 1.0

    _engine(
        decidb_cli, duckdb_conn, oracle_solver, label="h", query=decide_sql, rows_sql=data_sql, build=build, total=objective
    )
'''


def _variant(base: str, *edits: tuple[str, str]) -> str:
    for old, new in edits:
        if base.count(old) != 1:
            raise AssertionError(f"probe edit {old!r} does not occur once")
        base = base.replace(old, new)
    return base


def _minimal(*edits: tuple[str, str]) -> str:
    return _variant(_MIN_HEAD + _MIN, *edits)


def _helper(*edits: tuple[str, str]) -> str:
    return _variant(_MIN_HEAD + _ENGINE + "\n\n" + _HELPER, *edits)


#: (label, the text of suites/pkg/test_a.py, a text the dry run's output holds): each test stays a function.
_KEPT = [
    (
        "fixtures in another order",
        _minimal(("duckdb_conn, oracle_solver)", "oracle_solver, duckdb_conn)")),
        "its parameters are not",
    ),
    (
        "another compare_solutions",
        _minimal(("from testkit.judge.answer", "from elsewhere")),
        "compare_solutions is not",
    ),
    ("a keyword-only parameter", _minimal(("oracle_solver):", "oracle_solver, *, k=1):")), "its parameters are not"),
    ("a *args parameter", _minimal(("oracle_solver):", "oracle_solver, *rest):")), "its parameters are not"),
    ("a **kwargs parameter", _minimal(("oracle_solver):", "oracle_solver, **rest):")), "its parameters are not"),
    ("a parameter with a default", _minimal(("oracle_solver):", "oracle_solver=None):")), "its parameters are not"),
    ("positional-only parameters", _minimal(("oracle_solver):", "oracle_solver, /):")), "its parameters are not"),
    (
        "the check's arguments in another order",
        _minimal(("compare_solutions(decidb_rows, decidb_cols,", "compare_solutions(decidb_cols, decidb_rows,")),
        "the last statement is not",
    ),
    (
        "a plain test's check with a total",
        _minimal(('coeff_fn=lambda row: {"x": 1.0}', "decidb_objective_fn=lambda rs, cs: 1.0")),
        "the last statement is not",
    ),
    ("a decision that is a number", _minimal(('["x"]', '["x", 1]')), "the last statement is not"),
    (
        "a label that is an f-string",
        _minimal(('create_model("a")', 'create_model(f"{sql}")')),
        "its label is not a string",
    ),
    (
        "a query that is a module constant",
        _variant(_MIN_HEAD + 'SQL = "Q"\n\n\n' + _MIN, ('    sql = "Q"\n', ""), ("execute(sql)", "execute(SQL)")),
        "its sql is not a string",
    ),
    (
        "a model with no statements",
        _minimal(('    oracle_solver.add_variable("x_0")\n', "")),
        "its model has no statements",
    ),
    (
        "a nested model with *args",
        _helper(("build(oracle, data, cols, rows)", "build(oracle, data, cols, rows, *more)")),
        "does not take what the helper passes",
    ),
    (
        "a nested model with **kwargs",
        _helper(("build(oracle, data, cols, rows)", "build(oracle, data, cols, rows, **more)")),
        "does not take what the helper passes",
    ),
    (
        "a nested model with a default",
        _helper(("build(oracle, data, cols, rows)", "build(oracle, data, cols, rows=None)")),
        "does not take what the helper passes",
    ),
    (
        "a nested model with a keyword-only parameter",
        _helper(("build(oracle, data, cols, rows)", "build(oracle, data, cols, rows, *, k)")),
        "does not take what the helper passes",
    ),
    ("a helper with *args", _helper(("solver, *, label", "solver, *more, label")), "does not take three fixtures"),
    ("a helper with a default", _helper(("solver, *, label", "solver=None, *, label")), "does not take three fixtures"),
    ("a positional-only helper", _helper(("solver, *, label", "solver, /, *, label")), "does not take three fixtures"),
    ("an async test", _minimal(("def test_a", "async def test_a")), "it is async"),
    (
        "too few statements",
        _MIN_HEAD + 'def test_a(decidb_cli, duckdb_conn, oracle_solver):\n    sql = "Q"\n',
        "too few",
    ),
    ("a decorator that is not a mark", _minimal(("def test_a", "@staticmethod\ndef test_a")), "not a mark"),
    ("a large_scale test", _minimal(("def test_a", "@pytest.mark.large_scale\ndef test_a")), "marked large_scale"),
    (
        "a parametrized test",
        _minimal(("def test_a", '@pytest.mark.parametrize("k", [1])\ndef test_a')),
        "marked parametrize",
    ),
    (
        "a test that uses a fixture by mark",
        _minimal(("def test_a", '@pytest.mark.usefixtures("f")\ndef test_a')),
        "marked usefixtures",
    ),
    ("no execute", _minimal(("decidb_rows, decidb_cols =", "decidb_rows =")), "not `R, C = decidb_cli.execute"),
    ("no fetchall", _minimal((".fetchall()", ".fetchone()")), "not `D = duckdb_conn.execute"),
    ("no create_model", _minimal(("create_model(", "create(")), "no oracle_solver.create_model(<label>)"),
    ("no solve()", _minimal(("solve()", "solve(5)")), "no RES = oracle_solver.solve()"),
    ("a tolerance", _minimal(('1.0})\n', "1.0}, tolerance=1e-3)\n")), "the last statement is not"),
    ("a decision that is no string", _minimal(('["x"]', "[x]")), "the last statement is not"),
    (
        "the solver before create_model",
        _minimal(('    oracle_solver.create_model', '    oracle_solver.flag = 1\n    oracle_solver.create_model')),
        "before create_model names",
    ),
    ("a literal query", _minimal(("execute(sql)", 'execute("Q")')), "DeciDB's query is not a string name"),
    ("a data query that is no string", _minimal(('execute("D")', 'execute(str("D"))')), "its data_sql is not a string"),
    ("a label that is a name", _minimal(('create_model("a")', "create_model(sql)")), "its label is not a string"),
    (
        "an unread string",
        _minimal(('    sql = "Q"\n', '    sql = "Q"\n    other = "O"\n')),
        "assigns other, which neither",
    ),
    ("coeff_fn by name", _minimal(('coeff_fn=lambda row: {"x": 1.0}', "coeff_fn=dict")), "coeff_fn is not a lambda"),
    ("the model reads a local", _minimal(('add_variable("x_0")', "add_variable(sql)")), "its model reads sql, a local"),
    (
        "the model rebinds the rows",
        _minimal(('add_variable("x_0")\n', 'add_variable("x_0")\n    data = []\n')),
        "its model rebinds data",
    ),
    (
        "the model returns",
        _minimal(('add_variable("x_0")\n', 'add_variable("x_0")\n    if data:\n        return\n')),
        "its model leaves it",
    ),
    *(
        (
            f"the model has {what}",
            _minimal(('add_variable("x_0")\n', f'add_variable("x_0")\n    {line}\n')),
            "leaves it",
        )
        for what, line in (
            ("a yield", "yield"),
            ("a yield from", "yield from ()"),
            ("an await", "await data"),
            ("a global", "global G"),
            ("a nonlocal", "nonlocal G"),
        )
    ),
    (
        "an index line reads the rows",
        _minimal(("    compare_solutions(", "    k = decidb_rows\n    compare_solutions(")),
        "its index lines reads decidb_rows",
    ),
    ("the lambda reads a local", _minimal(('{"x": 1.0}', '{"x": len(data)}')), "its coeff_fn reads data"),
    (
        "an index line reads a function of the model",
        _minimal(
            ('add_variable("x_0")\n', 'add_variable("x_0")\n\n    def f():\n        return 1\n\n'),
            ("    compare_solutions(", "    k = f()\n    compare_solutions("),
        ),
        "its index lines reads f",
    ),
    (
        "an index line reads an async function of the model",
        _minimal(
            ('add_variable("x_0")\n', 'add_variable("x_0")\n\n    async def f():\n        return 1\n\n'),
            ("    compare_solutions(", "    k = f\n    compare_solutions("),
        ),
        "its index lines reads f",
    ),
    (
        "an index line reads a class of the model",
        _minimal(
            ('add_variable("x_0")\n', 'add_variable("x_0")\n\n    class K:\n        pass\n\n'),
            ("    compare_solutions(", "    k = K\n    compare_solutions("),
        ),
        "its index lines reads K",
    ),
    (
        "an f-string field with a conversion",
        _minimal(('    sql = "Q"\n', '    base = "B"\n    sql = f"{base!r}"\n')),
        "not `R, C = decidb_cli.execute",
    ),
    ("a query that is a number", _minimal(('sql = "Q"', "sql = 5")), "not `R, C = decidb_cli.execute"),
    (
        "a helper with a fourth fixture",
        _helper(("solver, *, label", "solver, extra, *, label")),
        "does not take three fixtures",
    ),
    (
        "a helper of seven steps",
        _helper(("    result = solver.solve()", "    rows = rows\n    result = solver.solve()")),
        "the engine's six steps",
    ),
    (
        "a helper that passes the model the rows first",
        _helper(("build(solver, data,", "build(data, solver,")),
        "not a call of the model",
    ),
    (
        "a helper that passes the model its label",
        _helper(("build(solver, data, cols, rows)", "build(solver, data, label)")),
        "not a call of the model",
    ),
    (
        "a helper with a fixed label",
        _helper(("create_model(label)", 'create_model("fixed")')),
        "each step's part as its own keyword",
    ),
    (
        "a helper call of other fixtures",
        _helper(("decidb_cli, duckdb_conn, oracle_solver, label", "decidb_cli, oracle_solver, duckdb_conn, label")),
        "is not the three fixtures",
    ),
    (
        "a statement before the helper call",
        _helper(("    _engine(\n", "    k = 1\n    _engine(\n")),
        "is not the three fixtures",
    ),
    ("a helper call without a keyword", _helper((", total=objective", "")), "each of the helper's keywords"),
    ("a model that is no nested function", _helper(("build=build", "build=print")), "its two nested functions"),
    (
        "an objective that is no nested function",
        _helper(("total=objective", "total=print")),
        "its two nested functions",
    ),
    ("one nested function for both", _helper(("build=build", "build=objective")), "its two nested functions"),
    (
        "a third nested function",
        _helper(("    def objective", "    def other():\n        pass\n\n    def objective")),
        "its two nested functions",
    ),
    (
        "a model of two parameters",
        _helper(("build(oracle, data, cols, rows)", "build(oracle, data)")),
        "does not take what the helper passes",
    ),
    (
        "a decorated model",
        _helper(("    def build", "    @staticmethod\n    def build")),
        "does not take what the helper passes",
    ),
    (
        "a model that reads cols",
        _helper(('add_variable("x_0")', "add_variable(cols[0])")),
        "reads cols, which the engine does not pass",
    ),
    (
        "an objective that reads a query",
        _helper(("return 1.0", "return len(decide_sql)")),
        "reads decide_sql, which the engine",
    ),
    ("a label passed as a name", _helper(('label="h"', "label=data_sql")), "its label is not a string"),
]

#: (label, files under ROOT, the FILE arguments, a text stderr holds): each run stops with exit 2 and writes nothing.
_REFUSED = [
    (
        "a name an import binds",
        {"suites/pkg/test_a.py": _minimal(("import pytest\n", "import pytest\nimport os as _model_a\n"))},
        "already binds _model_a",
    ),
    (
        "a table keyed by a name",
        {"suites/pkg/test_a.py": _minimal(), "suites/pkg/test_a_strict.py": 'DEFECTS = {}\nUNJUDGED = {KEY: "r"}\n'},
        "cannot read its table",
    ),
    ("a file that does not parse", {"suites/pkg/test_a.py": "def (\n"}, "does not parse"),
    ("a test defined twice", {"suites/pkg/test_a.py": _MIN_HEAD + _MIN + "\n\n" + _MIN}, "defines test_a twice"),
    (
        "a CASES table without the test",
        {"suites/pkg/test_a.py": _minimal() + "\n\nCASES = []\n"},
        "has a CASES table without test_a",
    ),
    (
        "a bound name",
        {"suites/pkg/test_a.py": _minimal() + "\n\ndef _model_a():\n    pass\n"},
        "already binds _model_a",
    ),
    (
        "run bound otherwise",
        {"suites/pkg/test_a.py": _minimal(("import pytest\n", "import pytest\nfrom elsewhere import run\n"))},
        "binds run, which the block imports",
    ),
    ("no newline at the end", {"suites/pkg/test_a.py": _minimal().rstrip("\n")}, "does not end with a newline"),
    ("a file outside suites/", {"other/test_a.py": _minimal()}, "not a Python file under suites/"),
    (
        "a comprehension that names the test",
        {
            "suites/pkg/test_a.py": _minimal(),
            "suites/pkg/test_a_strict.py": 'DEFECTS = {}\nUNJUDGED = {n: "r" for n in ("test_a",)}\n',
        },
        "is not a dict literal",
    ),
    (
        "a table that cannot be read",
        {
            "suites/pkg/test_a.py": _minimal(),
            "suites/pkg/test_a_strict.py": 'DEFECTS = {}\nUNJUDGED = {n: "r" for n in NAMES}\n',
        },
        "cannot read its table",
    ),
]


def _repository(files: dict[str, str]) -> tempfile.TemporaryDirectory:
    folder = tempfile.TemporaryDirectory()
    root = Path(folder.name).resolve()
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    kit.git(root, "init", "-q")
    kit.git(root, "add", "-A")
    kit.git(root, "commit", "-q", "-m", "probe")
    return folder


def _run(root: str, *argv: str) -> tuple[int, str, str]:
    return kit.captured(main, [root, *argv])


def _kept_problem(text: str, needle: str) -> str | None:
    with _repository({"suites/pkg/test_a.py": text}) as root:
        status, out, err = _run(root, "suites/pkg/test_a.py")
    ok = status == 0 and "kept test_a: " in out and needle in out and "(already in CASES)" not in out
    return None if ok else f"exit {status}:\n{out}{err}"


def _refused_problem(files: dict[str, str], needle: str) -> str | None:
    with _repository(files) as root:
        status, out, err = _run(root, next(iter(files)))
        unchanged = all((Path(root) / n).read_text(encoding="utf-8") == t for n, t in files.items())
    return None if status == 2 and needle in err and unchanged else f"exit {status}:\n{out}{err}"


#: What the dry run of the file of every shape prints, among its lines.
_EVERY_SHAPE_DRY_RUN = (
    "kept test_kept: its parameters",
    "+CASES = [",
    "suites/pkg/test_a.py: 3 cases; suites/pkg/test_a_strict.py gains entries\n",
)


def _every_shape_problem() -> str | None:
    """A file of every shape: the dry run's diff, the write, the map, and a second run with nothing to change."""
    files = {"suites/pkg/test_a.py": _EVERY_SHAPE, "suites/pkg/test_a_strict.py": _EVERY_SHAPE_TWIN}
    marks = {f"suites/pkg/test_a.py::test_{n}": {"marks": [n]} for n in ("first", "second", "third")}
    with _repository(files) as root, tempfile.TemporaryDirectory() as out_dir:
        status, out, err = _run(root, "suites/pkg/test_a.py")
        if status != 1 or not all(text in out for text in _EVERY_SHAPE_DRY_RUN):
            return f"dry run: exit {status}:\n{out}{err}"
        (Path(out_dir) / "marks.json").write_text(json.dumps({"tests": marks}))
        map_args = ("--map", f"{out_dir}/map.json", "--marks", f"{out_dir}/marks.json", "--start", "abc")
        status, out, err = _run(root, "suites/pkg/test_a.py", "--write", *map_args)
        written = [(Path(root) / name).read_text(encoding="utf-8") for name in files]
        if status != 0 or written != [_EVERY_SHAPE_AFTER, _EVERY_SHAPE_TWIN_AFTER] or "+CASES" in out:
            return f"--write: exit {status}:\n{err}" + "".join(written)
        return _map_problem(json.loads((Path(out_dir) / "map.json").read_text())) or _second_run_problem(root)


def _second_run_problem(root: str) -> str | None:
    """A file whose table holds each converted test: nothing to change, and its test_case is no test to convert."""
    status, out, err = _run(root, "suites/pkg/test_a.py")
    ok = status == 0 and "(already in CASES)" in out and "kept test_case" not in out
    return None if ok else f"a second run: exit {status}:\n{out}{err}"


def _map_problem(found: dict) -> str | None:
    twin = "suites/pkg/test_a_strict.py"
    first = {
        "file": "suites/pkg/test_a.py",
        "old": "test_first",
        "old_id": "suites/pkg/test_a.py::test_first",
        "case_id": "suites/pkg/test_a.py::test_case[test_first]",
        "old_twin_id": f"{twin}::test_first",
        "case_twin_id": f"{twin}::test_case[test_first]",
        "label": "first",
        "decisions": ["x"],
        "restate": "coeff_lines",
        "marks": ["first"],
    }
    shapes = [(c["old"], c["old_twin_id"], c["restate"], c["decisions"]) for c in found["cases"]]
    expected = [
        ("test_first", f"{twin}::test_first", "coeff_lines", ["x"]),
        ("test_second", f"{twin}::test_second", "coeff", ["y"]),
        ("test_third", None, "total", ["x", "w"]),
    ]
    if found["start"] != "abc" or found["cases"][0] != first or shapes != expected:
        return f"the map: {found}"
    return None if found["kept"] == ["suites/pkg/test_a.py::test_kept"] else f"the map's kept: {found['kept']}"


def _pytest_import_problem() -> str | None:
    """A file without ``import pytest`` gains it; a twin table that names no converted test stays; no twin module
    leaves the case without a twin in the map."""
    text = _minimal(("import pytest\n", ""))
    twin = 'DEFECTS = {}\nUNJUDGED = {n: "r" for n in ("test_z",)}\n'
    imported = (
        "import pytest\nfrom testkit.cases.case import RawCase\nfrom testkit.cases.engine import run as other_run\n"
    )
    other = _minimal(("import pytest\n", imported))
    files = {"suites/pkg/test_a.py": text, "suites/pkg/test_a_strict.py": twin, "suites/pkg/test_b.py": other}
    with _repository(files) as root:
        status, out, err = _run(root, "suites/pkg/test_a.py", "suites/pkg/test_b.py", "--write")
        new = [(Path(root) / name).read_text(encoding="utf-8") for name in files]
    imports = "from testkit.judge.answer import compare_solutions\nimport pytest\nfrom testkit.cases.case"
    if status != 0 or imports not in new[0] or new[1] != twin or new[2].count("import pytest") != 1:
        return f"exit {status}:\n{out}{err}" + "".join(new)
    once = new[2].count("import RawCase") == 1 and "from testkit.cases.engine import run\n" in new[2]
    return None if once else f"test_b.py takes its imports once:\n{new[2]}"


def _import_point_problem() -> str | None:
    """The imports go after the docstring when no import leads, and at the top without a docstring."""
    rest = "import pytest\nfrom testkit.judge.answer import compare_solutions\n\n\n" + _MIN
    files = {"suites/pkg/test_a.py": '"""Doc."""\nX = 1\n' + rest, "suites/pkg/test_b.py": "X=1\n" + rest}
    added = "from testkit.cases.case import RawCase\nfrom testkit.cases.engine import run\n"
    with _repository(files) as root:
        status, out, err = _run(root, *files, "--write")
        new = [(Path(root) / name).read_text(encoding="utf-8") for name in files]
    ok = status == 0 and new[0].startswith(f'"""Doc."""\n{added}X = 1\n') and new[1].startswith(f"{added}X=1\n")
    return None if ok else f"exit {status}:\n{out}{err}" + "".join(new)


def _nothing_converted_problem() -> str | None:
    """A file with no test to convert: its test_case without a table is a test like any other, and its twin module's
    tables are not read."""
    files = {
        "suites/pkg/test_a.py": _MIN_HEAD + "def test_case(decidb_cli):\n    pass\n",
        "suites/pkg/test_a_strict.py": 'DEFECTS = {}\nUNJUDGED = {n: "r" for n in NAMES}\n',
    }
    with _repository(files) as root:
        status, out, err = _run(root, "suites/pkg/test_a.py")
    ok = status == 0 and "kept test_case: its parameters" in out and "Nothing to change." in out
    return None if ok else f"exit {status}:\n{out}{err}"


#: A model whose nested scopes await, yield and declare a global: each stays inside its scope.
_NESTED_SCOPES = '''add_variable("x_0")

    async def wait():
        await data

    pull = lambda: (yield)

    class Holder:
        global G
'''


def _nested_scopes_problem() -> str | None:
    """A model's nested async function, lambda and class keep what happens inside them: the test converts."""
    with _repository({"suites/pkg/test_a.py": _minimal(('add_variable("x_0")\n', _NESTED_SCOPES))}) as root:
        status, out, err = _run(root, "suites/pkg/test_a.py")
    return None if status == 1 and "suites/pkg/test_a.py: 1 cases\n" in out else f"exit {status}:\n{out}{err}"


def _path_problem() -> str | None:
    """A FILE that is not a Python file, or not a file, stops the run."""
    found = []
    with _repository({"suites/pkg/test_a.py": _minimal(), "suites/pkg/notes.txt": "notes\n"}) as root:
        for name in ("suites/pkg/notes.txt", "suites/pkg/test_none.py"):
            status, _, err = _run(root, name)
            found += [] if status == 2 and "not a Python file under suites/" in err else [f"{name}: exit {status}"]
    return "; ".join(found) or None


def _map_without_twin_problem() -> str | None:
    """With no twin module, the map gives the case no twin; a mark --marks lacks stops the run."""
    with _repository({"suites/pkg/test_a.py": _minimal()}) as root, tempfile.TemporaryDirectory() as out_dir:
        marks = Path(out_dir) / "marks.json"
        marks.write_text(json.dumps({"tests": {"suites/pkg/test_a.py::test_a": {"marks": []}}}))
        argv = ("suites/pkg/test_a.py", "--map", f"{out_dir}/map.json", "--marks", str(marks), "--start", "s")
        status, out, err = _run(root, *argv)
        found = json.loads((Path(out_dir) / "map.json").read_text())["cases"][0] if status == 1 else {}
        marks.write_text(json.dumps({"tests": {}}))
        missing = _run(root, *argv)
    no_twin = found.get("old") == "test_a" and found.get("old_twin_id") is None and found.get("case_twin_id") is None
    if status != 1 or not no_twin or "suites/pkg/test_a.py: 1 cases\n" not in out:
        return f"exit {status}: {found}\n{out}{err}"
    return None if missing[0] == 2 and "--marks has no entry" in missing[2] else f"a missing mark: {missing}"


def _dirty_problem() -> str | None:
    with _repository({"suites/pkg/test_a.py": _minimal()}) as root:
        (Path(root) / "notes.txt").write_text("untracked\n")
        status, _, err = _run(root, "suites/pkg/test_a.py", "--write")
        unchanged = (Path(root) / "suites/pkg/test_a.py").read_text() == _minimal()
    return None if status == 2 and "staged or committed" in err and unchanged else f"exit {status}: {err}"


def _command_line_problem() -> str | None:
    found = []
    for argv in (["--self-test", "."], ["--self-test", "--write"], ["."], [".", "f.py", "--map", "m.json"]):
        try:
            kit.captured(main, argv)
            found.append(f"{argv} ran")
        except SystemExit as stop:
            found += [] if stop.code == 2 else [f"{argv} exited {stop.code}"]
    return "; ".join(found) or None


def _refusal_of(call) -> str:
    try:
        call()
    except Refusal as refusal:
        return str(refusal)
    return "no refusal"


def _doctored_problems() -> str | None:
    """Each self-check stops a doctored input: a moved body, a constant, a field, the marks, the table and test_case,
    the module's nodes, a second plan, the twin module's tables, and Black's verdict."""
    file = File.read("suites/pkg/test_a.py", _EVERY_SHAPE)
    rows = plan_text(file.name, file.text)[1]
    block = black.format_str(block_text(rows, file), mode=kit.BLACK_MODE)
    doctored = {
        "a moved body": block.replace("2.0 * value", "3.0 * value"),
        "a constant": block.replace('_FIRST_BASE = "SELECT 1', '_FIRST_BASE = "SELECT 2'),
        "a field": block.replace('label="second"', 'label="2nd"'),
        "another id": block.replace('        "test_second",\n', '        "test_2",\n'),
        "the marks": block.replace("marks=[pytest.mark.smoke, ", "marks=["),
        "no pytest.param": block.replace("    pytest.param(\n", "    tuple(\n", 1),
        "another class": block.replace('    RawCase(\n        "test_second"', '    Case(\n        "test_second"'),
        "a row less": block[: block.index("    # Through")] + block[block.index("\n]\n") + 1 :],
        "test_case": block.replace("    run(case, decidb_cli, duckdb_conn, oracle_solver)", "    run(case)"),
    }
    found = [
        label for label, text in doctored.items() if "self-check" not in _refusal_of(lambda: check_block(text, rows))
    ]
    with mock.patch(f"{__name__}.imports_needed", lambda file: ["import pytest; import os"]):
        found += [] if "its old nodes" in _refusal_of(lambda: edited(file, rows)) else ["the module's nodes"]
    with mock.patch.object(kit, "is_black_clean", side_effect=[True, False]):
        found += [] if "is not" in _refusal_of(lambda: edited(file, rows)) else ["Black's verdict"]
    with _repository({"suites/pkg/test_a.py": _EVERY_SHAPE}) as root, mock.patch(f"{__name__}.row_id", lambda e: []):
        refusal = _refusal_of(lambda: plan_file(Path(root), "suites/pkg/test_a.py"))
        found += [] if "has a CASES table without test_first" in refusal else ["a second plan"]
    twin = File.read("t.py", _EVERY_SHAPE_TWIN)
    wrong = {"DEFECTS": {"suites/pkg/test_a_strict.py::test_case[test_first]": dump(ast.Constant(1))}}
    found += [] if "self-check" in _refusal_of(lambda: check_twin(twin, twin, wrong)) else ["the twin's tables"]
    other = File.read("t.py", _EVERY_SHAPE_TWIN.replace("test_a as _module", "test_b as _module"))
    found += [] if "self-check" in _refusal_of(lambda: check_twin(twin, other, {})) else ["the twin's other nodes"]
    return "; ".join(f"no stop for {label}" for label in found) or None


def self_test() -> int:
    checks = [(f"kept: {label}", (lambda t=text, n=needle: _kept_problem(t, n))) for label, text, needle in _KEPT]
    checks += [
        (f"refused: {label}", (lambda f=files, n=needle: _refused_problem(f, n))) for label, files, needle in _REFUSED
    ]
    checks += [
        ("a file of every shape: diff, write, twin entries, map, second run", _every_shape_problem),
        ("imports, a table that names no converted test, two files", _pytest_import_problem),
        ("the map without a twin module, and a missing mark", _map_without_twin_problem),
        ("where the imports go", _import_point_problem),
        ("a file with nothing to convert", _nothing_converted_problem),
        ("a model's nested scopes", _nested_scopes_problem),
        ("a FILE that is no Python file under suites/", _path_problem),
        ("--write refuses an untracked file", _dirty_problem),
        ("the command line's refused combinations", _command_line_problem),
        ("the self-checks stop doctored inputs", _doctored_problems),
    ]
    failed = 0
    for label, check in checks:
        problem = check()
        failed += problem is not None
        print(f"ok    {label}" if problem is None else f"FAIL  {label}: {problem}")
    print(f"self-test: {'ok' if not failed else 'FAIL'} ({len(checks)} checks, {failed} failed)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
