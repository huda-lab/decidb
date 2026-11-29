"""A twin runs a test again and judges its answers against the oracle's whole model.

A twin module, ``test_<name>_strict.py`` beside ``test_<name>.py`` (written by ``tools/migrate/p4_twins.py``), is::

    from suites.<package> import test_<name> as _module
    from testkit.plugins.twins import twins

    globals().update(twins(_module, defects={...}, unjudged={...}))

``twins(module, *, reaching=("compare_solutions",), defects={}, unjudged={})`` returns the twin module's namespace:

- every global of ``module`` but what pytest collects (its test functions and test classes) and the module's own
  dunder names, so its fixtures, the fixtures it imports (autouse ones among them), ``pytestmark`` and
  ``pytest_generate_tests`` come along;
- a twin of each test function that reaches a name of ``reaching`` through the module's own functions (a static
  closure over their syntax trees), unless it is marked ``large_scale`` or ``unjudged`` names it. A global of the
  module that is a case table's engine (``testkit/cases/engine.py``'s ``run``, by its ``__module__`` and
  ``__qualname__``) reaches ``compare_solutions``, the engine's last call, so a case table's ``test_case`` has twins.

A twin is ``functools.wraps(test)``, so pytest reads its signature through ``__wrapped__`` and its marks come with its
``__dict__``. It runs the test inside ``strictly()`` (``testkit/judge/strict.py``), where ``compare_solutions`` also
judges every answer against the model its oracle solved, every check enforced. Then:

- a failure of the test, and a ``JudgeFailure`` of the strict judgment, are raised as they are;
- a ``JudgeFailure`` on a node id ``defects`` names, in one of that entry's modes (``RunConfig.mode_label()``
  spellings; all modes when it names none), is ``pytest.xfail("BUG-<n>: ...")``;
- such an id passing fails, ``BUG-<n> does not reproduce`` (a strict xfail without a mark, so ``pytest.ini`` stays);
- a pass that made no strict judgment fails: ``the twin judged no answer``.

``unjudged`` maps a function name or a node id to the reason it is not judged; a node id ``unjudged`` names runs as it
is. The node id is the running test's, read from ``PYTEST_CURRENT_TEST``. ``open_bugs`` and ``unfiled`` let a test
check that every BUG a twin names is open in ``context/docs/issues/bugs.md``.
"""

from __future__ import annotations

import ast
import functools
import inspect
import os
import re
import textwrap
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from types import FunctionType, ModuleType

import pytest

from testkit.harness.config import RunConfig
from testkit.judge.answer import JudgeFailure
from testkit.judge.strict import strictly

#: The marker of a test no twin runs.
LARGE_SCALE = "large_scale"

#: The engines a test reaches a name through, by ``(__module__, __qualname__)``: the name each one's last call reads.
ENGINES = {("testkit.cases.engine", "run"): "compare_solutions"}


@dataclass(frozen=True, slots=True)
class Defect:
    """A known DeciDB defect a twin reproduces: its BUG id, one line on it, and the modes it shows in (all when
    empty)."""

    bug: str
    text: str
    modes: frozenset[str] = field(default_factory=frozenset)


@dataclass(frozen=True, slots=True)
class TwinOf:
    """What a twin namespace was made from: the module, its defects and what it leaves unjudged."""

    module: str
    defects: Mapping[str, Defect]
    unjudged: Mapping[str, str]


def twins(
    module: ModuleType,
    *,
    reaching: Iterable[str] = ("compare_solutions",),
    defects: Mapping[str, Defect] | None = None,
    unjudged: Mapping[str, str] | None = None,
) -> dict[str, object]:
    """The twin module's namespace: ``module``'s globals but its tests, and a twin of each test that reaches
    ``reaching``."""
    defects, unjudged = dict(defects or {}), dict(unjudged or {})
    namespace = {
        name: value for name, value in vars(module).items() if not name.startswith("__") and not _collected(name, value)
    }
    namespace["__twin_of__"] = TwinOf(module=module.__name__, defects=defects, unjudged=unjudged)
    for name, test in judged_tests(module, frozenset(reaching), unjudged):
        namespace[name] = twin(test, defects, unjudged)
    return namespace


def _collected(name: str, value: object) -> bool:
    """Whether pytest collects ``name`` from a module: a test function or a test class (``pytest.ini``'s defaults)."""
    return (name.startswith("test") and callable(value) and not inspect.isclass(value)) or (
        name.startswith("Test") and inspect.isclass(value)
    )


def judged_tests(
    module: ModuleType, reaching: frozenset[str], unjudged: Mapping[str, str]
) -> list[tuple[str, FunctionType]]:
    """The test functions of ``module`` that a twin runs: each reaches ``reaching``, is not ``large_scale`` and is not
    named in ``unjudged``."""
    found = []
    for name, value in vars(module).items():
        if not (name.startswith("test") and inspect.isfunction(value) and value.__module__ == module.__name__):
            continue
        if name in unjudged or _marked(value, LARGE_SCALE):
            continue
        if reaches(module, value, reaching):
            found.append((name, value))
    return found


def _marked(function: Callable, mark: str) -> bool:
    return any(getattr(m, "name", None) == mark for m in getattr(function, "pytestmark", []))


def _names(function: FunctionType) -> set[str]:
    """Every name and attribute the function's source reads."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(function)))
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            found.add(node.id)
        elif isinstance(node, ast.Attribute):
            found.add(node.attr)
    return found


def reaches(module: ModuleType, function: FunctionType, reaching: frozenset[str]) -> bool:
    """Whether ``function`` reads a name of ``reaching``, itself or through a function ``module`` defines."""
    seen, todo = set(), [function]
    while todo:
        current = todo.pop()
        if current in seen:
            continue
        seen.add(current)
        names = _names(current)
        if names & reaching:
            return True
        for name in names:
            value = vars(module).get(name)
            if _engine_reached(value) in reaching:
                return True
            if inspect.isfunction(value) and value.__module__ == module.__name__:
                todo.append(value)
    return False


def _engine_reached(value: object) -> str | None:
    """The name an engine of ``ENGINES`` reaches, when ``value`` is that engine; else None."""
    return ENGINES.get((getattr(value, "__module__", None), getattr(value, "__qualname__", None)))


def node_id() -> str:
    """The running test's node id, from ``PYTEST_CURRENT_TEST`` (``path::name (phase)``)."""
    return os.environ.get("PYTEST_CURRENT_TEST", "").rsplit(" (", 1)[0]


def _named(table: Mapping[str, object], test_id: str) -> object | None:
    """The entry of ``table`` for the node id, or for its name after the last ``::``."""
    return table.get(test_id, table.get(test_id.rsplit("::", 1)[-1]))


def twin(test: FunctionType, defects: Mapping[str, Defect], unjudged: Mapping[str, str]) -> Callable:
    """The twin of one test: the test inside ``strictly()``, its outcome read as the module docstring says."""

    @functools.wraps(test)
    def strict_twin(*args, **kwargs):
        test_id = node_id()
        if _named(unjudged, test_id) is not None:
            return test(*args, **kwargs)
        defect = _named(defects, test_id)
        if defect is not None and defect.modes and RunConfig.from_env(os.environ).mode_label() not in defect.modes:
            defect = None
        with strictly() as state:
            try:
                test(*args, **kwargs)
            except JudgeFailure:
                if defect is None:
                    raise
                pytest.xfail(f"{defect.bug}: {defect.text}")
        if defect is not None:
            pytest.fail(f"{defect.bug} does not reproduce")
        if not any(judgment.verdict.origin == "strict" for judgment in state.judgments):
            pytest.fail("the twin judged no answer")

    return strict_twin


_BUG = re.compile(r"BUG-\d+")


def open_bugs(bugs_md: str) -> set[str]:
    """The BUG ids under ``## Open`` of ``context/docs/issues/bugs.md``."""
    section = re.search(r"^## Open\n(.*?)(?=^## |\Z)", bugs_md, re.MULTILINE | re.DOTALL)
    return set(_BUG.findall(section.group(1))) if section else set()


def unfiled(namespaces: Iterable[Mapping[str, object]], bugs_md: str) -> list[str]:
    """Each BUG a twin namespace names that is not open in ``bugs_md``, as ``<module>: <BUG>``."""
    filed = open_bugs(bugs_md)
    found = []
    for namespace in namespaces:
        of = namespace["__twin_of__"]
        found += [f"{of.module}: {d.bug}" for d in of.defects.values() if d.bug not in filed]
    return found
