"""A DECIDE clause reads the names the SELECT list gives its expressions, as WHERE does.

A bare name that is no decision, column or relation of the FROM clause stands for the expression the SELECT list gives
it, wherever the clause may hold that expression. Each query is judged by the scope model
(`testkit.cases.scoped.ScopedModel`), which states the expression and knows no name; a shape the model does not state
builds the same solver model as the query with the expression written out.

Cites: guide §1.3, D100.
"""

import pytest

from suites.language.scope_cases import (
    answer,
    error_of,
    scope_solver,
    table,
    table_rows,
)  # noqa: F401 -- scope_solver is a fixture
from testkit.cases.scoped import ScopedModel
from testkit.judge.errors import assert_error_text
from testkit.oracle.language import CONSTANT, Decision
from testkit.oracle.model import ObjSense
from testkit.oracle.scoped import Reduce, Scoped, ScopedObjective
from testkit.oracle.tolerance import ORACLE_GAP

COLUMNS = ("id", "a", "b", "g")
ROWS = ((1, 3, 2, "A"), (2, 5, 1, "A"), (3, 2, 4, "B"), (4, 6, 3, "B"))

X = lambda r: {"x": 1}  # noqa: E731
_IS = lambda value: (lambda r: {CONSTANT: value(r)})  # noqa: E731
A_BOUND = Scoped((X,), "<=", (_IS(lambda r: r["a"]),))
MAXIMIZE_X = ScopedObjective(ObjSense.MAXIMIZE, (Reduce("sum", X),))


def _query(select, clauses, objective="MAXIMIZE SUM(x)", decision="x INT"):
    return f"SELECT id, {select} {table('t', COLUMNS, ROWS)} DECIDE {decision} SUCH THAT {clauses} {objective}"


CASES = [
    pytest.param(
        _query("a + b AS room, x", "x <= room"),
        [Scoped((X,), "<=", (_IS(lambda r: r["a"] + r["b"]),))],
        MAXIMIZE_X,
        id="bound",
    ),
    # A name of the list may read another.
    pytest.param(
        _query("a + b AS room, room * 2 AS twice, x", "x <= twice"),
        [Scoped((X,), "<=", (_IS(lambda r: 2 * (r["a"] + r["b"])),))],
        MAXIMIZE_X,
        id="name-in-a-name",
    ),
    pytest.param(
        _query("abs(a - b) AS gap, x", "x <= a AND SUM(x) >= 7", "MINIMIZE SUM(x * gap)"),
        [A_BOUND, Scoped((Reduce("sum", X),), ">=", (_IS(lambda r: 7),))],
        ScopedObjective(ObjSense.MINIMIZE, (Reduce("sum", lambda r: {"x": abs(r["a"] - r["b"])}),)),
        id="objective",
    ),
    # The expression may read a decision, hold a reducer, or be a whole constraint.
    pytest.param(
        _query("x * b AS cost, x", "x <= a AND SUM(cost) <= 9"),
        [A_BOUND, Scoped((Reduce("sum", lambda r: {"x": r["b"]}),), "<=", (_IS(lambda r: 9),))],
        MAXIMIZE_X,
        id="reads-a-decision",
    ),
    pytest.param(
        _query("2 * x <= b + 5 AS fits, x", "fits"),
        [Scoped((lambda r: {"x": 2},), "<=", (_IS(lambda r: r["b"] + 5),))],
        MAXIMIZE_X,
        id="whole-constraint",
    ),
    pytest.param(
        _query("a > 2 AS big, x", "x <= a AND when big: x <= 1"),
        [A_BOUND, Scoped((X,), "<=", (_IS(lambda r: 1),), when=lambda r: r["a"] > 2)],
        MAXIMIZE_X,
        id="when",
    ),
    pytest.param(
        _query("a > 2 AS big, x", "x <= a AND SUM(when big: x) <= 4"),
        [A_BOUND, Scoped((Reduce("sum", X, when=lambda r: r["a"] > 2),), "<=", (_IS(lambda r: 4),))],
        MAXIMIZE_X,
        id="when-in-a-reducer",
    ),
    pytest.param(
        _query("id % 2 AS parity, x", "x <= a AND SUM(x) by (parity) <= 4"),
        [A_BOUND, Scoped((Reduce("sum", X, by=lambda r: (r["id"] % 2,)),), "<=", (_IS(lambda r: 4),))],
        MAXIMIZE_X,
        id="by-an-expression",
    ),
    # A `per` key takes a column, so a name that stands for one.
    pytest.param(
        _query("t.g AS team, x", "x <= a AND per team: SUM(x) by (team) <= 6"),
        [A_BOUND, Scoped((Reduce("sum", X, by=("g",)),), "<=", (_IS(lambda r: 6),), per=("g",))],
        MAXIMIZE_X,
        id="per-a-column",
    ),
    # What the FROM clause and the declarations name comes first: a column, a relation, a decision.
    pytest.param(_query("100 AS a, x", "x <= a"), [A_BOUND], MAXIMIZE_X, id="column-first"),
    pytest.param(
        _query("g AS t, x", "x <= a AND SUM(x) by (t) <= 4"),
        [A_BOUND, Scoped((Reduce("sum", X, by=("id",)),), "<=", (_IS(lambda r: 4),))],
        MAXIMIZE_X,
        id="relation-first",
    ),
    pytest.param(_query("100 AS x, x", "x <= a"), [A_BOUND], MAXIMIZE_X, id="decision-first"),
    # Of two items with one name the last counts, as in WHERE.
    pytest.param(
        _query("a AS z, b AS z, x", "x <= z"),
        [Scoped((X,), "<=", (_IS(lambda r: r["b"]),))],
        MAXIMIZE_X,
        id="last-of-two",
    ),
]


@pytest.mark.parametrize("sql, clauses, objective", CASES)
def test_a_name_of_the_select_list_stands_for_its_expression(decidb_cli, scope_solver, sql, clauses, objective):
    model = ScopedModel(table_rows(COLUMNS, ROWS), [Decision("x")])
    result = answer(decidb_cli, f"{sql} ORDER BY id")
    assert model.judge(result, clauses, objective) == pytest.approx(
        model.solve(scope_solver, clauses, objective), abs=ORACLE_GAP
    )


def test_a_name_of_the_select_list_keys_a_declaration(decidb_cli, scope_solver):
    """`per team: x` declares one decision per class of the column the name stands for."""
    model = ScopedModel(table_rows(COLUMNS, ROWS), [Decision("x", ("g",))])
    result = answer(decidb_cli, _query("g AS team, x", "x <= a", decision="per team: x INT") + " ORDER BY id")
    assert model.judge(result, [A_BOUND], MAXIMIZE_X) == pytest.approx(
        model.solve(scope_solver, [A_BOUND], MAXIMIZE_X), abs=ORACLE_GAP
    )


@pytest.mark.parametrize(
    "named, written",
    [
        pytest.param(
            _query("id AS pos, b AS step, g AS team, x", "x <= a AND x <= at(previous: step) over (pos within team)"),
            _query("x", "x <= a AND x <= at(previous: b) over (t.id within t.g)"),
            id="frame",
        ),
        pytest.param(
            _query("(SELECT max(k) FROM (VALUES (3), (5)) s(k)) AS most, x", "x <= most"),
            _query("x", "x <= (SELECT max(k) FROM (VALUES (3), (5)) s(k))"),
            id="subquery",
        ),
        # A lambda's parameter is its own, whatever the list names.
        pytest.param(
            _query("9 AS q, x", "x <= list_sum(list_transform([a, b], q -> q + 1))"),
            _query("x", "x <= list_sum(list_transform([a, b], q -> q + 1))"),
            id="lambda-parameter",
        ),
    ],
)
def test_a_name_builds_the_model_of_its_expression(decidb_cli, tmp_path, named, written):
    assert decidb_cli.dump_model(named, tmp_path / "named.dump") == decidb_cli.dump_model(
        written, tmp_path / "written.dump"
    )


@pytest.mark.parametrize(
    "sql, word, at",
    [
        # The clause's rules read the expression, and a message quotes the name as written.
        pytest.param(_query("x::DOUBLE AS d, x", "d <= 1"), "'d' casts a decision", "d <= 1", id="casts-a-decision"),
        pytest.param(
            _query("x > 1 AS big, x", "when big: x <= 1"),
            "'x' is a decision, which when, per and by cannot read",
            "x > 1",
            id="decision-in-when",
        ),
        pytest.param(
            _query("random() AS r, x", "x <= r"), "a volatile function is not allowed", "r MAXIMIZE", id="volatile"
        ),
        # DecideBinder::BindKey: a key takes columns and relations.
        pytest.param(
            _query("id % 2 AS parity, x", "per parity: x <= 1"),
            "'parity' is not a column or a relation of the FROM clause",
            "parity: x",
            id="expression-in-per",
        ),
        # A name that reads itself is not found, nor is one behind a relation, nor one inside a subquery.
        pytest.param(_query("q + 1 AS q, x", "x <= q"), 'Referenced column "q" not found', "q + 1", id="itself"),
        pytest.param(
            _query("a + b AS room, x", "x <= t.room"), 'does not have a column named "room"', "t.room", id="qualified"
        ),
        pytest.param(
            _query("a + b AS room, x", "x <= (SELECT max(k) FROM (VALUES (1), (2)) s(k) WHERE k <= room)"),
            'Referenced column "room" not found',
            "room) MAXIMIZE",
            id="inside-a-subquery",
        ),
    ],
)
def test_a_name_that_cannot_stand_there(decidb_cli, sql, word, at):
    assert_error_text(error_of(decidb_cli, sql), kind="Binder Error", at=at, word=word)
