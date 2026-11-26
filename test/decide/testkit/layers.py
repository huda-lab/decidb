"""The test kit's import contract, and its check: ``python -m testkit.layers``, run from ``test/decide``.

The kit has four layers and a plugin package, each a package of ``testkit``; ``LAYERS`` says which may use which:

  harness   start DeciDB and read what it printed; knows nothing of oracles or pytest
  oracle    say what the right answer is; knows nothing of DeciDB's process
  judge     compare an observation with an expectation; may use the harness and the oracle
  cases     state a problem as data; may use the three layers below it
  plugins   the pytest plugins; may use every package of the kit

``testkit/__init__.py`` and this module are the meta layer, which uses the standard library only. The check parses every
module under ``testkit/`` with ``ast`` and imports none of them, as import-linter does. So it sees an import only as a
statement, and ``sys.path`` and ``sys.modules`` only in the forms the sys rule names; it takes an import inside a
function to run when the function is called. It checks six rules (``Rule``) and nothing else:

  layer        each import, a relative one resolved first, reaches a layer its module's layer may use
  third-party  a module outside the standard library and the kit is pytest, _pytest or xdist, imported in plugins/,
               or gurobipy, imported inside a function of oracle/solvers/
  old path     no import of the suite's old paths (``_OLD_PATHS``), whose forwarders import the kit back
  sys          no attribute ``path`` or ``modules``, read or written, of the name ``sys`` or of a name ``import sys as``
               binds, and no ``from sys import`` of either or of ``*``: only the forwarders, outside the kit, touch the
               import system
  init         a package ``__init__`` imports nothing, so importing one module of a package runs no other module
  cycle        module-level imports form no cycle: no strongly connected component of more than one module (Tarjan's
               algorithm). An import inside a function body runs at the call, so it is no edge

A ``from __future__ import`` is a directive to the compiler rather than a dependency, so no rule counts it.
"""

from __future__ import annotations

import ast
import importlib.util
import sys
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType
from typing import Final

#: The layer of ``testkit/__init__.py``, of this module and of any module outside the packages ``LAYERS`` names.
_META: Final = "meta"

#: Each layer, named by the package of ``testkit`` that holds it, and the layers its modules may import.
LAYERS: Final[Mapping[str, frozenset[str]]] = MappingProxyType(
    {
        "harness": frozenset({"harness"}),
        "oracle": frozenset({"oracle"}),
        "judge": frozenset({"harness", "oracle", "judge"}),
        "cases": frozenset({"harness", "oracle", "judge", "cases"}),
        "plugins": frozenset({"harness", "oracle", "judge", "cases", "plugins"}),
        _META: frozenset(),
    }
)

#: Each third-party module the kit may import: the package of ``testkit`` whose modules may import it, and whether they
#: may do so only inside a function, so that the kit imports where the module is not installed.
_THIRD_PARTY: Final[Mapping[str, tuple[str, bool]]] = MappingProxyType(
    {
        "pytest": ("plugins", False),
        "_pytest": ("plugins", False),
        "xdist": ("plugins", False),
        "gurobipy": ("oracle.solvers", True),
    }
)

#: The suite's old import paths. Their forwarders import the kit, so an import of one from the kit could close a cycle.
_OLD_PATHS: Final = frozenset(
    {
        "decidb_cli",
        "solver",
        "comparison",
        "oracle_cache",
        "tests",
        "fuzz",
        "conftest",
        "suite_log",
        "coverage_plugin",
        "coverage_report",
        "performance",
    }
)

#: The attributes of ``sys`` that hold the import system's state.
_IMPORT_STATE: Final = frozenset({"path", "modules"})

#: The names by which a ``from sys import`` reads the import system's state: ``path``, ``modules``, and ``*``, which
#: binds both.
_STATE_IMPORTS: Final = _IMPORT_STATE | {"*"}


class Rule(StrEnum):
    """A rule of the import contract."""

    LAYER = "layer"
    THIRD_PARTY = "third-party"
    OLD_PATH = "old path"
    SYS = "sys"
    INIT = "init"
    CYCLE = "cycle"


@dataclass(frozen=True, slots=True, kw_only=True)
class Violation:
    """A statement that breaks a rule: where it stands, which rule it breaks, and what is wrong."""

    path: str
    line: int
    rule: Rule
    message: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.rule}: {self.message}"


@dataclass(frozen=True, slots=True, kw_only=True)
class _Module:
    name: str
    path: str
    is_package: bool
    tree: ast.Module


@dataclass(frozen=True, slots=True, kw_only=True)
class _Import:
    line: int
    target: str
    in_function: bool


def check(root: Path) -> list[Violation]:
    """Every statement that breaks the contract in the package at ``root``, a ``testkit`` folder, by file and line.

    A relative import that climbs out of the kit raises ``ImportError`` at its file and line, as importing it would.
    """
    modules = _parse(root)
    imports = {name: _imports_of(module, modules) for name, module in modules.items()}
    violations = [found for name, module in modules.items() for found in _module_violations(module, imports[name])]
    violations += _cycle_violations(modules, imports)
    return sorted(violations, key=lambda violation: (violation.path, violation.line))


def main() -> int:
    """Check the package this module belongs to: print each violation and return 1 if there is one, else 0."""
    root = Path(__file__).resolve().parent
    violations = check(root)
    for violation in violations:
        print(violation)
    print(f"{root.name}: {len(violations)} violations of the import contract")
    return 1 if violations else 0


def _parse(root: Path) -> dict[str, _Module]:
    """Every module under ``root``, parsed, by its dotted name."""
    modules = {}
    for path in sorted(root.rglob("*.py")):
        relative = path.relative_to(root.parent)
        parts = relative.with_suffix("").parts
        is_package = parts[-1] == "__init__"
        name = ".".join(parts[:-1] if is_package else parts)
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(relative))
        modules[name] = _Module(name=name, path=relative.as_posix(), is_package=is_package, tree=tree)
    return modules


def _imports_of(module: _Module, modules: Mapping[str, _Module]) -> list[_Import]:
    """What each import statement of ``module`` reads, with its line and whether a function body holds it."""
    found = []
    for node, in_function in _import_statements(module.tree, in_function=False):
        for target in _targets(node, module, modules):
            found.append(_Import(line=node.lineno, target=target, in_function=in_function))
    return found


def _import_statements(node: ast.AST, *, in_function: bool) -> Iterator[tuple[ast.Import | ast.ImportFrom, bool]]:
    """Every import statement under ``node``, and whether a function body holds it."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.Import, ast.ImportFrom)):
            yield child, in_function
        else:
            nested = in_function or isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
            yield from _import_statements(child, in_function=nested)


def _targets(node: ast.Import | ast.ImportFrom, module: _Module, modules: Mapping[str, _Module]) -> list[str]:
    """The absolute names of the modules an import statement reads.

    ``from X import n`` reads ``X.n`` when that is a module of the tree, and ``X`` otherwise. A ``from __future__
    import`` reads none.
    """
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if node.module == "__future__":
        return []
    base = _from_module(node, module)
    named = (f"{base}.{alias.name}" for alias in node.names)
    return list(dict.fromkeys(name if name in modules else base for name in named))


def _from_module(node: ast.ImportFrom, module: _Module) -> str:
    """The absolute name of the module ``from X import`` names, a relative ``X`` resolved from ``module``'s package."""
    package = module.name if module.is_package else module.name.rpartition(".")[0]
    try:
        return importlib.util.resolve_name("." * node.level + (node.module or ""), package)
    except ImportError as error:
        raise ImportError(f"{module.path}:{node.lineno}: {error}") from error


def _module_violations(module: _Module, imports: list[_Import]) -> Iterator[Violation]:
    """The statements of ``module`` that break a rule other than the cycle rule."""
    for found in imports:
        if module.is_package:
            yield _violation(module, found.line, Rule.INIT, f"a package __init__ imports {found.target}")
        broken = _broken_rule(module, found)
        if broken is not None:
            yield _violation(module, found.line, *broken)
    for line, name in _sys_state(module.tree):
        yield _violation(module, line, Rule.SYS, f"uses sys.{name}")


def _broken_rule(module: _Module, found: _Import) -> tuple[Rule, str] | None:
    """The rule an import breaks besides the init rule, and what is wrong; None when it keeps them."""
    kit = module.name.partition(".")[0]
    top = found.target.partition(".")[0]
    if top == kit:
        layer, used = _layer(module.name), _layer(found.target)
        if used in LAYERS[layer]:
            return None
        return Rule.LAYER, f"imports {found.target}, but {layer} may not use {used}"
    if top in _OLD_PATHS:
        return Rule.OLD_PATH, f"imports {found.target}, an old import path"
    if top in sys.stdlib_module_names:
        return None
    return _third_party(module, found, top)


def _third_party(module: _Module, found: _Import, top: str) -> tuple[Rule, str] | None:
    """What is wrong with an import of the third-party module ``top``; None when it may stand where it stands."""
    allowed = _THIRD_PARTY.get(top)
    if allowed is None:
        return Rule.THIRD_PARTY, f"imports {top}, a third-party module the kit does not use"
    package, in_function_only = allowed
    home = f"{module.name.partition('.')[0]}.{package}"
    if not module.name.startswith(f"{home}."):
        return Rule.THIRD_PARTY, f"imports {top} outside {home}"
    if in_function_only and not found.in_function:
        return Rule.THIRD_PARTY, f"imports {top} outside a function"
    return None


def _layer(name: str) -> str:
    """The layer of the module ``name``: the package of the kit that holds it, or the meta layer."""
    package = name.partition(".")[2].partition(".")[0]
    return package if package in LAYERS else _META


def _sys_state(tree: ast.Module) -> Iterator[tuple[int, str]]:
    """The line of each read or write of ``sys.path`` or ``sys.modules`` in ``tree``, and the attribute it reads.

    The rule bans an API, as flake8-tidy-imports' banned-api does: a ``from sys import`` of either or of ``*``, and an
    attribute ``path`` or ``modules`` of a name in ``_names_of_sys``.
    """
    names = _names_of_sys(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "sys":
            yield from ((node.lineno, alias.name) for alias in node.names if alias.name in _STATE_IMPORTS)
        elif isinstance(node, ast.Attribute) and node.attr in _IMPORT_STATE:
            if isinstance(node.value, ast.Name) and node.value.id in names:
                yield node.lineno, node.attr


def _names_of_sys(tree: ast.Module) -> set[str]:
    """``sys``, and every name an ``import sys as`` binds in ``tree``, in any scope.

    A banned-API check follows a name to the import that bound it. This one also counts the name ``sys`` bound in any
    other way, by an assignment, a parameter or an import from another module, since no module uses the name ``sys``
    for anything else.
    """
    return {"sys"} | {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
        if alias.name == "sys"
    }


def _cycle_violations(modules: Mapping[str, _Module], imports: Mapping[str, list[_Import]]) -> Iterator[Violation]:
    """One violation per cycle of module-level imports, at the first import of its first module that stays in it."""
    edges = {name: _edges(imports[name], modules) for name in modules}
    graph = {name: [edge.target for edge in out] for name, out in edges.items()}
    for component in _strongly_connected(graph):
        if len(component) > 1:
            first = min(component)
            line = next(edge.line for edge in edges[first] if edge.target in component)
            members = ", ".join(sorted(component))
            yield _violation(modules[first], line, Rule.CYCLE, f"module-level imports form a cycle: {members}")


def _edges(imports: list[_Import], modules: Mapping[str, _Module]) -> list[_Import]:
    """The imports that are edges of the import graph: those of a module of the tree, outside every function body."""
    return [found for found in imports if not found.in_function and found.target in modules]


def _strongly_connected(graph: Mapping[str, list[str]]) -> list[list[str]]:
    """The strongly connected components of ``graph``, by Tarjan's algorithm."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    components: list[list[str]] = []

    def visit(node: str) -> None:
        index[node] = low[node] = len(index)
        stack.append(node)
        for successor in graph[node]:
            if successor not in index:
                visit(successor)
                low[node] = min(low[node], low[successor])
            elif successor in stack:
                low[node] = min(low[node], index[successor])
        if low[node] == index[node]:
            start = stack.index(node)
            components.append(stack[start:])
            del stack[start:]

    for node in graph:
        if node not in index:
            visit(node)
    return components


def _violation(module: _Module, line: int, rule: Rule, message: str) -> Violation:
    return Violation(path=module.path, line=line, rule=rule, message=message)


if __name__ == "__main__":
    sys.exit(main())
