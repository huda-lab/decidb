"""Each solver backend solves the model classes the capability table of the solver stage says it takes, and refuses
the others with the cause errors.md names.

``context/docs/pipeline/07_solver/done.md`` § Capabilities holds the table: one row per backend, one column per model
class, each cell ``solves`` or ``refuses``. Its columns are the classes every backend takes (``linear``,
``mixed_integer``, ``convex_quadratic``) and the fields of ``SolverModelClass``
(``src/include/duckdb/common/decide_solver_capabilities.hpp``), the gates a backend answers. ``CLASSES`` holds one
query per column and the oracle's model of it. A cell that solves is judged against that model with every check of the
judge (``testkit/judge/answer.py``): DeciDB's values are within their bounds, hold every row and reach the optimum. A
cell that refuses raises its cause, a key of the causes' table of errors.md §3, at its place. The Gurobi cells run on
``decidb_cli_gurobi``, which skips them as "Gurobi not available" where gurobipy is missing, and pins Gurobi, so the
``ci`` tier leaves them out (``testkit/plugins/tiers.py``).

Neither SQL nor the binary lists the backends or the model classes, so both are read from the source text: the
registry, ``REGISTERED_BACKENDS`` of ``src/decidb/solver/solver_registry.cpp``, and the header's structs. A backend
registered, or a model class or construct declared, without its row or column in done.md fails a test here.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

import pytest

from suites.messages import documented_errors
from testkit.cases.doc_tables import Table, tables
from testkit.harness.config import Solver
from testkit.judge.alignment import by_template
from testkit.judge.answer import Answer, judge
from testkit.judge.reference import recorded
from testkit.oracle.model import ObjSense, VarType
from testkit.oracle.recorder import RecordingSolver, observe_solves
from testkit.oracle.tolerance import TWO_GAPS

ROOT = Path(__file__).resolve().parents[5]
REGISTRY_CPP = ROOT / "src" / "decidb" / "solver" / "solver_registry.cpp"
CAPABILITIES_HPP = ROOT / "src" / "include" / "duckdb" / "common" / "decide_solver_capabilities.hpp"
DONE_MD = ROOT / "context" / "docs" / "pipeline" / "07_solver" / "done.md"
ERRORS_MD = ROOT / "context" / "docs" / "language" / "errors.md"

#: The section of done.md that holds the table, and the first column of the table and of the construct flags' table.
CAPABILITIES = "### Capabilities"
BACKEND_COLUMN = "Backend"
FLAG_COLUMN = "Flag"

#: What a cell of the table may say.
SOLVES = "solves"
REFUSES = "refuses"

#: The backends that have a test of their cells here.
BACKENDS_WITH_CELLS = frozenset({"gurobi", "highs"})

#: A registry entry's first field, its name: ``{"gurobi",``.
_BACKEND_ENTRY = re.compile(r'\{"([a-z_]+)",')

#: A field of a capability struct, ``false`` by default.
_STRUCT_FIELD = re.compile(r"^\s*bool (\w+) = false;", re.MULTILINE)


def registered_backends(text: str) -> tuple[str, ...]:
    """The names of the entries of ``REGISTERED_BACKENDS[] = {`` … ``};`` in ``text``, in order."""
    return _entries(text, "REGISTERED_BACKENDS[] = {", _BACKEND_ENTRY)


def struct_fields(text: str, struct: str) -> tuple[str, ...]:
    """The ``bool <name> = false;`` fields of ``struct <struct> {`` … ``};`` in ``text``, in order."""
    return _entries(text, f"struct {struct} {{", _STRUCT_FIELD)


def _entries(text: str, opening: str, entry: re.Pattern[str]) -> tuple[str, ...]:
    """What ``entry`` matches between the line that ends with ``opening`` and the next line ``};``.

    A text without the block, and a block where ``entry`` matches nothing, raise ``ValueError`` naming the block: an
    empty list would let a comparison with it pass on nothing.
    """
    block = re.search(rf"{re.escape(opening)}$(.*?)^\}};$", text, re.MULTILINE | re.DOTALL)
    if block is None:
        raise ValueError(f"the text has no block {opening!r} ... '}};'")
    found = tuple(entry.findall(block.group(1)))
    if not found:
        raise ValueError(f"the block {opening!r} ... '}};' holds no entry")
    return found


def capability_table(text: str) -> dict[str, dict[str, str]]:
    """The table of done.md § Capabilities whose first column is ``Backend``: each backend's cell per model class.

    A cell other than ``solves`` or ``refuses`` raises ``ValueError``.
    """
    table = _table(text, BACKEND_COLUMN)
    cells = {
        row.cells[BACKEND_COLUMN].strip("`"): {name: row.cells[name] for name in table.header[1:]} for row in table.rows
    }
    for backend, row in cells.items():
        unknown = {name: cell for name, cell in row.items() if cell not in (SOLVES, REFUSES)}
        if unknown:
            raise ValueError(f"the {backend} row says neither {SOLVES} nor {REFUSES}: {unknown}")
    return cells


def _table(text: str, first_column: str) -> Table:
    """The one table of done.md § Capabilities whose first column is ``first_column``."""
    (table,) = (table for table in tables(text, CAPABILITIES) if table.header[0] == first_column)
    return table


# ---------------------------------------------------------------------------
# One query per model class, and the oracle's model of it
# ---------------------------------------------------------------------------

#: Two rows: a key and a value.
_ROWS = ((1, 1.0), (2, 2.0))
_T = "FROM (VALUES (1, 1.0), (2, 2.0)) t(id, v)"

#: The answer's decision cells, named as the oracle's variables: ``x_1`` for the ``x`` of row ``id`` 1.
_X = {"x": "x_{id}"}
_XY = {"x": "x_{id}", "y": "y_{id}"}


@dataclass(frozen=True, kw_only=True)
class Refusal:
    """A refusal: its cause, a key of the causes' table of errors.md §3, and the text the caret falls in."""

    cause: str
    at: str


@dataclass(frozen=True, kw_only=True)
class ModelClass:
    """A model class: a query of it, the oracle's model of that query, its decisions as the oracle names them, and
    its refusal on a backend that does not take it."""

    sql: str
    oracle: Callable[[RecordingSolver], None]
    decisions: Mapping[str, str]
    refusal: Refusal | None = None


def _decisions(solver: RecordingSolver, names: tuple[str, ...], var_type: VarType) -> None:
    """A model with one decision per row for each name, each at least 0, the default floor, and at most 3."""
    solver.create_model("backend_conformance")
    for name in names:
        for key, _ in _ROWS:
            solver.add_variable(f"{name}_{key}", var_type, lb=0.0)
            solver.add_constraint({f"{name}_{key}": 1.0}, "<=", 3.0)


def _knapsack(var_type: VarType) -> Callable[[RecordingSolver], None]:
    """``x <= 3 AND SUM(x) <= 5 MAXIMIZE SUM(v * x)``."""

    def build(solver: RecordingSolver) -> None:
        _decisions(solver, ("x",), var_type)
        solver.add_constraint({f"x_{key}": 1.0 for key, _ in _ROWS}, "<=", 5.0)
        solver.set_objective({f"x_{key}": v for key, v in _ROWS}, ObjSense.MAXIMIZE)

    return build


def _nearest(var_type: VarType) -> Callable[[RecordingSolver], None]:
    """``x <= 3 MINIMIZE SUM(POWER(x - v, 2))``: ``x² - 2 v x + v²`` per row."""

    def build(solver: RecordingSolver) -> None:
        _decisions(solver, ("x",), var_type)
        solver.set_quadratic_objective(
            {f"x_{key}": -2.0 * v for key, v in _ROWS},
            {(f"x_{key}", f"x_{key}"): 1.0 for key, _ in _ROWS},
            ObjSense.MINIMIZE,
            constant=sum(v * v for _, v in _ROWS),
        )

    return build


def _squares_within(solver: RecordingSolver) -> None:
    """``x <= 3 AND SUM(POWER(x, 2)) <= 4 MAXIMIZE SUM(x)``."""
    _decisions(solver, ("x",), VarType.CONTINUOUS)
    solver.add_quadratic_constraint({}, {(f"x_{key}", f"x_{key}"): 1.0 for key, _ in _ROWS}, "<=", 4.0)
    solver.set_objective({f"x_{key}": 1.0 for key, _ in _ROWS}, ObjSense.MAXIMIZE)


def _largest_squares(solver: RecordingSolver) -> None:
    """``x <= 3 MAXIMIZE SUM(POWER(x, 2))``."""
    _decisions(solver, ("x",), VarType.CONTINUOUS)
    solver.set_quadratic_objective({}, {(f"x_{key}", f"x_{key}"): 1.0 for key, _ in _ROWS}, ObjSense.MAXIMIZE)


def _nearest_sum(solver: RecordingSolver) -> None:
    """``x <= 3 AND y <= 3 MINIMIZE SUM(POWER(x + y - v, 2))``: ``x² + 2 x y + y² - 2 v x - 2 v y + v²`` per row."""
    _decisions(solver, ("x", "y"), VarType.CONTINUOUS)
    quadratic = {}
    for key, _ in _ROWS:
        x, y = f"x_{key}", f"y_{key}"
        quadratic.update({(x, x): 1.0, (x, y): 2.0, (y, y): 1.0})
    linear = {f"{name}_{key}": -2.0 * v for key, v in _ROWS for name in ("x", "y")}
    solver.set_quadratic_objective(linear, quadratic, ObjSense.MINIMIZE, constant=sum(v * v for _, v in _ROWS))


CLASSES: dict[str, ModelClass] = {
    "linear": ModelClass(
        sql=f"SELECT * {_T} DECIDE x(REAL) SUCH THAT x <= 3 AND SUM(x) <= 5 MAXIMIZE SUM(v * x)",
        oracle=_knapsack(VarType.CONTINUOUS),
        decisions=_X,
    ),
    "mixed_integer": ModelClass(
        sql=f"SELECT * {_T} DECIDE x(INT) SUCH THAT x <= 3 AND SUM(x) <= 5 MAXIMIZE SUM(v * x)",
        oracle=_knapsack(VarType.INTEGER),
        decisions=_X,
    ),
    "convex_quadratic": ModelClass(
        sql=f"SELECT * {_T} DECIDE x(REAL) SUCH THAT x <= 3 MINIMIZE SUM(POWER(x - v, 2))",
        oracle=_nearest(VarType.CONTINUOUS),
        decisions=_X,
    ),
    "quadratic_constraints": ModelClass(
        sql=f"SELECT * {_T} DECIDE x(REAL) SUCH THAT x <= 3 AND SUM(POWER(x, 2)) <= 4 MAXIMIZE SUM(x)",
        oracle=_squares_within,
        decisions=_X,
        refusal=Refusal(cause="squaring or multiplying decisions in a constraint", at="SUM(POWER(x, 2)) <= 4"),
    ),
    "nonconvex_quadratic": ModelClass(
        sql=f"SELECT * {_T} DECIDE x(REAL) SUCH THAT x <= 3 MAXIMIZE SUM(POWER(x, 2))",
        oracle=_largest_squares,
        decisions=_X,
        refusal=Refusal(cause="maximizing a squared decision", at="SUM(POWER(x, 2))"),
    ),
    "miqp": ModelClass(
        sql=f"SELECT * {_T} DECIDE x(INT) SUCH THAT x <= 3 MINIMIZE SUM(POWER(x - v, 2))",
        oracle=_nearest(VarType.INTEGER),
        decisions=_X,
        refusal=Refusal(cause="a squared objective beside a whole-number value", at="SUM(POWER(x - v, 2))"),
    ),
    "singular_quadratic": ModelClass(
        sql=f"SELECT * {_T} DECIDE x(REAL), y(REAL) SUCH THAT x <= 3 AND y <= 3 MINIMIZE SUM(POWER(x + y - v, 2))",
        oracle=_nearest_sum,
        decisions=_XY,
        refusal=Refusal(cause="squaring an expression of more than one decision", at="SUM(POWER(x + y - v, 2))"),
    ),
}


# ---------------------------------------------------------------------------
# The lists
# ---------------------------------------------------------------------------


def test_the_registry_the_table_and_the_harness_name_the_same_backends():
    registry = set(registered_backends(REGISTRY_CPP.read_text(encoding="utf-8")))
    table = set(capability_table(DONE_MD.read_text(encoding="utf-8")))
    harness = {solver.value for solver in Solver}
    assert registry == table == harness == BACKENDS_WITH_CELLS


def test_the_table_has_a_column_for_each_model_class():
    columns = set(_table(DONE_MD.read_text(encoding="utf-8"), BACKEND_COLUMN).header[1:])
    assert columns == set(CLASSES)
    assert set(struct_fields(CAPABILITIES_HPP.read_text(encoding="utf-8"), "SolverModelClass")) <= columns


def test_the_construct_table_names_each_construct():
    flags = {row.cells[FLAG_COLUMN].strip("`") for row in _table(DONE_MD.read_text(encoding="utf-8"), FLAG_COLUMN).rows}
    assert flags == set(struct_fields(CAPABILITIES_HPP.read_text(encoding="utf-8"), "SolverConstructSupport"))


# ---------------------------------------------------------------------------
# The cells. A forced backend tries no direct-solve rule, so every cell reaches its backend in every mode.
# ---------------------------------------------------------------------------


def _cell(cli, oracle_solver, backend: str, name: str) -> None:
    """Run the class's query on the backend ``cli`` forces, and check what the table's cell says."""
    model_class = CLASSES[name]
    if capability_table(DONE_MD.read_text(encoding="utf-8"))[backend][name] == SOLVES:
        _solves(cli, oracle_solver, model_class)
        return
    refusal = model_class.refusal
    causes = {row.key for row in documented_errors.rows(ERRORS_MD.read_text(encoding="utf-8"), ("3. Plan time",))}
    assert refusal.cause in causes
    # A cause is one text of the §3 row "A model class this installation cannot solve", of kind NI.
    cli.assert_error_at(model_class.sql, kind=documented_errors.KINDS["NI"], at=refusal.at, word=refusal.cause)


def _solves(cli, oracle_solver, model_class: ModelClass) -> None:
    """DeciDB's answer against the oracle's model of the query, every check enforced."""
    rows, columns = cli.execute(model_class.sql)
    with observe_solves() as solves:
        model_class.oracle(oracle_solver)
        oracle_solver.solve()
    (solve,) = solves
    judge(
        Answer.of(rows, columns),
        recorded(solve.result, solve.model, solve.settings),
        by_template(model_class.decisions),
        origin="backend conformance",
        # DeciDB's backend and the oracle each stop within the oracle's gap of the optimum.
        objective_tolerance=TWO_GAPS,
    )


@pytest.mark.parametrize("name", CLASSES)
def test_gurobi_cell(decidb_cli_gurobi, oracle_solver, name):
    _cell(decidb_cli_gurobi, oracle_solver, "gurobi", name)


@pytest.mark.parametrize("name", CLASSES)
def test_highs_cell(decidb_cli_highs, oracle_solver, name):
    _cell(decidb_cli_highs, oracle_solver, "highs", name)


# ---------------------------------------------------------------------------
# The readers
# ---------------------------------------------------------------------------

_REGISTRY = """\
const char *NOT_A_BACKEND[] = {"before", nullptr};
const SolverBackendInfo REGISTERED_BACKENDS[] = {
    {"first", A::IsAvailable},
    {"second", B::IsAvailable},
};
const char *ALSO_NOT[] = {
    {"after",},
};
"""

_STRUCTS = """\
struct SolverConstructSupport {
	bool abs = false;
};

struct SolverModelClass {
	//! A comment.
	bool miqp = false;
	bool cone = false;
};

struct Later {
	bool later = false;
};
"""


def test_registered_backends_reads_only_the_registry():
    assert registered_backends(_REGISTRY) == ("first", "second")


def test_struct_fields_reads_only_the_named_struct():
    assert struct_fields(_STRUCTS, "SolverConstructSupport") == ("abs",)
    assert struct_fields(_STRUCTS, "SolverModelClass") == ("miqp", "cone")


@pytest.mark.parametrize(
    "read, text, block",
    [
        (registered_backends, "const char *OTHER[] = {\n};\n", "REGISTERED_BACKENDS[] = {"),
        (registered_backends, "const SolverBackendInfo REGISTERED_BACKENDS[] = {\n};\n", "REGISTERED_BACKENDS[] = {"),
        (lambda text: struct_fields(text, "Missing"), _STRUCTS, "struct Missing {"),
        (lambda text: struct_fields(text, "Empty"), "struct Empty {\n\t//! None.\n};\n", "struct Empty {"),
    ],
    ids=["registry-absent", "registry-empty", "struct-absent", "struct-empty"],
)
def test_a_reader_that_finds_nothing_is_an_error(read, text, block):
    with pytest.raises(ValueError, match=re.escape(repr(block))):
        read(text)


def test_a_cell_other_than_solves_or_refuses_is_an_error():
    text = "### Capabilities\n\n| Backend | linear |\n|---|---|\n| `first` | maybe |\n"
    with pytest.raises(ValueError, match="the first row says neither solves nor refuses"):
        capability_table(text)
