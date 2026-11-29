"""The reducer grid: each reducer, at each place a reducer stands in a query, answers what the language defines or
raises its documented refusal.

An ``Entry`` is a reducer as SQL writes it over an operand (``avg({operand})``) and as the language oracle states it
(``testkit/oracle/language.py``): a call over the operand's scope and a ``by`` key, a norm as the reducer of an absolute
value. A ``Place`` is a DECIDE body that holds the reducer, and the oracle's statement of that body. A cell answers
unless its entry refuses its place (``Entry.refuses``) or its place refuses every reducer (``Place.refusal``), the
entry's refusal first. An answer is judged by the language oracle (``judge_language``, ``testkit/judge/answer.py``):
DeciDB's rows satisfy every instance the language generates and reach the optimum of the model it defines, within
``SOLVER``. A refusal is raised with its kind, at its place, with a word of its row of errors.md.
``test_the_catalog_and_the_grid_name_the_same_reducers`` asks DeciDB which aggregates of the catalog it takes, so a
reducer it starts to take, or to refuse by name, without an entry here fails.

Cites: guide §5, guide §5.2, guide §5.3, guide §5.5, guide §5.6, D3, D15, D35.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from suites.messages import documented_errors
from testkit.harness.output import error_message
from testkit.judge.answer import judge_language
from testkit.oracle.language import (
    Abs,
    AnrModel,
    Col,
    Decision,
    Objective,
    Over,
    Range,
    Scope,
    Var,
    clause,
    ge,
    le,
    ne,
    next_,
    previous,
    reduce,
)
from testkit.oracle.model import ObjSense, SolverStatus
from testkit.oracle.tolerance import SOLVER

ERRORS_MD = Path(__file__).resolve().parents[5] / "context" / "docs" / "language" / "errors.md"

#: The sections of errors.md a refusal's row is in.
SECTIONS = ("1. Parse time", "2. Bind time", "3. Plan time", "4. Run time")

#: The entry over an operand, as SQL.
Render = Callable[[str], str]

#: The oracle of an entry: its call over the operand's scope and a ``by`` key.
Call = Callable[[Scope, object], object]


@dataclass(frozen=True, kw_only=True)
class Refusal:
    """A refusal: its row of errors.md (its key), its kind, the text the caret falls in (``{x}`` and ``{y}`` stand for
    the entry over ``x`` and ``y``) and a word of the row the message holds."""

    row: str
    kind: str
    at: str
    word: str


@dataclass(frozen=True, kw_only=True)
class Entry:
    """A reducer: its SQL over ``{operand}``, its oracle, whether the catalog lists it as an aggregate, the places it
    refuses with their refusals, and what it cites."""

    name: str
    sql: str
    oracle: Call
    catalog: bool = True
    refuses: Mapping[str, Refusal] = field(default_factory=dict)
    cites: tuple[str, ...] = ()


def _maximize_sum(_call: Call) -> Objective:
    """``MAXIMIZE SUM(x)``: the objective of a place that holds the reducer in a constraint."""
    return Objective(ObjSense.MAXIMIZE, reduce("sum", X))


@dataclass(frozen=True, kw_only=True)
class Place:
    """A DECIDE body over the entry, and the oracle's statement of its constraints and objective over the entry's call;
    a place every reducer is refused at has the refusal instead of the constraints."""

    name: str
    sql: Callable[[Render], str]
    clauses: Callable[[Call], Sequence[Scope]] | None = None
    objective: Callable[[Call], Objective] = _maximize_sum
    refusal: Refusal | None = None
    cites: tuple[str, ...] = ()


def expected(entry: Entry, place: Place) -> Refusal | str:
    """What a cell expects: the entry's refusal of the place, else the place's own refusal, else ``"answers"``."""
    return entry.refuses.get(place.name) or place.refusal or "answers"


#: Three rows: a key, two group columns, a value and a flag.
_T = "FROM (VALUES (1, 'a', 'p', 1.0, true), (2, 'a', 'q', 2.0, false), (3, 'b', 'p', 3.0, true)) t(id, g, h, v, c)"
_ROWS = (
    {"id": 1, "g": "a", "h": "p", "v": 1.0, "c": True},
    {"id": 2, "g": "a", "h": "q", "v": 2.0, "c": False},
    {"id": 3, "g": "b", "h": "p", "v": 3.0, "c": True},
)

X = Var("x")

#: ``x(INT)`` with ``x BETWEEN -3 AND 3``, which is the decision's own box (D41).
_X = Decision("x", lb=-3, ub=3)

#: The declaration and box of every place but ``qwide``.
_BOX = "x(INT) SUCH THAT x BETWEEN -3 AND 3"


def _body(constraint: str, objective: str = "MAXIMIZE SUM(x)") -> str:
    """A body over ``x``: its box, ``constraint`` and ``objective``."""
    return f"{_BOX} AND {constraint} {objective}"


def _flagged(row) -> bool:
    """``when t.c``."""
    return row["c"]


def _plain(kind: str) -> Call:
    """The oracle of a reducer the language names ``kind``."""
    return lambda scope, by: reduce(kind, scope, by=by)


def _of_abs(kind: str) -> Call:
    """The oracle of a norm: ``kind`` over the absolute value of the operand."""
    return lambda scope, by: reduce(kind, Scope(Abs(scope.body), scope.when, scope.per), by=by)


def _ranged(call: Call, payload, over: Over) -> Range:
    """The entry's call as a range frame from the previous to the next position: its kind and its operand's body, read
    off its call over one scope."""
    reducer = call(Scope(payload), ())
    return Range(reducer.kind, previous(), next_(), reducer.operand.body, over)


def _scope_inside(at: str) -> Refusal:
    """The refusal of ``when`` or ``per`` inside a call that takes no scope, whose caret falls in ``at``."""
    return Refusal(
        row="when or per inside 'q', which is not a reducer", kind="Binder Error", at=at, word="which is not a reducer"
    )


_COUNT = Refusal(
    row="COUNT over a decision is not supported",
    kind="Not implemented Error",
    at="count(",
    word="COUNT over a decision is not supported",
)

#: A norm's own refusals: a scope inside it, a norm inside a reducer, and a range frame over its two arguments.
_NORM_REFUSES = {
    "inner_when": _scope_inside("norm("),
    "inner_per": _scope_inside("norm("),
    "nested": Refusal(
        row="norm inside a reducer is not allowed",
        kind="Binder Error",
        at="norm(",
        word="norm inside a reducer is not allowed",
    ),
    "range": Refusal(
        row="a range frame reduces one expression, 'sum' has 2",
        kind="Parser Error",
        at="norm(",
        word="a range frame reduces one expression",
    ),
}

_AVG_NOT_EQUAL = Refusal(
    row="AVG in a <> constraint beside another term, or with its own when or per, is not supported",
    kind="Not implemented Error",
    at="<>",
    word="AVG in a <> constraint",
)

ENTRIES = (
    Entry(name="sum", sql="sum({operand})", oracle=_plain("sum"), cites=("guide §5", "D3")),
    Entry(
        name="avg",
        sql="avg({operand})",
        oracle=_plain("avg"),
        refuses={"not_equal": _AVG_NOT_EQUAL},
        cites=("guide §5", "D3"),
    ),
    # DuckDB's name for avg.
    Entry(
        name="mean",
        sql="mean({operand})",
        oracle=_plain("avg"),
        refuses={
            "not_equal": _AVG_NOT_EQUAL,
            "range": Refusal(
                row="a range frame reducing with 'median' is not supported",
                kind="Not implemented Error",
                at="mean(from",
                word="a range frame reducing with",
            ),
        },
        cites=("guide §5", "D3"),
    ),
    Entry(name="min", sql="min({operand})", oracle=_plain("min"), cites=("guide §5", "D3")),
    Entry(name="max", sql="max({operand})", oracle=_plain("max"), cites=("guide §5", "D3")),
    # Refused at every place: as COUNT over a decision, or by a refusal found before that one, the place's own or that
    # of a scope inside a call that is no reducer.
    Entry(
        name="count",
        sql="count({operand})",
        oracle=_plain("count"),
        refuses={
            **dict.fromkeys(
                "lhs rhs beside by by2 per scaled nested obj_max obj_min not_equal range in_norm qwide".split(), _COUNT
            ),
            "inner_when": _scope_inside("count("),
            "inner_per": _scope_inside("count("),
        },
        cites=("D15",),
    ),
    # norm is syntax, not an aggregate of the catalog.
    Entry(
        name="norm1",
        sql="norm({operand}, 1)",
        oracle=_of_abs("sum"),
        catalog=False,
        refuses=_NORM_REFUSES,
        cites=("guide §5", "D35"),
    ),
    Entry(
        name="norm_inf",
        sql="norm({operand}, 'inf')",
        oracle=_of_abs("max"),
        catalog=False,
        refuses=_NORM_REFUSES,
        cites=("guide §5", "D35"),
    ),
)

_DECISION_IN_A_KEY = Refusal(
    row="'x' is a decision, which when, per and by cannot read",
    kind="Binder Error",
    at="{x}",
    word="which when, per and by cannot read",
)

PLACES = (
    Place(
        name="lhs",
        sql=lambda r: _body(f"{r('x')} <= 2"),
        clauses=lambda call: [clause(le(call(Scope(X), ()), 2))],
        cites=("guide §5",),
    ),
    Place(
        name="rhs",
        sql=lambda r: _body(f"2 >= {r('x')}"),
        clauses=lambda call: [clause(ge(2, call(Scope(X), ())))],
        cites=("guide §5",),
    ),
    Place(
        name="beside",
        sql=lambda r: _body(f"2 * x <= {r('x')} + 1"),
        clauses=lambda call: [clause(le(2 * X, call(Scope(X), ()) + 1))],
        cites=("guide §5", "guide §6.4"),
    ),
    Place(
        name="by",
        sql=lambda r: _body(f"2 * x <= {r('x')} by (t.g) + 1"),
        clauses=lambda call: [clause(le(2 * X, call(Scope(X), ("g",)) + 1))],
        cites=("guide §5.2",),
    ),
    Place(
        name="by2",
        sql=lambda r: _body(f"2 * x <= {r('x')} by (t.g, t.h) + 1"),
        clauses=lambda call: [clause(le(2 * X, call(Scope(X), ("g", "h")) + 1))],
        cites=("guide §5.2",),
    ),
    Place(
        name="per",
        sql=lambda r: _body(f"per t.g: {r('x')} <= 2"),
        clauses=lambda call: [clause(le(call(Scope(X), ()), 2), per=("g",))],
        cites=("guide §6.2",),
    ),
    Place(
        name="scaled",
        sql=lambda r: _body(f"{r('t.v * x')} <= 2"),
        clauses=lambda call: [clause(le(call(Scope(Col("v") * X), ()), 2))],
        cites=("guide §5",),
    ),
    Place(
        name="inner_when",
        sql=lambda r: _body(f"{r('when t.c: x')} <= 2"),
        clauses=lambda call: [clause(le(call(Scope(X, when=_flagged), ()), 2))],
        cites=("guide §5.3",),
    ),
    Place(
        name="inner_per",
        sql=lambda r: _body(f"{r('per t.g: x')} <= 2"),
        clauses=lambda call: [clause(le(call(Scope(X, per=("g",)), ()), 2))],
        cites=("guide §5.3",),
    ),
    Place(
        name="nested",
        sql=lambda r: _body(f"sum(per t.g: {r('x')} by (t.g)) <= 2"),
        clauses=lambda call: [clause(le(reduce("sum", call(Scope(X), ("g",)), per=("g",)), 2))],
        cites=("guide §5.5",),
    ),
    Place(
        name="obj_max",
        sql=lambda r: _body("SUM(x) <= 4", f"MAXIMIZE {r('x')}"),
        clauses=lambda call: [clause(le(reduce("sum", X), 4))],
        objective=lambda call: Objective(ObjSense.MAXIMIZE, call(Scope(X), ())),
        cites=("guide §4",),
    ),
    Place(
        name="obj_min",
        sql=lambda r: _body("SUM(x) >= -4", f"MINIMIZE {r('x')}"),
        clauses=lambda call: [clause(ge(reduce("sum", X), -4))],
        objective=lambda call: Objective(ObjSense.MINIMIZE, call(Scope(X), ())),
        cites=("guide §4",),
    ),
    Place(
        name="not_equal",
        sql=lambda r: _body(f"{r('x')} + x <> 1"),
        clauses=lambda call: [clause(ne(call(Scope(X), ()) + X, 1))],
        cites=("guide §3",),
    ),
    Place(
        name="range",
        sql=lambda r: _body(f"2 * x <= {r('from previous to next: x')} over (t.id) + 1"),
        clauses=lambda call: [clause(le(2 * X, _ranged(call, X, Over("id")) + 1))],
        cites=("guide §5.6",),
    ),
    Place(
        name="in_when",
        sql=lambda r: _body(f"when {r('x')} > 1: x <= 2"),
        refusal=_DECISION_IN_A_KEY,
        cites=("guide §1.1",),
    ),
    Place(
        name="in_by",
        sql=lambda r: _body(f"sum(x) by ({r('x')}) <= 2"),
        refusal=_DECISION_IN_A_KEY,
        cites=("guide §5.2",),
    ),
    Place(
        name="in_norm",
        sql=lambda r: _body(f"norm({r('x')}, 1) <= 2"),
        refusal=Refusal(
            row="norm inside a reducer is not allowed", kind="Binder Error", at="norm(", word="a reducer inside norm"
        ),
        cites=("D80",),
    ),
    Place(
        name="in_list",
        sql=lambda r: _body(f"{r('x')} IN (1, 2)"),
        refusal=Refusal(row="IN on 'q' is not supported", kind="Not implemented Error", at="IN (1, 2)", word="IN on"),
        cites=("guide §3",),
    ),
    # A reducer over a query-wide decision; the objective reads the decision bare, so the reducer is the one problem.
    Place(
        name="qwide",
        sql=lambda r: f"per (): y(INT) SUCH THAT y BETWEEN -3 AND 3 AND {r('y')} <= 2 MAXIMIZE y",
        refusal=Refusal(
            row="'cap' is a query-wide decision, so 'sum(cap)' has no rows to reduce",
            kind="Binder Error",
            at="{y}",
            word="is a query-wide decision",
        ),
        cites=("guide §2.2",),
    ),
    Place(
        name="payload",
        sql=lambda r: _body(f"x <= at(previous else 0: {r('x')}) over (t.id) + 1"),
        refusal=Refusal(
            row="a reducer inside 'q' is not allowed", kind="Binder Error", at="{x}", word="a reducer inside"
        ),
        cites=("guide §5.6", "D80"),
    ),
)


def _render(entry: Entry) -> Render:
    """The entry over an operand, as SQL."""
    return lambda operand: entry.sql.format(operand=operand)


def _judged(decidb_cli, oracle_solver, sql: str, clauses: Sequence[Scope], objective: Objective) -> None:
    """DeciDB's answer to ``sql`` holds every instance the oracle generates and reaches the oracle's optimum."""
    model = AnrModel(_ROWS, [_X])
    optimum = model.solve(oracle_solver, clauses, objective)
    assert optimum.status == SolverStatus.OPTIMAL, optimum.status
    rows, columns = decidb_cli.execute(sql, expect_warnings=model.warnings(clauses, objective))
    reached = judge_language(model, [dict(zip(columns, row)) for row in rows], clauses, objective)
    assert reached == pytest.approx(optimum.objective, abs=SOLVER)


@pytest.mark.parametrize(
    "entry, place",
    [pytest.param(entry, place, id=f"{entry.name}-{place.name}") for entry in ENTRIES for place in PLACES],
)
def test_cell(decidb_cli, oracle_solver, entry, place):
    render = _render(entry)
    sql = f"SELECT * {_T} DECIDE {place.sql(render)} ORDER BY id"
    outcome = expected(entry, place)
    if outcome == "answers":
        _judged(decidb_cli, oracle_solver, sql, place.clauses(entry.oracle), place.objective(entry.oracle))
    else:
        at = outcome.at.format(x=render("x"), y=render("y"))
        decidb_cli.assert_error_at(sql, kind=outcome.kind, at=at, word=outcome.word)


def test_every_refusal_is_a_documented_row():
    rows = {row.key: row for row in documented_errors.rows(ERRORS_MD.read_text(encoding="utf-8"), SECTIONS)}
    refusals = [place.refusal for place in PLACES if place.refusal] + [
        refusal for entry in ENTRIES for refusal in entry.refuses.values()
    ]
    for refusal in refusals:
        row = rows[refusal.row]
        assert refusal.kind == row.kind and refusal.word in row.cell, refusal


#: The catalog's aggregates with a one-argument overload whose name a query writes bare.
_AGGREGATES = (
    "SELECT DISTINCT function_name FROM duckdb_functions() WHERE function_type = 'aggregate' AND len(parameters) = 1 "
    "AND regexp_full_match(function_name, '[a-z_][a-z0-9_]*') ORDER BY 1"
)

#: An aggregate tried as a reducer on the left of a constraint.
_TRIAL = "SELECT x FROM (VALUES (1), (2)) t(i) DECIDE x(INT) SUCH THAT x <= 3 AND {name}(x) <= 2 MAXIMIZE SUM(x)"

#: errors.md §2's refusal of an aggregate that is no reducer.
_NO_REDUCER = "is not supported in a DECIDE clause"


def test_the_catalog_and_the_grid_name_the_same_reducers(decidb_cli):
    """The aggregates DeciDB takes are the catalog entries that answer at ``lhs``, and those it refuses other than as no
    reducer the ones refused there."""
    names, _ = decidb_cli.execute(_AGGREGATES)
    taken = {name: _taken(decidb_cli, name) for (name,) in names}
    (lhs,) = (place for place in PLACES if place.name == "lhs")
    grid = {entry.name: expected(entry, lhs) == "answers" for entry in ENTRIES if entry.catalog}
    assert {name: answers for name, answers in taken.items() if answers is not None} == grid


def _taken(decidb_cli, name: str) -> bool | None:
    """Whether DeciDB takes the aggregate ``name`` as a reducer: True when the trial answers, False when it refuses the
    aggregate by name, None when it refuses it as no reducer."""
    error = error_message(decidb_cli.execute_raw(_TRIAL.format(name=name)).stderr)
    if error is None:
        return True
    return None if _NO_REDUCER in error else False


def test_an_entry_override_beats_its_place_and_a_place_refusal_beats_answers():
    # Branches of expected: the entry's refusal, the place's, and neither.
    by_entry, by_place = (Refusal(row=row, kind="Binder Error", at="x", word="w") for row in ("entry", "place"))
    refusing = Place(name="p", sql=lambda r: "", refusal=by_place)
    answering = Place(name="q", sql=lambda r: "")
    overriding = Entry(name="e", sql="e({operand})", oracle=_plain("sum"), refuses={"p": by_entry})
    plain = Entry(name="f", sql="f({operand})", oracle=_plain("sum"))
    assert expected(overriding, refusing) is by_entry
    assert expected(plain, refusing) is by_place
    assert expected(plain, answering) == "answers"
