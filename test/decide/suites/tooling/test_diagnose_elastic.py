"""Self-checks of the elastic-program oracle, ``suites/diagnose/elastic.py``, which judges every DIAGNOSE repair.

One case per decision point: how a clause renders, how a slack is placed and weighted, the drop layers, and each
way ``judge`` holds a repair to the optimum. The repairs judged here are written by hand, as DIAGNOSE would print
them; none comes from DeciDB.
"""

import pytest

from suites.diagnose.elastic import DATA, Elastic, Rows, _reads_as, data, drop, edit, render
from testkit.oracle.language import GLOBAL, PER_ROW, AnrModel, Col, Decision, Var, clause, eq, ge, le, lt, ne, reduce
from testkit.oracle.model import VarType
from testkit.oracle.tolerance import QUADRATIC

X, Y = Var("x"), Var("y")
#: `x(REAL)` over one row, and the query its findings are grounded in.
ONE = AnrModel([{"id": 1}], [Decision("x", var_type=VarType.CONTINUOUS)])
SQL = "SELECT x FROM (VALUES (1)) t(id) DECIDE x(REAL) SUCH THAT x <= 5 AND x >= 15 AND x = 9 AND x <> 15"


def _finding(clause_text, repair, kind="change literal", applies_to="all"):
    return {
        "outcome": "infeasible",
        "clause": clause_text,
        "repair": repair,
        "kind": kind,
        "applies_to": applies_to,
        "objective": "NULL",
    }


def _cap_and_floor():
    """`x <= 5 AND x >= 15`: either clause can take the whole 10."""
    return Elastic(
        ONE, [edit("x <= 5", lambda s: clause(le(X, 5 + s))), edit("x >= 15", lambda s: clause(ge(X, 15 - s)))]
    )


# ---------------------------------------------------------------------------
# render
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text, amounts, expected",
    [
        pytest.param("x <= 5", [10.0], "x <= 15", id="literal-raised"),
        pytest.param("x <= 1e+18", [1.4e19], "x <= 15000000000000000000", id="literal-in-exponent-form"),
        pytest.param("when g = 'a': x >= 18", [8.0], "when g = 'a': x >= 10", id="literal-lowered"),
        pytest.param("x >= hi", [4.0], "x >= hi - 4", id="offset-lowered"),
        pytest.param("x <= cap * o", [2.5], "x <= cap * o + 2.5", id="offset-raised"),
        pytest.param("x = 0.5 * sum(x) + 20", [-20.0], "x = 0.5 * sum(x) + 20 - 20", id="equality-signed"),
        pytest.param("x BETWEEN 0 AND 5", [0.0, 10.0], "x BETWEEN 0 AND 15", id="between-upper"),
        pytest.param("max(2 * x) = 20", [14.0, 0.0], "max(2 * x) BETWEEN 6 AND 20", id="range-lower"),
    ],
)
def test_render(text, amounts, expected):
    """Each rendering rule: a literal moves outward, any other bound takes an offset, an `=` its sign, a two-ended
    clause its moved end; an end that did not move keeps its text."""
    assert render(text, amounts) == expected


@pytest.mark.parametrize(
    "suggested, reads",
    [
        pytest.param("x <= 1.5e+19", True, id="same-number-other-form"),
        pytest.param("x <= 1.6e+19", False, id="other-number"),
        pytest.param("y <= 1.5e+19", False, id="other-text"),
    ],
)
def test_a_suggested_change_reads_its_numbers_by_value(suggested, reads):
    """The docs say which number a suggested change holds, not how it prints."""
    assert _reads_as(suggested, "x <= 15000000000000000000") is reads


# ---------------------------------------------------------------------------
# slacks and weights
# ---------------------------------------------------------------------------


def test_a_strict_slack_is_whole(oracle_solver):
    """`x < 10` over an INT x steps to `x <= 9`; its slack is whole, so the stepping holds: 15 needs 6."""
    model = AnrModel([{"id": 1, "lo": 15}], [Decision("x")])
    program = Elastic(
        model,
        [edit("x < 10", lambda s: clause(lt(X, 10 + s))), data("x >= lo", lambda s: clause(ge(X, Col("lo") - s)))],
    )
    assert program.optimum(oracle_solver).edit == pytest.approx(6.0)


#: `x(REAL)` over one row, held at 15 or more by its domain.
AT_LEAST_15 = AnrModel([{"id": 1}], [Decision("x", var_type=VarType.CONTINUOUS, lb=15.0)])


def test_an_equality_moves_by_its_signed_slack(oracle_solver):
    """`x = 9` over an `x` held at 15 or more: the equality's raising slack takes 6, reported as +6."""
    program = Elastic(AT_LEAST_15, [edit("x = 9", lambda s: clause(eq(X, 9 + s)))])
    assert program.optimum(oracle_solver).edit == pytest.approx(6.0)
    program.judge(oracle_solver, SQL, [_finding("x = 9", "x = 15")])


def test_weights_divide_the_least_rms_by_each_rows():
    """`2 * x >= 30` has rms 2 beside `x <= 5`'s 1: weights 0.5 and 1."""
    program = Elastic(
        ONE, [edit("x <= 5", lambda s: clause(le(X, 5 + s))), edit("2 * x >= 30", lambda s: clause(ge(2 * X, 30 - s)))]
    )
    assert sorted(program.weights().values()) == [0.5, 1.0]


def test_a_row_with_no_coefficient_weighs_one():
    """`0 * x >= 1` beside `x <= 5`: the row's slack is fixed by its constant, so its weight is 1."""
    program = Elastic(
        ONE, [edit("x <= 5", lambda s: clause(le(X, 5 + s))), edit("0*x >= 1", lambda s: clause(ge(0 * X, 1 - s)))]
    )
    assert sorted(program.weights().values()) == [1.0, 1.0]


@pytest.mark.parametrize("cs", [pytest.param((1, 3), id="small-first"), pytest.param((3, 1), id="large-first")])
def test_a_shared_slack_pools_its_rows_coefficients(cs):
    """`c * x <= -10` shares one slack over rows with `c` 1 and 3: its rms pools both, √5, in either row order, so
    beside `x <= 5`'s 1 it weighs 1/√5."""
    model = AnrModel([{"id": i, "c": c} for i, c in enumerate(cs)], [Decision("x", var_type=VarType.CONTINUOUS)])
    program = Elastic(
        model,
        [
            edit("x <= 5", lambda s: clause(le(X, 5 + s))),
            edit("c * x <= -10", lambda s: clause(le(Col("c") * X, -10 + s))),
        ],
    )
    assert sorted(program.weights().values()) == pytest.approx([5**-0.5, 1.0])


def test_a_quadratic_row_counts_its_linear_coefficients_only():
    """`POWER(x - 1, 2) <= 4` (`x * x - 2 * x <= 3 + s`) beside `x >= 15 - s`: its rms is 2, its quadratic
    coefficient left out, so it weighs 0.5."""
    square = Rows(
        lambda column, slack: [
            (
                "add_quadratic_constraint",
                {column("x", 0): -2.0, slack(0): -1.0},
                {(column("x", 0),) * 2: 1.0},
                "<=",
                3.0,
            )
        ]
    )
    program = Elastic(ONE, [edit("POWER(x - 1, 2) <= 4", square), edit("x >= 15", lambda s: clause(ge(X, 15 - s)))])
    assert sorted(program.weights().values()) == [0.5, 1.0]


def test_a_quadratic_row_with_no_linear_coefficient_weighs_one():
    """`x * x <= 4 + s` has no linear coefficient: it weighs 1 beside `x >= 15`."""
    square = Rows(
        lambda column, slack: [("add_quadratic_constraint", {slack(0): -1.0}, {(column("x", 0),) * 2: 1.0}, "<=", 4.0)]
    )
    program = Elastic(ONE, [edit("POWER(x, 2) <= 4", square), edit("x >= 15", lambda s: clause(ge(X, 15 - s)))])
    assert sorted(program.weights().values()) == [1.0, 1.0]


#: `c * x <= -10` shares one slack over rows with `c` 1 and 3; beside `x >= 0` over a signed x, either takes the 10.
SHARED_SQL = "SELECT x FROM (VALUES (1, 1), (2, 3)) t(id, c) DECIDE x(REAL) SUCH THAT c * x <= -10 AND x >= 0"


def _shared():
    model = AnrModel(
        [{"id": 1, "c": 1}, {"id": 2, "c": 3}], [Decision("x", var_type=VarType.CONTINUOUS, lb=float("-inf"))]
    )
    knobs = [
        edit("c * x <= -10", lambda s: clause(le(Col("c") * X, -10 + s))),
        edit("x >= 0", lambda s: clause(ge(X, 0 - s))),
    ]
    return Elastic(model, knobs)


def test_a_shared_slack_is_judged_at_its_pooled_weight(oracle_solver):
    """At the pooled rms √5, moving the shared clause 10 costs 10/√5 and moving the floor 10 costs 10: only the shared
    clause is least."""
    _shared().judge(oracle_solver, SHARED_SQL, [_finding("c * x <= -10", "c * x <= 0")])
    with pytest.raises(AssertionError, match="under the weights"):
        _shared().judge(oracle_solver, SHARED_SQL, [_finding("x >= 0", "x >= -10")])


def test_a_repair_that_is_not_least_fails(oracle_solver):
    """Moving the shared clause 11 is more than the repair needs."""
    with pytest.raises(AssertionError, match="under the weights"):
        _shared().judge(oracle_solver, SHARED_SQL, [_finding("c * x <= -10", "c * x <= 1")])


@pytest.mark.parametrize(
    "text, body, weight",
    [
        pytest.param("max(2 * x) <= 20", lambda s: le(reduce("max", 2 * X), 20 + s), 0.5, id="easy-members"),
        pytest.param(
            "-2 * max(2 * x) >= -40", lambda s: ge(-2 * reduce("max", 2 * X), -40 - s), 0.25, id="easy-negated"
        ),
        pytest.param("max(2 * x) >= 20", lambda s: ge(reduce("max", 2 * X), 20 - s), 1.0, id="hard-helper"),
    ],
)
def test_a_min_max_row_reads_as_the_docs_formulate_it(text, body, weight):
    """Beside `x <= 5` (rms 1), the easy direction reads each member (`2 * x`, rms 2; `-4 * x` under the factor, rms
    4) and the hard one the helper (rms 1)."""
    model = AnrModel([{"id": 1}, {"id": 2}], [Decision("x", var_type=VarType.CONTINUOUS)])
    program = Elastic(
        model, [edit("x <= 5", lambda s: clause(le(X, 5 + s))), edit(text, lambda s: clause(body(s), per=GLOBAL))]
    )
    assert sorted(program.weights().values()) == sorted([1.0, weight])


def test_a_rows_part_is_stated(oracle_solver):
    """The quadratic row alone against a data floor: `x >= lo = 10` makes `x * x` reach 100, so the slack is 96."""
    model = AnrModel([{"id": 1, "lo": 10}], [Decision("x", var_type=VarType.CONTINUOUS)])
    square = Rows(
        lambda column, slack: [("add_quadratic_constraint", {slack(0): -1.0}, {(column("x", 0),) * 2: 1.0}, "<=", 4.0)]
    )
    program = Elastic(
        model, [edit("POWER(x, 2) <= 4", square), data("x >= lo", lambda s: clause(ge(X, Col("lo") - s)))]
    )
    optimum = program.optimum(oracle_solver)
    assert (optimum.data, optimum.edit) == (pytest.approx(0.0, abs=QUADRATIC), pytest.approx(96.0, abs=QUADRATIC))


# ---------------------------------------------------------------------------
# the layers
# ---------------------------------------------------------------------------


def test_the_data_tier_is_spent_before_the_editable_one(oracle_solver):
    """`10000 * x <= 0` against `x >= lo = 1`: D* is 0, so the editable slack takes the whole 10000 (weight 1, the
    only editable row's rms being the least)."""
    model = AnrModel([{"id": 1, "lo": 1}], [Decision("x", var_type=VarType.CONTINUOUS)])
    program = Elastic(
        model,
        [
            edit("10000*x <= 0", lambda s: clause(le(10000 * X, 0 + s))),
            data("x >= lo", lambda s: clause(ge(X, Col("lo") - s))),
        ],
    )
    optimum = program.optimum(oracle_solver)
    assert (optimum.data, optimum.edit) == (pytest.approx(0.0), pytest.approx(10000.0))
    # The least repair reads as the relation's edits: the moved cap, by its amount.
    assert optimum.edits == [("10000*x <= 0", pytest.approx(10000.0))]


def test_an_end_that_reads_data_is_of_the_data_tier(oracle_solver):
    """`x BETWEEN 10 AND hi` with `hi` 5: its data end takes no offset while its literal end can move, so moving the
    data end is not least."""
    model = AnrModel([{"id": 1, "hi": 5}], [Decision("x", var_type=VarType.CONTINUOUS, lb=float("-inf"))])
    program = Elastic(
        model,
        [edit("x BETWEEN 10 AND hi", lambda s: clause(ge(X, 10 - s)), (DATA, lambda s: clause(le(X, Col("hi") + s))))],
    )
    sql = "SELECT x FROM (VALUES (1, 5)) t(id, hi) DECIDE x(REAL) SUCH THAT x BETWEEN 10 AND hi"
    program.judge(oracle_solver, sql, [_finding("x BETWEEN 10 AND hi", "x BETWEEN 5 AND hi")])
    with pytest.raises(AssertionError, match="data offsets"):
        program.judge(oracle_solver, sql, [_finding("x BETWEEN 10 AND hi", "x BETWEEN 10 AND hi + 5", "add offset")])


def test_a_range_edit_is_an_offset_when_a_moved_end_reads_data(oracle_solver):
    """Moving the data end of `x BETWEEN 10 AND hi` makes the edit an `add offset`: as a `change literal` it fails."""
    model = AnrModel([{"id": 1, "hi": 5}], [Decision("x", var_type=VarType.CONTINUOUS, lb=float("-inf"))])
    program = Elastic(
        model,
        [
            data(
                "x BETWEEN 10 AND hi", (DATA, lambda s: clause(ge(X, 10 - s))), lambda s: clause(le(X, Col("hi") + s))
            ),
        ],
    )
    sql = "SELECT x FROM (VALUES (1, 5)) t(id, hi) DECIDE x(REAL) SUCH THAT x BETWEEN 10 AND hi"
    with pytest.raises(AssertionError, match="change literal"):
        program.judge(oracle_solver, sql, [_finding("x BETWEEN 10 AND hi", "x BETWEEN 10 AND hi + 5")])


def test_a_drop_layer_is_entered_only_when_loosening_cannot_repair(oracle_solver):
    """`x <> 0 AND x <> 1` over a BOOLEAN: no loosening helps, so the least repair drops one."""
    model = AnrModel([{"id": 1}], [Decision("x", var_type=VarType.BINARY)])
    program = Elastic(model, [drop(f"x <> {v}", lambda s, v=v: clause(ne(X, v))) for v in (0, 1)])
    optimum = program.optimum(oracle_solver)
    assert len(optimum.dropped) == 1
    assert optimum.edits == [(optimum.dropped[0], None)]


def test_a_program_no_drop_repairs_fails(oracle_solver):
    """An INT `x` whose own domain is [0.5, 0.6] holds no value: no repair of a clause helps, and the oracle says so."""
    model = AnrModel([{"id": 1}], [Decision("x", lb=0.5, ub=0.6)])
    program = Elastic(model, [edit("x <= 5", lambda s: clause(le(X, 5 + s)))])
    with pytest.raises(AssertionError, match="no drop set"):
        program.optimum(oracle_solver)


# ---------------------------------------------------------------------------
# judge
# ---------------------------------------------------------------------------


def test_either_least_repair_passes(oracle_solver):
    """A tie: the cap raised by 10 and the floor lowered by 10 are both least."""
    for finding in (_finding("x <= 5", "x <= 15"), _finding("x >= 15", "x >= 5")):
        _cap_and_floor().judge(oracle_solver, SQL, [finding])


@pytest.mark.parametrize(
    "rows, message",
    [
        pytest.param([{**_finding("x <= 5", "x <= 15"), "outcome": "feasible"}], "not an infeasible", id="outcome"),
        pytest.param([{**_finding("NULL", "NULL", "NULL", "NULL"), "objective": "15.0"}], "no repair", id="no-repair"),
        pytest.param([_finding("x <= 5", "x <= 15", "add bound")], "not a repair", id="not-a-repair"),
        pytest.param(
            [{**_finding("NULL", "NULL", "NULL", "NULL"), "objective": "15.0"}] * 2 + [_finding("x <= 5", "x <= 15")],
            "final row",
            id="two-final-rows",
        ),
        pytest.param([_finding("x <= 9", "x <= 19")], "has not", id="unknown-clause"),
        pytest.param([_finding("x <= 5", "x < 15")], "moved", id="wrong-text"),
        pytest.param([_finding("x <= 5", "x <= 15", "add offset")], "kind", id="wrong-kind"),
        pytest.param([_finding("x <= 5", "x <= 13")], "infeasible", id="short"),
        pytest.param([_finding("x <= 5", "x <= 16")], "loosening", id="not-least"),
        pytest.param([_finding("x <= 5", "x <= 15")] * 2, "twice", id="named-twice"),
        pytest.param([_finding("x <= 5", "x <= 15", applies_to="1")], "applies_to", id="query-scope-names-a-row"),
        pytest.param([_finding("x <= 5", "NULL", "remove rule")], "not a drop", id="removed-knob"),
    ],
)
def test_a_wrong_repair_fails(oracle_solver, rows, message):
    """Each way a repair can be wrong fails the judgment."""
    with pytest.raises(AssertionError, match=message):
        _cap_and_floor().judge(oracle_solver, SQL, rows)


def test_a_drop_only_clause_is_not_loosened(oracle_solver):
    model = AnrModel([{"id": 1}], [Decision("x")])
    program = Elastic(
        model, [drop("x <> 15", lambda s: clause(ne(X, 15))), edit("x >= 15", lambda s: clause(ge(X, 15 - s)))]
    )
    with pytest.raises(AssertionError, match="only be removed"):
        program.judge(oracle_solver, SQL, [_finding("x <> 15", "x <> 16")])


def test_a_drop_count_above_the_least_fails(oracle_solver):
    """Removing `x <> 15` repairs, but loosening `x >= 15` repairs with no removal."""
    model = AnrModel([{"id": 1}], [Decision("x")])
    program = Elastic(
        model,
        [
            drop("x <> 15", lambda s: clause(ne(X, 15))),
            edit("x >= 15", lambda s: clause(ge(X, 15 - s))),
            edit("x <= 5", lambda s: clause(le(X, 5 + s))),
        ],
    )
    removal = _finding("x <> 15", "NULL", "remove rule")
    with pytest.raises(AssertionError, match="drops"):
        program.judge(oracle_solver, SQL, [removal, _finding("x <= 5", "x <= 15")])


def test_a_data_offset_above_the_least_fails(oracle_solver):
    """`x <= 5` can take the repair, so the data offset should be 0."""
    model = AnrModel([{"id": 1, "lo": 15}], [Decision("x", var_type=VarType.CONTINUOUS)])
    program = Elastic(
        model, [edit("x <= 5", lambda s: clause(le(X, 5 + s))), data("x >= lo", lambda s: clause(ge(X, Col("lo") - s)))]
    )
    sql = "SELECT x FROM (VALUES (1, 15)) t(id, lo) DECIDE x(REAL) SUCH THAT x <= 5 AND x >= lo MAXIMIZE SUM(x)"
    with pytest.raises(AssertionError, match="data offsets"):
        program.judge(oracle_solver, sql, [_finding("x >= lo", "x >= lo - 10", "add offset")])


def test_a_two_ended_clause_names_the_end_it_moved(oracle_solver):
    """`x BETWEEN 0 AND 5` over an `x` held at 15 or more: the upper end moves by 10."""
    program = Elastic(
        AT_LEAST_15, [edit("x BETWEEN 0 AND 5", lambda s: clause(ge(X, 0 - s)), lambda s: clause(le(X, 5 + s)))]
    )
    sql = "SELECT x FROM (VALUES (1)) t(id) DECIDE x(REAL) SUCH THAT x BETWEEN 0 AND 5 AND x >= 15 MAXIMIZE SUM(x)"
    program.judge(oracle_solver, sql, [_finding("x BETWEEN 0 AND 5", "x BETWEEN 0 AND 15")])


# The expanded scope: `x(BOOL) SUCH THAT x >= hi` per row, and `sum(x) by (g) >= 3` per group.
_ROWS = [{"id": 1, "g": "a", "hi": 5}, {"id": 2, "g": "a", "hi": 7}, {"id": 3, "g": "b", "hi": 1}]
_EXPANDED_SQL = (
    "SELECT id, x FROM (VALUES (1, 'a', 5), (2, 'a', 7), (3, 'b', 1)) t(id, g, hi) DECIDE x(BOOL) "
    "SUCH THAT x >= hi AND per g: sum(x) by (g) >= 3 MAXIMIZE SUM(x)"
)


def _expanded():
    model = AnrModel(_ROWS, [Decision("x", var_type=VarType.BINARY)])
    return Elastic(
        model,
        [
            data("x >= hi", lambda s: clause(ge(X, Col("hi") - s)), key=PER_ROW),
            edit(
                "per g: sum(x) by (g) >= 3",
                lambda s: clause(ge(reduce("sum", X, by=("g",)), 3 - s), per=("g",)),
                key=("g",),
                label=lambda row: row["g"],
            ),
        ],
        scope="expanded",
    )


def test_an_expanded_repair_names_its_rows_and_groups(oracle_solver):
    """Rows 1 and 2 are 4 and 6 over a BOOLEAN; group a is 1 short, b 2."""
    rows = [
        _finding("x >= hi", "x >= hi - 4", "add offset", applies_to="1"),
        _finding("x >= hi", "x >= hi - 6", "add offset", applies_to="2"),
        _finding("per g: sum(x) by (g) >= 3", "per g: sum(x) by (g) >= 2", applies_to="a"),
        _finding("per g: sum(x) by (g) >= 3", "per g: sum(x) by (g) >= 1", applies_to="b"),
    ]
    _expanded().judge(oracle_solver, _EXPANDED_SQL, rows)


def test_an_expanded_row_past_the_kept_rows_fails(oracle_solver):
    """`x >= hi` keeps three rows; a finding at row 4 applies to none of them."""
    finding = _finding("x >= hi", "x >= hi - 4", "add offset", applies_to="4")
    with pytest.raises(IndexError):
        _expanded().judge(oracle_solver, _EXPANDED_SQL, [finding])


def test_one_expanded_slack_read_two_ways_fails(oracle_solver):
    """Two findings of group a with different amounts name one slack."""
    rows = [
        _finding("per g: sum(x) by (g) >= 3", "per g: sum(x) by (g) >= 2", applies_to="a"),
        _finding("per g: sum(x) by (g) >= 3", "per g: sum(x) by (g) >= 1", applies_to="a"),
    ]
    with pytest.raises(AssertionError, match="reads"):
        _expanded().judge(oracle_solver, _EXPANDED_SQL, rows)


def test_an_expanded_finding_that_applies_to_all_names_a_one_slack_part(oracle_solver):
    """A finding that applies to `all` is the part's only slack; a per-group part has two."""
    finding = _finding("per g: sum(x) by (g) >= 3", "per g: sum(x) by (g) >= 2")
    with pytest.raises(AssertionError, match="names 2 slacks"):
        _expanded().judge(oracle_solver, _EXPANDED_SQL, [finding])
