"""Give a test the CLI its parametrization names, instead of fetching that CLI by name.

A test that runs on several CLI fixtures names them in a parametrize mark and fetches the one its case holds::

    @pytest.mark.parametrize("cli_fixture", ["decidb_cli_highs", "decidb_cli_gurobi"])
    def test_t(request, cli_fixture):
        cli = request.getfixturevalue(cli_fixture)

The fixture ``mode_cli`` (test/decide/conftest.py) is that fetch, taken indirectly: it returns
``request.getfixturevalue(request.param)``. So the mark's name becomes ``mode_cli`` with ``indirect=["mode_cli"]``,
the test's parameter becomes ``mode_cli``, each fetch becomes ``mode_cli``, and ``request`` leaves the signature when
nothing else reads it::

    @pytest.mark.parametrize("mode_cli", ["decidb_cli_highs", "decidb_cli_gurobi"], indirect=["mode_cli"])
    def test_t(mode_cli):
        cli = mode_cli

The test gets the same object, with the same skip when Gurobi is missing, and keeps its ids and their order: pytest
makes an id from the value whether the parameter is direct or indirect, and the parameter of a function-scoped fixture
is function-scoped, as a direct one is, so pytest does not reorder the tests.

In each Python file under ROOT/suites (hidden folders and ``__pycache__`` skipped), a function is rewritten when:

- each ``getfixturevalue`` call in it is ``request.getfixturevalue(P)``, with ``request`` and ``P`` among its
  parameters, and the same ``P`` in every call;
- one parametrize mark among its decorators names ``P``: ``@pytest.mark.parametrize(...)`` (pytest under any name its
  imports give it, or ``mark`` imported from it), or a name the module binds once to such a call, such as
  ``BOTH_SOLVERS``, its names written as a string or a list or tuple of strings, with no ``indirect`` and no unpacked
  argument;
- it reads ``P`` nowhere else and holds no name ``mode_cli``;
- a shared mark is the decorator of such functions only, all fetching the same ``P``, and is used nowhere else.

``request`` leaves with its comma, and nothing else may stand beside it (a default or a comment stops the run). Any
other ``getfixturevalue`` call stops the run (exit 2) with its file and line, for a person to convert: a fetch of
something that is not a parameter (a string, an f-string, an attribute, a loop variable), a parameter no mark of the
function names (a helper such as ``_cli(request, fixture)``), a function that reads ``P`` besides fetching it, or a
shared mark another function uses. A module that imports a shared mark from another is outside what one file's plan
sees; the collection of the tests after a run shows it.

Usage, with the test environment's Python (it provides Black), from the repository root::

    test/decide/.venv/bin/python3 -B test/decide/tools/migrate/p4_mode_cli.py test/decide            # dry run
    test/decide/.venv/bin/python3 -B test/decide/tools/migrate/p4_mode_cli.py test/decide --write    # apply it
    test/decide/.venv/bin/python3 -B test/decide/tools/migrate/p4_mode_cli.py --self-test            # the probes

The run, its checks, its exit status and the self-test are those of ``codemod_kit.py``.
"""

from __future__ import annotations

import ast
import re
import sys
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import codemod_kit as kit

#: The fixture that takes a CLI fixture's name indirectly (test/decide/conftest.py).
MODE_CLI = "mode_cli"
#: What the codemod adds to each mark it rewrites, after its last argument.
INDIRECT = f', indirect=["{MODE_CLI}"]'.encode()
#: What may stand between two parameters, so that one leaves with its comma and nothing else.
SEPARATOR = re.compile(rb"\s*,\s*")
#: What may follow a last parameter that leaves: a trailing comma, then the closing bracket.
CLOSING = re.compile(rb"\s*,?\s*\)")

Function = ast.FunctionDef | ast.AsyncFunctionDef
Problem = tuple[int, str]


@dataclass(frozen=True, slots=True, kw_only=True)
class Test:
    """A function the codemod rewrites: the parameter ``name`` it fetches, its ``fetches``, the ``mark`` that names it
    (``shared`` is the module name bound to it, None for a decorator call), and the ``request`` parameter that leaves
    with the edit ``removal`` (both None when ``request`` stays)."""

    function: Function
    name: str
    fetches: tuple[ast.Call, ...]
    mark: ast.Call
    shared: str | None
    request: ast.arg | None
    removal: kit.Edit | None


def parametrize_spellings(tree: ast.Module) -> frozenset[str]:
    """The dotted names this module's imports give ``pytest.mark.parametrize``."""
    return frozenset(spelling for node in tree.body for spelling in import_spellings(node))


def import_spellings(node: ast.stmt) -> list[str]:
    """The dotted names one statement gives ``pytest.mark.parametrize``: ``<pytest>.mark.parametrize`` for pytest
    imported under any name, ``<mark>.parametrize`` for ``mark`` imported from it."""
    if isinstance(node, ast.Import):
        return [f"{bound_name(alias)}.mark.parametrize" for alias in node.names if alias.name == "pytest"]
    if isinstance(node, ast.ImportFrom) and node.module == "pytest" and node.level == 0:
        return [f"{bound_name(alias)}.parametrize" for alias in node.names if alias.name == "mark"]
    return []


def bound_name(alias: ast.alias) -> str:
    """The name an import binds for ``alias``."""
    return alias.asname or alias.name


def argnames_node(mark: ast.Call) -> ast.expr | None:
    """The node that holds a parametrize mark's names: its first argument, or ``argnames=``."""
    if mark.args:
        return mark.args[0]
    return next((keyword.value for keyword in mark.keywords if keyword.arg == "argnames"), None)


def names_in(node: ast.expr | None) -> list[str]:
    """The names a parametrize mark's names node holds, read as pytest reads a string; none when it is not a string or
    a list or tuple of strings."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [name.strip() for name in node.value.split(",") if name.strip()]
    if isinstance(node, (ast.List, ast.Tuple)) and all(is_string(element) for element in node.elts):
        return [element.value for element in node.elts]
    return []


def is_string(node: ast.AST) -> bool:
    """Whether ``node`` is a string literal."""
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def is_fetch(node: ast.AST) -> bool:
    """Whether ``node`` is a call of ``getfixturevalue``."""
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "getfixturevalue"


def word(name: str) -> str:
    """A pattern of ``name`` as a whole word."""
    return rf"(?<!\w){re.escape(name)}(?!\w)"


class FetchReplacer(ast.NodeTransformer):
    """Puts the name ``mode_cli`` where each of the given calls stands."""

    def __init__(self, fetches: set[int]) -> None:
        self.fetches = fetches

    def visit_Call(self, node: ast.Call) -> ast.AST:
        if id(node) in self.fetches:
            return ast.Name(id=MODE_CLI, ctx=ast.Load())
        return self.generic_visit(node)


class Planner:
    """The plan of one file: the functions that take ``mode_cli``, or the problems that stop the run."""

    def __init__(self, data: bytes) -> None:
        self.source = kit.Source(data)
        self.tree = ast.parse(data)
        self.parents = {child: node for node in ast.walk(self.tree) for child in ast.iter_child_nodes(node)}
        self.spellings = parametrize_spellings(self.tree)
        self.shared = self.shared_marks()
        self.problems: list[Problem] = []

    # The marks ----------------------------------------------------------------------------------------------

    def is_parametrize(self, node: ast.AST) -> bool:
        """Whether ``node`` is a call of ``pytest.mark.parametrize``, as the module spells it."""
        return isinstance(node, ast.Call) and ast.unparse(node.func) in self.spellings

    def shared_marks(self) -> dict[str, ast.Call]:
        """The names the module binds once, at its top level, to a parametrize call, with that call."""
        stores = Counter(
            node.id for node in ast.walk(self.tree) if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)
        )
        return {
            node.targets[0].id: node.value
            for node in self.tree.body
            if isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and stores[node.targets[0].id] == 1
            and self.is_parametrize(node.value)
        }

    def mark_of(self, function: Function, name: str) -> tuple[ast.Call, str | None] | None:
        """The parametrize mark among the function's decorators that names ``name``, with the module name it is bound
        to (None for a decorator call); None when no mark names it."""
        for decorator in function.decorator_list:
            if self.is_parametrize(decorator) and name in names_in(argnames_node(decorator)):
                return decorator, None
            shared = self.shared.get(decorator.id) if isinstance(decorator, ast.Name) else None
            if shared is not None and name in names_in(argnames_node(shared)):
                return shared, decorator.id
        return None

    def mark_problem(self, mark: ast.Call, name: str) -> Problem | None:
        """Why the mark cannot take ``mode_cli`` in place of ``name``, or None."""
        unpacked = any(isinstance(argument, ast.Starred) for argument in mark.args)
        if unpacked or any(keyword.arg in (None, "indirect") for keyword in mark.keywords):
            return mark.lineno, "the parametrize mark has indirect= or an unpacked argument; convert it by hand"
        if MODE_CLI in names_in(argnames_node(mark)) or self.renaming(mark, name) is None:
            return mark.lineno, f"the parametrize mark's names cannot take {MODE_CLI} in place of {name}"
        return None

    def renaming(self, mark: ast.Call, name: str) -> tuple[ast.Constant, kit.Edit] | None:
        """The string among the mark's names that holds ``name``, and the edit that renames it there; None when its
        source does not spell ``name`` exactly once. (A source whose one spelling is not the value's, through an
        escape, fails the self-check.)"""
        node = argnames_node(mark)
        target = node if isinstance(node, ast.Constant) else next(item for item in node.elts if item.value == name)
        start = self.source.start(target)
        spelled = list(re.finditer(word(name).encode(), self.source.data[start : self.source.end(target)]))
        if len(spelled) != 1:
            return None
        return target, (start + spelled[0].start(), start + spelled[0].end(), MODE_CLI.encode())

    # The functions ------------------------------------------------------------------------------------------

    def enclosing(self, node: ast.AST) -> Function | None:
        """The innermost function around ``node``."""
        while node in self.parents:
            node = self.parents[node]
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                return node
        return None

    def fetches(self) -> dict[Function, list[ast.Call]]:
        """Every ``getfixturevalue`` call, by the function it stands in; one outside a function is a problem."""
        found: dict[Function, list[ast.Call]] = {}
        for node in ast.walk(self.tree):
            function = self.enclosing(node) if is_fetch(node) else None
            if function is not None:
                found.setdefault(function, []).append(node)
            elif is_fetch(node):
                self.problems.append((node.lineno, "getfixturevalue is called outside a function; convert it by hand"))
        return found

    def fetch_problem(self, function: Function, fetches: list[ast.Call]) -> Problem | None:
        """Why the function's fetches are not all ``request.getfixturevalue(P)`` of one parameter ``P``, or None."""
        parameters = {argument.arg for argument in function.args.args}
        problem = next((found for fetch in fetches if (found := self.call_problem(function, fetch, parameters))), None)
        names = sorted({fetch.args[0].id for fetch in fetches}) if problem is None else []
        if len(names) > 1:
            return function.lineno, f"{function.name} fetches {' and '.join(names)}; one parameter can be {MODE_CLI}"
        return problem

    def call_problem(self, function: Function, fetch: ast.Call, parameters: set[str]) -> Problem | None:
        """Why one fetch is not ``request.getfixturevalue(P)`` of a parameter ``P`` of the function, or None."""
        receiver = fetch.func.value
        if not (isinstance(receiver, ast.Name) and receiver.id == "request" and "request" in parameters):
            text = self.source.text(receiver)
            return fetch.lineno, f"{function.name} calls getfixturevalue on {text}, not on its request parameter"
        argument = fetch.args[0] if len(fetch.args) == 1 and not fetch.keywords else fetch
        if not (isinstance(argument, ast.Name) and argument.id in parameters):
            text = self.source.text(argument)
            return fetch.lineno, f"{function.name} fetches {text}, which is not one of its parameters"
        return None

    def name_problem(self, function: Function, name: str, fetches: list[ast.Call]) -> Problem | None:
        """Why ``name`` cannot become ``mode_cli`` in the function: it is read besides its fetches, or ``mode_cli`` is
        taken; or None."""
        own = next(argument for argument in function.args.args if argument.arg == name)
        fetched = {id(fetch.args[0]) for fetch in fetches}
        for node, spelled in spelled_names(function):
            if spelled == name and node is not own and id(node) not in fetched:
                return node.lineno, f"{function.name} reads {name} besides fetching it; convert it by hand"
            if spelled == MODE_CLI:
                return node.lineno, f"{function.name} already holds a name {MODE_CLI}"
        return None

    def request_of(self, function: Function, fetches: list[ast.Call]) -> tuple[ast.arg | None, kit.Edit | None]:
        """The ``request`` parameter that leaves the signature, and the edit that takes it out with its comma; both
        None when the function reads ``request`` besides its fetches."""
        receivers = {id(fetch.func.value) for fetch in fetches}
        if any(spelled == "request" and id(node) not in receivers for node, spelled in read_names(function)):
            return None, None
        request = next(argument for argument in function.args.args if argument.arg == "request")
        return request, self.removal(function, request)

    def removal(self, function: Function, request: ast.arg) -> kit.Edit | None:
        """The edit that takes ``request`` out of the signature with its comma; None when anything else stands beside
        it (a default, a comment)."""
        parameters, data, source = function.args.args, self.source.data, self.source
        index = parameters.index(request)
        if index + 1 < len(parameters):
            end = source.start(parameters[index + 1])
            return (source.start(request), end, b"") if SEPARATOR.fullmatch(data, source.end(request), end) else None
        start = source.end(parameters[index - 1])
        alone = SEPARATOR.fullmatch(data, start, source.start(request)) and CLOSING.match(data, source.end(request))
        return (start, source.end(request), b"") if alone else None

    def examine(self, function: Function, fetches: list[ast.Call]) -> Test | Problem:
        """The function as a ``Test`` the codemod rewrites, or the problem that stops the run."""
        problem = self.fetch_problem(function, fetches)
        if problem is not None:
            return problem
        name = fetches[0].args[0].id
        found = self.mark_of(function, name)
        if found is None:
            return function.lineno, f"no parametrize mark of {function.name} names {name}; convert it by hand"
        problem = self.name_problem(function, name, fetches) or self.mark_problem(found[0], name)
        if problem is not None:
            return problem
        request, removal = self.request_of(function, fetches)
        if request is not None and removal is None:
            return request.lineno, f"{function.name}'s request cannot leave its signature with its comma alone"
        return Test(
            function=function,
            name=name,
            fetches=tuple(fetches),
            mark=found[0],
            shared=found[1],
            request=request,
            removal=removal,
        )

    def shared_problems(self, tests: list[Test], fetching: set[Function]) -> Iterator[Problem]:
        """The uses of a shared mark the codemod cannot follow: one that is not a decorator, or the decorator of a
        function that does not fetch, or that fetches another parameter."""
        name_of = {test.shared: test.name for test in tests if test.shared is not None}
        takes = {test.function: test.name for test in tests}
        for node in ast.walk(self.tree):
            used = isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in name_of
            if used and not self.follows(node, name_of[node.id], takes, fetching):
                yield node.lineno, f"{node.id} is used where this codemod cannot follow it; convert its tests by hand"

    def follows(self, node: ast.Name, name: str, takes: dict[Function, str], fetching: set[Function]) -> bool:
        """Whether a use of a shared mark that names ``name`` is the decorator of a function that fetches and, when
        the codemod rewrites that function, takes ``mode_cli`` for ``name``."""
        function = self.parents.get(node)
        return function in fetching and node in function.decorator_list and takes.get(function, name) == name

    # The plan -----------------------------------------------------------------------------------------------

    def tests(self) -> list[Test]:
        """The functions the codemod rewrites, in the file's order; the problems stop the run."""
        tests: list[Test] = []
        fetches = self.fetches()
        for function, calls in fetches.items():
            found = self.examine(function, calls)
            if isinstance(found, Test):
                tests.append(found)
            else:
                self.problems.append(found)
        self.problems.extend(self.shared_problems(tests, set(fetches)))
        return sorted(tests, key=lambda test: test.function.lineno)

    def planned(self, tests: list[Test]) -> kit.Plan:
        """The edits, the expected tree and the summary of the rewrite of ``tests``."""
        marks = {id(test.mark): test for test in tests}
        edits = [edit for test in tests for edit in self.test_edits(test)]
        edits += [edit for test in marks.values() for edit in self.mark_edits(test)]
        changes = [(test.function.lineno, describe(test)) for test in tests]
        changes += [(test.mark.lineno, shared(test)) for test in marks.values() if test.shared is not None]
        self.rewrite_tree(tests, list(marks.values()))
        return kit.Plan(edits=tuple(edits), expected=self.tree, changes=tuple(sorted(changes)))

    def test_edits(self, test: Test) -> list[kit.Edit]:
        """The function's edits: its parameter renamed, each fetch replaced, ``request`` out of its signature."""
        own = next(argument for argument in test.function.args.args if argument.arg == test.name)
        start = self.source.start(own)
        edits = [(start, start + len(test.name), MODE_CLI.encode())]
        edits += [(self.source.start(fetch), self.source.end(fetch), MODE_CLI.encode()) for fetch in test.fetches]
        return edits + ([test.removal] if test.removal is not None else [])

    def mark_edits(self, test: Test) -> list[kit.Edit]:
        """The mark's edits: the name renamed among its names, and ``indirect`` after its last argument."""
        _, rename = self.renaming(test.mark, test.name)
        last = self.source.end(max([*test.mark.args, *test.mark.keywords], key=self.source.end))
        return [rename, (last, last, INDIRECT)]

    def rewrite_tree(self, tests: list[Test], marks: list[Test]) -> None:
        """The rule applied to ``self.tree`` itself, node by node: the tree the edited file must parse to."""
        for test in marks:
            target, _ = self.renaming(test.mark, test.name)
            target.value = re.sub(word(test.name), MODE_CLI, target.value)
            indirect = ast.List(elts=[ast.Constant(value=MODE_CLI)], ctx=ast.Load())
            test.mark.keywords.append(ast.keyword(arg="indirect", value=indirect))
        for test in tests:
            parameters = test.function.args.args
            next(argument for argument in parameters if argument.arg == test.name).arg = MODE_CLI
            parameters[:] = [argument for argument in parameters if argument is not test.request]
        FetchReplacer({id(fetch) for test in tests for fetch in test.fetches}).visit(self.tree)


def spelled_names(function: Function) -> Iterator[tuple[ast.AST, str]]:
    """Every name the function reads or binds, a parameter of it or of a function inside it included, with its
    node."""
    for node in ast.walk(function):
        if isinstance(node, ast.Name):
            yield node, node.id
        elif isinstance(node, ast.arg):
            yield node, node.arg


def read_names(function: Function) -> Iterator[tuple[ast.AST, str]]:
    """Every name the function's body reads, with its node."""
    return ((node, node.id) for node in ast.walk(function) if isinstance(node, ast.Name))


def describe(test: Test) -> str:
    """The summary line of a rewritten function."""
    fetches = f"{len(test.fetches)} fetch{'es' if len(test.fetches) > 1 else ''}"
    request = ", request leaves" if test.request is not None else ", request stays"
    mark = f" (mark {test.shared})" if test.shared is not None else ""
    return f"{test.function.name}: {test.name} becomes {MODE_CLI}{mark}, {fetches}{request}"


def shared(test: Test) -> str:
    """The summary line of a rewritten shared mark."""
    return f"{test.shared}: {test.name} becomes {MODE_CLI}, indirect"


def plan(data: bytes) -> kit.Plan:
    """The rule on one file's bytes (see the module's docstring)."""
    planner = Planner(data)
    tests = planner.tests()
    if planner.problems:
        return kit.Plan(problems=tuple(sorted(planner.problems)))
    return planner.planned(tests) if tests else kit.Plan()


SAMPLE = (
    'import pytest\n\n\n@pytest.mark.parametrize("cli_fixture", ["decidb_cli"])\n'
    "def test_g(request, cli_fixture):\n    assert request.getfixturevalue(cli_fixture)\n",
    'import pytest\n\n\n@pytest.mark.parametrize("mode_cli", ["decidb_cli"], indirect=["mode_cli"])\n'
    "def test_g(mode_cli):\n    assert mode_cli\n",
)

CODEMOD = kit.Codemod(name="p4_mode_cli", plan=plan, script=Path(__file__).resolve(), doc=__doc__, sample=SAMPLE)

if __name__ == "__main__":
    sys.exit(kit.main(CODEMOD))
