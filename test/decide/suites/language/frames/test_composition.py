"""Frames composed with reducers, ABS, `norm` and MIN/MAX (language/guide.md §5.6).

A frame that may select no position, inside a reducer over decisions, drops that member
where it selects nothing (deck p. 50): the reducer's NULL test of the frame keeps the
member out, decisions and all (D84), so an AVG divides by the members left, and a reducer
left with none is NULL (D68) -- its comparison skips that instance, a reducer around it
drops the member reading it, and an objective term holding it is dropped. A row a rewrite
adds to define an auxiliary a member reads is no instance of its clause, and stays where
an instance is skipped. Every case below is judged by ``testkit/oracle/language.py``, which reads no SQL,
on both solvers where the shape has two formulations: a product ``C`` with one period
makes a reducer over ``previous`` absent there.

Cites: guide §5.6, D67, D68, D70, D73, D75, D82, D84, D87, D88.
"""

import re
import pytest

from suites.language.cases import F3_COLUMNS, F3_DATA
from testkit.oracle.language import (
    FIRST,
    LAST,
    Abs,
    AnrModel,
    At,
    Col,
    Const,
    Decision,
    Objective,
    Over,
    Range,
    Var,
    clause,
    ge,
    le,
    ne,
    next_,
    previous,
    reduce,
)
from testkit.harness.output import assert_no_internal_leak
from suites.language.scope_cases import (
    answer,
    dump_counts,
    scope_solver,
    table,
    table_rows,
    values,
    on_highs_too,
)  # noqa: F401 -- fixture
from testkit.oracle.model import ObjSense, SolverStatus, VarType
from testkit.judge.alignment import by_template
from testkit.judge.answer import judge_against_oracle, judge_language, judge_rows
from testkit.oracle.tolerance import ORACLE_GAP, SOLVER
from testkit.judge.errors import INFEASIBLE

X, SHIP = Var("x"), Var("ship")
MAXIMIZE_X = Objective(ObjSense.MAXIMIZE, reduce("sum", X))
MINIMIZE_X = Objective(ObjSense.MINIMIZE, reduce("sum", X))
REAL_X = [Decision("x", var_type=VarType.CONTINUOUS)]
BOTH_SOLVERS = pytest.mark.parametrize("mode_cli", ["decidb_cli_gurobi", "decidb_cli_highs"], indirect=["mode_cli"])

EDGE = ("id", "product", "period", "v", "w")
#: Products A (three periods), B (two) and C (one): `previous` and `next` miss at each
#: timeline's end, and at C's only period.
EDGE_ROWS = (
    (1, "A", 1, 4, 2),
    (2, "A", 2, 6, 1),
    (3, "A", 3, 1, 3),
    (4, "B", 1, 7, 2),
    (5, "B", 2, 3, 1),
    (6, "C", 1, 5, 2),
)
TIMELINE = Over("period", within=("product",))
TL = "over (t.period within t.product)"
CAP = clause(le(X, 9))


def _edge(clause_sql, objective="MAXIMIZE sum(x)", rows=EDGE_ROWS, decide="x(INT)", select="x"):
    return f"""SELECT id, {select} {table('t', EDGE, rows)} DECIDE {decide}
        SUCH THAT x <= 9 AND {clause_sql} {objective} ORDER BY id"""


def _judged(cli, solver, sql, rows, decisions, clauses, objective):
    """DeciDB's answer, judged by the oracle against its own optimum; returns it."""
    model = AnrModel(rows, decisions)
    expected = model.solve(solver, clauses, objective)
    assert expected.status == SolverStatus.OPTIMAL, expected.status
    result = cli.execute_raw(sql)
    assert_no_internal_leak(result, sql)
    warnings = model.warnings(clauses, objective)
    assert result.returncode == 0 and not cli.settle_warnings(result.stderr, warnings).strip(), result.stderr
    reached = judge_language(model, answer(cli, sql, warnings), clauses, objective)
    assert reached == pytest.approx(expected.objective, abs=SOLVER)
    return reached


def _sense(objective: Objective) -> str:
    return "MAXIMIZE" if objective.sense == ObjSense.MAXIMIZE else "MINIMIZE"


PREV_X = At(previous(), X, TIMELINE)
NEXT_X = At(next_(), X, TIMELINE)


# ---------------------------------------------------------------------------
# A member dropped from a reducer over decisions (deck example 3, p. 46)
# ---------------------------------------------------------------------------


class TestMembersDropped:
    @pytest.mark.parametrize(
        "mode_cli, clause_sql, body, objective",
        on_highs_too(
            [
                pytest.param(
                    f"per t.product: sum(at(previous: x) {TL}) by (t.product) <= 4",
                    clause(le(reduce("sum", PREV_X, by=("product",)), 4), per=("product",)),
                    MAXIMIZE_X,
                    id="deck-example-3",
                ),
                pytest.param(
                    f"sum(at(previous: x) {TL}) by (t.product) >= 1",
                    clause(ge(reduce("sum", PREV_X, by=("product",)), 1)),
                    MINIMIZE_X,
                    id="an-absent-group-has-no-row",
                ),
                pytest.param(
                    f"sum(x + at(previous: t.v) {TL}) by (t.product) <= 12",
                    clause(le(reduce("sum", X + At(previous(), Col("v"), TIMELINE), by=("product",)), 12)),
                    MAXIMIZE_X,
                    id="a-data-frame-drops-the-decision-beside-it",
                ),
                pytest.param(
                    f"avg(at(previous: x) {TL}) by (t.product) <= 3",
                    clause(le(reduce("avg", PREV_X, by=("product",)), 3)),
                    MAXIMIZE_X,
                    id="avg-divides-by-the-members-left",
                ),
                pytest.param(
                    f"max(at(previous: x) {TL}) by (t.product) <= 4",
                    clause(le(reduce("max", PREV_X, by=("product",)), 4)),
                    MAXIMIZE_X,
                    id="max-easy",
                ),
                pytest.param(
                    f"max(at(previous: x) {TL}) by (t.product) >= 8",
                    clause(ge(reduce("max", PREV_X, by=("product",)), 8)),
                    MINIMIZE_X,
                    id="max-hard",
                ),
                pytest.param(
                    f"min(at(next: x) {TL}) by (t.product) <= 2",
                    clause(le(reduce("min", NEXT_X, by=("product",)), 2)),
                    MAXIMIZE_X,
                    id="min-hard",
                ),
                pytest.param(
                    f"min(at(next: x) {TL}) by (t.product) >= 3",
                    clause(ge(reduce("min", NEXT_X, by=("product",)), 3)),
                    MINIMIZE_X,
                    id="min-easy",
                ),
                pytest.param(
                    f"x <= sum(at(previous: x) {TL}) by (t.product)",
                    clause(le(X, reduce("sum", PREV_X, by=("product",)))),
                    MAXIMIZE_X,
                    id="beside-a-decision",
                ),
                pytest.param(
                    f"x + sum(at(previous: x) {TL}) <= 20",
                    clause(le(X + reduce("sum", PREV_X), 20)),
                    MAXIMIZE_X,
                    id="over-every-row",
                ),
                pytest.param(
                    f"abs(sum(at(previous: x) {TL}) by (t.product) - 3) <= 1",
                    clause(le(Abs(reduce("sum", PREV_X, by=("product",)) - 3), 1)),
                    MAXIMIZE_X,
                    id="under-abs-at-the-root",
                ),
                pytest.param(
                    f"sum(at(previous: x) {TL}) by (t.product) <> 0",
                    clause(ne(reduce("sum", PREV_X, by=("product",)), 0)),
                    MINIMIZE_X,
                    id="not-equal",
                ),
                pytest.param(
                    f"sum(when t.w >= 2: at(next: x) {TL}) by (t.product) <= 4",
                    clause(le(reduce("sum", NEXT_X, when=lambda r: r["w"] >= 2, by=("product",)), 4)),
                    MAXIMIZE_X,
                    id="its-own-when",
                ),
                pytest.param(
                    f"sum(per t.v: at(previous: x) {TL}) by (t.product) <= 5",
                    clause(le(reduce("sum", PREV_X, per=("v",), by=("product",)), 5)),
                    MAXIMIZE_X,
                    id="its-own-per",
                ),
                pytest.param(
                    f"sum(t.w * at(previous: x) {TL}) by (t.product) <= 6",
                    clause(le(reduce("sum", Col("w") * PREV_X, by=("product",)), 6)),
                    MAXIMIZE_X,
                    id="a-data-factor",
                ),
                pytest.param(
                    f"sum(at(previous: x) {TL} + at(next: x) {TL}) by (t.product) <= 10",
                    clause(le(reduce("sum", PREV_X + NEXT_X, by=("product",)), 10)),
                    MAXIMIZE_X,
                    id="two-frames-in-a-member",
                ),
                pytest.param(
                    f"max(at(previous: x) {TL}) + sum(x) <= 30",
                    clause(le(reduce("max", PREV_X) + reduce("sum", X), 30)),
                    MAXIMIZE_X,
                    id="composed-min-max",
                ),
                pytest.param(
                    f"x <= 5 AND sum(at(previous: x) {TL}) by (t.product) >= 4",
                    [clause(le(X, 5)), clause(ge(reduce("sum", PREV_X, by=("product",)), 4))],
                    MINIMIZE_X,
                    id="and-splits",
                ),
            ],
            {"max-hard", "min-hard", "not-equal"},
        ),
        indirect=["mode_cli"],
    )
    def test_a_member_is_dropped_where_its_frame_selects_nothing(
        self, scope_solver, mode_cli, clause_sql, body, objective
    ):
        """C's group reads nothing -- its reducer is absent, so its instance is skipped --
        and every other group reads the members whose frame selects a position."""
        bodies = body if isinstance(body, list) else [body]
        _judged(
            mode_cli,
            scope_solver,
            _edge(clause_sql, f"{_sense(objective)} sum(x)"),
            table_rows(EDGE, EDGE_ROWS),
            [Decision("x")],
            [CAP] + bodies,
            objective,
        )

    @pytest.mark.parametrize(
        "clause_sql, body, objective",
        [
            pytest.param(
                f"sum(sum(from next to 2 next: x) {TL}) by (t.product) <= 6",
                clause(le(reduce("sum", Range("sum", next_(), next_(2), X, TIMELINE), by=("product",)), 6)),
                MAXIMIZE_X,
                id="every-position-missing",
            ),
            pytest.param(
                f"sum(avg(from previous to next all: x) {TL}) by (t.product) <= 4",
                clause(le(reduce("sum", Range("avg", previous(), next_(), X, TIMELINE, all=True), by=("product",)), 4)),
                MAXIMIZE_X,
                id="all",
            ),
            pytest.param(
                f"sum(sum(from next to previous else 0: x) {TL}) by (t.product) <= 0",
                clause(
                    le(
                        reduce(
                            "sum", Range("sum", next_(), previous(), X, TIMELINE, fallback=Const(0)), by=("product",)
                        ),
                        0,
                    )
                ),
                MAXIMIZE_X,
                id="reversed",
            ),
            pytest.param(
                f"max(max(from previous to previous: x) {TL}) by (t.product) >= 7",
                clause(ge(reduce("max", Range("max", previous(), previous(), X, TIMELINE), by=("product",)), 7)),
                MINIMIZE_X,
                id="max-of-a-range",
            ),
            pytest.param(
                f"sum(x + sum(from previous to previous: t.v) {TL}) by (t.product) <= 12",
                clause(
                    le(reduce("sum", X + Range("sum", previous(), previous(), Col("v"), TIMELINE), by=("product",)), 12)
                ),
                MAXIMIZE_X,
                id="a-range-over-data",
            ),
        ],
    )
    def test_a_range_that_reads_nothing_drops_its_member(self, decidb_cli, scope_solver, clause_sql, body, objective):
        """A range reads nothing where every position it requests is missing, where `all`
        meets a missing one, or where its first end comes after its last: the member it
        stands in is dropped there."""
        _judged(
            decidb_cli,
            scope_solver,
            _edge(clause_sql, f"{_sense(objective)} sum(x)"),
            table_rows(EDGE, EDGE_ROWS),
            [Decision("x")],
            [CAP, body],
            objective,
        )

    @pytest.mark.parametrize(
        "clause_sql, body",
        [
            pytest.param(
                f"sum(per t.product: max(at(previous: x) {TL}) by (t.product)) <= 8",
                le(reduce("sum", reduce("max", PREV_X, by=("product",)), per=("product",)), 8),
                id="nested-max",
            ),
            pytest.param(
                f"per t.product: sum(per t.period: sum(at(previous: x) {TL}) by (t.product, t.period)) "
                "by (t.product) <= 6",
                le(reduce("sum", reduce("sum", PREV_X, by=("product", "period")), per=("period",), by=("product",)), 6),
                id="nested-sum",
            ),
            pytest.param(
                f"x <= avg(per t.product: min(at(next: x) {TL}) by (t.product)) + 2",
                le(X, reduce("avg", reduce("min", NEXT_X, by=("product",)), per=("product",)) + 2),
                id="average-of-nested-minimums",
            ),
        ],
    )
    def test_an_absent_nested_reducer_drops_the_member_reading_it(self, decidb_cli, scope_solver, clause_sql, body):
        """C's inner reducer reads nothing, so the outer one drops the member it would be;
        the outer one is present wherever another product's inner one is."""
        per = ("product",) if clause_sql.startswith("per t.product") else ()
        scoped = clause(body, per=per) if per else clause(body)
        _judged(
            decidb_cli,
            scope_solver,
            _edge(clause_sql),
            table_rows(EDGE, EDGE_ROWS),
            [Decision("x")],
            [CAP, scoped],
            MAXIMIZE_X,
        )

    def test_a_dropped_member_costs_nothing(self, decidb_cli, tmp_path):
        """Deck example 3 over five rows of two products: a member is dropped by its frame's
        NULL test (D84), so each product is one row over its decisions alone, beside the
        five rows' decisions (their caps are a column box) -- and a product whose every
        member is dropped (C, one period) has no row."""
        rows = EDGE_ROWS[:5]
        sql = _edge(f"per t.product: sum(at(previous: x) {TL}) by (t.product) <= 4", rows=rows)
        counts = dump_counts(decidb_cli.dump_model(sql, tmp_path / "model.dump"))
        assert counts == {"num_vars": 5, "num_rows": 2}, counts
        sql = _edge(f"per t.product: sum(at(previous: x) {TL}) by (t.product) <= 4", rows=EDGE_ROWS)
        counts = dump_counts(decidb_cli.dump_model(sql, tmp_path / "model.dump"))
        assert counts == {"num_vars": 6, "num_rows": 2}, counts


# ---------------------------------------------------------------------------
# A frame under ABS or norm inside a reducer
# ---------------------------------------------------------------------------


SINGLE = ("id", "period", "v", "w")
SINGLE_ROWS = ((1, 1, 4, 2), (2, 2, 6, None), (3, 3, 1, 3), (4, 4, 5, 1))
LINE = Over("period")
#: `x` within one of each period's value: the clauses of a smoothing objective's case.
BAND = "band"


def _single(clause_sql, objective="MAXIMIZE sum(x)", rows=SINGLE_ROWS):
    return f"""SELECT id, x {table('t', SINGLE, rows)} DECIDE x(INT)
        SUCH THAT x <= 9 AND {clause_sql} {objective} ORDER BY id"""


class TestUnderAbs:
    @pytest.mark.parametrize(
        "mode_cli, clause_sql, objective_sql, body, objective",
        on_highs_too(
            [
                pytest.param(
                    "sum(abs(x - at(previous: x) over (t.period))) <= 3",
                    "MAXIMIZE sum(x)",
                    le(reduce("sum", Abs(X - At(previous(), X, LINE))), 3),
                    MAXIMIZE_X,
                    id="sum-abs-bound",
                ),
                pytest.param(
                    "x >= t.v AND x <= t.v + 1",
                    "MINIMIZE sum(abs(x - at(previous: x) over (t.period)))",
                    BAND,
                    Objective(ObjSense.MINIMIZE, reduce("sum", Abs(X - At(previous(), X, LINE)))),
                    id="smoothing-objective",
                ),
                pytest.param(
                    "norm(x - at(previous: x) over (t.period), 1) <= 4",
                    "MAXIMIZE sum(x)",
                    le(reduce("sum", Abs(X - At(previous(), X, LINE))), 4),
                    MAXIMIZE_X,
                    id="norm-1",
                ),
                pytest.param(
                    "x >= t.v AND x <= t.v + 1",
                    "MINIMIZE norm(x - at(previous: x) over (t.period), 1)",
                    BAND,
                    Objective(ObjSense.MINIMIZE, reduce("sum", Abs(X - At(previous(), X, LINE)))),
                    id="norm-1-objective",
                ),
                pytest.param(
                    "norm(x - at(next: x) over (t.period), 'inf') <= 2",
                    "MAXIMIZE sum(x)",
                    le(reduce("max", Abs(X - At(next_(), X, LINE))), 2),
                    MAXIMIZE_X,
                    id="norm-inf",
                ),
                pytest.param(
                    "x >= t.v AND x <= t.v + 1",
                    "MINIMIZE norm(x - at(next: x) over (t.period), 'inf')",
                    BAND,
                    Objective(ObjSense.MINIMIZE, reduce("max", Abs(X - At(next_(), X, LINE)))),
                    id="norm-inf-objective",
                ),
                pytest.param(
                    "sum(abs(x - at(previous: t.v) over (t.period))) <= 5",
                    "MAXIMIZE sum(x)",
                    le(reduce("sum", Abs(X - At(previous(), Col("v"), LINE))), 5),
                    MAXIMIZE_X,
                    id="a-data-frame-under-abs",
                ),
                pytest.param(
                    "sum(abs(x - at(previous: x) over (t.period))) >= 6",
                    "MINIMIZE sum(x)",
                    ge(reduce("sum", Abs(X - At(previous(), X, LINE))), 6),
                    MINIMIZE_X,
                    id="sum-abs-pushed-up",
                ),
                pytest.param(
                    "max(abs(x - at(previous: x) over (t.period))) <= 2",
                    "MAXIMIZE sum(x)",
                    le(reduce("max", Abs(X - At(previous(), X, LINE))), 2),
                    MAXIMIZE_X,
                    id="max-abs",
                ),
                pytest.param(
                    "sum(when t.w is not null: abs(x - at(next: x) over (t.period))) <= 2",
                    "MAXIMIZE sum(x)",
                    le(reduce("sum", Abs(X - At(next_(), X, LINE)), when=lambda r: r["w"] is not None), 2),
                    MAXIMIZE_X,
                    id="abs-under-its-own-when",
                ),
            ],
            {"sum-abs-pushed-up"},
        ),
        indirect=["mode_cli"],
    )
    def test_the_member_and_the_rows_defining_it_go_together(
        self, scope_solver, mode_cli, clause_sql, objective_sql, body, objective
    ):
        """The first period has no previous one, so `abs(x1 - x0)` is no member: the ABS
        auxiliary standing for it is defined nowhere and read by nothing, where with `else
        0` it would be `abs(x1)`."""
        bodies = [ge(X, Col("v")), le(X, Col("v") + 1)] if body == BAND else [body]
        _judged(
            mode_cli,
            scope_solver,
            _single(clause_sql, objective_sql),
            table_rows(SINGLE, SINGLE_ROWS),
            [Decision("x")],
            [CAP] + [clause(b) for b in bodies],
            objective,
        )

    def test_an_l0_norm_counts_the_members_left(self, decidb_cli):
        """`norm(e, 0)` counts the members where `e` is not 0, and the first period is no
        member: with caps 4, 6, 1, 5 and at most one change, the third period's cap of 1
        forces the change into the second or third member. Were the first period a member
        `x1 - 0`, it would be a change of its own. Judged by enumeration, which a count of
        nonzeros needs."""
        sql = _single("x <= t.v AND norm(x - at(previous: x) over (t.period), 0) <= 1")
        result = decidb_cli.execute_raw(sql)
        assert result.returncode == 0 and not result.stderr.strip(), result.stderr
        caps = [min(9, row[2]) for row in SINGLE_ROWS]
        domains = {f"x{i}": range(cap + 1) for i, cap in enumerate(caps)}

        def changes(a):
            return sum(a[f"x{i}"] != a[f"x{i - 1}"] for i in range(1, len(caps)))

        judge_rows(answer(decidb_cli, sql), domains, lambda a: changes(a) <= 1, lambda a: sum(a.values()))

    def test_a_reducer_under_abs_whose_frame_cannot_miss_is_read(self, decidb_cli, scope_solver):
        """With an `else`, the reducer under `abs` reads a member at every period, so it is
        present in every product and the sum reads it at each row."""
        inner = reduce("max", At(previous(), X, TIMELINE, fallback=Const(0)), by=("product",))
        body = ge(reduce("sum", Abs(X - inner)), 20)
        sql = _edge(f"sum(abs(x - max(at(previous else 0: x) {TL}) by (t.product))) >= 20", "MINIMIZE sum(x)")
        _judged(
            decidb_cli, scope_solver, sql, table_rows(EDGE, EDGE_ROWS), [Decision("x")], [CAP, clause(body)], MINIMIZE_X
        )

    @pytest.mark.parametrize(
        "inner_sql, inner",
        [
            pytest.param(
                f"max(at(previous: x) {TL}) by (t.product)",
                reduce("max", At(previous(), X, TIMELINE), by=("product",)),
                id="a-frame-in-the-reducer",
            ),
            pytest.param(
                f"sum(per t.period: max(at(previous: x) {TL}) by (t.product, t.period)) by (t.product)",
                reduce(
                    "sum",
                    reduce("max", At(previous(), X, TIMELINE), by=("product", "period")),
                    per=("period",),
                    by=("product",),
                ),
                id="a-frame-nested-deeper",
            ),
        ],
    )
    def test_an_absent_reducer_under_abs_drops_its_member(self, decidb_cli, scope_solver, inner_sql, inner):
        """C's only period has no previous one, so the reducer under `abs` has no member for
        C and no value there: the `abs` auxiliary standing for C's member has none either,
        and the sum around it drops that member (D87, D88), as the oracle reads it."""
        body = le(reduce("sum", Abs(X - inner)), 30)
        sql = _edge(f"sum(abs(x - {inner_sql})) <= 30")
        _judged(
            decidb_cli, scope_solver, sql, table_rows(EDGE, EDGE_ROWS), [Decision("x")], [CAP, clause(body)], MAXIMIZE_X
        )

    @pytest.mark.parametrize(
        "read, first_demand, oracle_read",
        [
            pytest.param("t.d", "NULL", Col("d"), id="a-null-column"),
            pytest.param(
                "at(previous: t.d) over (t.p)", "5", At(previous(), Col("d"), Over("p")), id="a-missing-position"
            ),
        ],
    )
    def test_a_null_under_abs_skips_the_instance(self, decidb_cli, scope_solver, read, first_demand, oracle_read):
        """Row 1 reads no value under `abs` -- a NULL demand, or a previous period it does not
        have -- so `abs(x - ...)` has none, and the comparison reading it skips that instance
        (D67, D88): x1 keeps its cap of 9, and x2 is held to 5. The auxiliary had been left
        free, so row 1 read `x1 <= 5`."""
        sql = f"""SELECT id, x FROM (VALUES (1, 1, {first_demand}), (2, 2, 5)) t(id, p, d) DECIDE x(REAL)
            SUCH THAT x <= 9 AND abs(x - {read}) + x <= 5 MAXIMIZE sum(x) ORDER BY id"""
        rows = table_rows(("id", "p", "d"), ((1, 1, None if first_demand == "NULL" else 5), (2, 2, 5)))
        clauses = [CAP, clause(le(Abs(X - oracle_read) + X, 5))]
        _judged(decidb_cli, scope_solver, sql, rows, REAL_X, clauses, MAXIMIZE_X)

    @pytest.mark.parametrize("bound, feasible", [(8, False), (2, True)])
    def test_a_reducer_emptied_by_its_when_under_abs(self, decidb_cli, scope_solver, bound, feasible):
        """Group b keeps no row for `max(when t.c: x)`, so it has no value, and nor has the
        `abs` of rows 3 and 4: the sum reads rows 1 and 2 alone, |x1 - m| + |x2 - m| with m
        their maximum. It cannot reach 8 with every x at most 5, and reaches 2 at x2 = 2. The
        auxiliaries of rows 3 and 4 had been left free, so any bound held with every x 0."""
        sql = f"""SELECT id, x FROM (VALUES (1, 'a', TRUE), (2, 'a', TRUE), (3, 'b', FALSE), (4, 'b', FALSE))
            t(id, g, c) DECIDE x(REAL) SUCH THAT x <= 5 AND sum(abs(x - max(when t.c: x) by (t.g))) >= {bound}
            MINIMIZE sum(x) ORDER BY id"""
        result = decidb_cli.execute_raw(sql)
        rows = table_rows(("id", "g", "c"), ((1, "a", True), (2, "a", True), (3, "b", False), (4, "b", False)))
        largest = reduce("max", X, when=lambda row: row["c"], by=("g",))
        clauses = [clause(le(X, 5)), clause(ge(reduce("sum", Abs(X - largest)), bound))]
        model = AnrModel(rows, REAL_X)
        oracle = model.solve(scope_solver, clauses, MINIMIZE_X)
        if not feasible:
            assert re.search(INFEASIBLE, result.stderr), result.stderr
            assert oracle.status == SolverStatus.INFEASIBLE, oracle.status
            return
        # The oracle's `abs` of a reducer is a MIP: its optimum is within its own gap.
        assert oracle.status == SolverStatus.OPTIMAL, oracle.status
        reached = judge_language(model, answer(decidb_cli, sql), clauses, MINIMIZE_X)
        assert reached == pytest.approx(oracle.objective, abs=ORACLE_GAP)

    def test_a_square_beside_the_frame_goes_with_its_member(self, decidb_cli_gurobi, oracle_solver):
        """`sum(power(x, 2) + at(previous: t.v))`: the frame's NULL test drops the whole
        member, its square included, so the row reads the squares of A2, A3 and B2 and the
        values 4, 6 and 7 they read. A quadratic row needs Gurobi."""
        sql = _edge(f"sum(power(x, 2) + at(previous: t.v) {TL}) <= 90")
        result = decidb_cli_gurobi.execute_raw(sql)
        assert result.returncode == 0 and not result.stderr.strip(), result.stderr
        rows, cols = decidb_cli_gurobi.execute(sql)
        # Rows 2, 3 and 5 read rows 1, 2 and 4; rows 1, 4 and 6 have no previous period.
        previous_row = {2: 1, 3: 2, 5: 4}
        oracle_solver.create_model("square_beside_a_frame")
        for row in EDGE_ROWS:
            oracle_solver.add_variable(f"x_{row[0]}", VarType.INTEGER, lb=0.0, ub=9.0)
        read = sum(EDGE_ROWS[r - 1][3] for r in previous_row.values())
        squares = {(f"x_{i}", f"x_{i}"): 1.0 for i in previous_row}
        oracle_solver.add_quadratic_constraint({}, squares, "<=", 90.0 - read, name="members")
        oracle_solver.set_objective({f"x_{row[0]}": 1.0 for row in EDGE_ROWS}, ObjSense.MAXIMIZE)
        oracle = oracle_solver.solve()
        assert oracle.status == SolverStatus.OPTIMAL
        judge_against_oracle(rows, cols, oracle, by_template({"x": "x_{id}"}), tolerance=SOLVER)


# ---------------------------------------------------------------------------
# The objective
# ---------------------------------------------------------------------------


class TestObjective:
    @pytest.mark.parametrize(
        "clause_sql, objective_sql, extra, objective",
        [
            pytest.param(
                "x <= t.v",
                f"MAXIMIZE sum(at(previous: x) {TL})",
                le(X, Col("v")),
                Objective(ObjSense.MAXIMIZE, reduce("sum", PREV_X)),
                id="sum",
            ),
            pytest.param(
                "x >= t.w",
                f"MINIMIZE avg(at(next: x) {TL})",
                ge(X, Col("w")),
                Objective(ObjSense.MINIMIZE, reduce("avg", NEXT_X)),
                id="avg",
            ),
            pytest.param(
                "x <= t.v",
                f"MAXIMIZE min(at(previous: x) {TL})",
                le(X, Col("v")),
                Objective(ObjSense.MAXIMIZE, reduce("min", PREV_X)),
                id="min",
            ),
            pytest.param(
                "x <= t.v",
                f"MAXIMIZE sum(per t.product: min(at(previous: x) {TL}) by (t.product))",
                le(X, Col("v")),
                Objective(ObjSense.MAXIMIZE, reduce("sum", reduce("min", PREV_X, by=("product",)), per=("product",))),
                id="nested",
            ),
            pytest.param(
                "x >= t.w",
                f"MINIMIZE max(at(first: x) {TL}) + sum(x)",
                ge(X, Col("w")),
                Objective(ObjSense.MINIMIZE, reduce("max", At(FIRST, X, TIMELINE)) + reduce("sum", X)),
                id="composed-max-with-a-frame",
            ),
            pytest.param(
                "x <= t.v",
                f"MAXIMIZE min(at(last: x) {TL}) + sum(x)",
                le(X, Col("v")),
                Objective(ObjSense.MAXIMIZE, reduce("min", At(LAST, X, TIMELINE)) + reduce("sum", X)),
                id="composed-min-with-a-frame",
            ),
        ],
    )
    def test_the_objective_reads_the_members_left(
        self, scope_solver, decidb_cli, clause_sql, objective_sql, extra, objective
    ):
        _judged(
            decidb_cli,
            scope_solver,
            _edge(clause_sql, objective_sql),
            table_rows(EDGE, EDGE_ROWS),
            [Decision("x")],
            [CAP, clause(extra)],
            objective,
        )

    @pytest.mark.parametrize(
        "objective_sql, objective",
        [
            pytest.param(
                f"MAXIMIZE sum(at(previous: x) {TL})", Objective(ObjSense.MAXIMIZE, reduce("sum", PREV_X)), id="alone"
            ),
            pytest.param(
                f"MAXIMIZE min(at(previous: x) {TL}) + sum(x)",
                Objective(ObjSense.MAXIMIZE, reduce("min", PREV_X) + reduce("sum", X)),
                id="composed",
            ),
        ],
    )
    def test_an_objective_reducer_left_with_no_member_is_dropped(
        self, decidb_cli, scope_solver, objective_sql, objective
    ):
        """Every product has one period: the objective's reducer reads nothing, so it is
        NULL, and an objective term holding it is dropped (D68, D84)."""
        rows = ((1, "A", 1, 4, 2), (2, "B", 1, 6, 1))
        _judged(
            decidb_cli,
            scope_solver,
            _edge("x <= t.v", objective_sql, rows=rows),
            table_rows(EDGE, rows),
            [Decision("x")],
            [CAP, clause(le(X, Col("v")))],
            objective,
        )


# ---------------------------------------------------------------------------
# Composition
# ---------------------------------------------------------------------------


class TestComposition:
    @pytest.mark.parametrize(
        "clause_sql, body, objective",
        [
            pytest.param(
                f"sum(per t.product: max(at(previous else 0: x) {TL}) by (t.product)) <= 10",
                le(
                    reduce(
                        "sum",
                        reduce("max", At(previous(), X, TIMELINE, fallback=Const(0)), by=("product",)),
                        per=("product",),
                    ),
                    10,
                ),
                MAXIMIZE_X,
                id="a-frame-inside-a-nested-operand",
            ),
            pytest.param(
                f"at(previous else 0: x) {TL} + sum(per t.product: max(x) by (t.product)) <= 14",
                le(
                    At(previous(), X, TIMELINE, fallback=Const(0))
                    + reduce("sum", reduce("max", X, by=("product",)), per=("product",)),
                    14,
                ),
                MAXIMIZE_X,
                id="a-nested-reducer-beside-a-frame",
            ),
            pytest.param(
                f"abs(x - sum(from previous to next: x) {TL}) <= 3",
                le(Abs(X - Range("sum", previous(), next_(), X, TIMELINE)), 3),
                MAXIMIZE_X,
                id="abs-over-a-range-sum",
            ),
            pytest.param(
                f"norm(x - at(previous else 0: x) {TL}, 1) <= 8",
                le(reduce("sum", Abs(X - At(previous(), X, TIMELINE, fallback=Const(0)))), 8),
                MAXIMIZE_X,
                id="norm-under-a-bound",
            ),
            pytest.param(
                f"max(at(first: x) {TL}) + sum(x) <= 20",
                le(reduce("max", At(FIRST, X, TIMELINE)) + reduce("sum", X), 20),
                MAXIMIZE_X,
                id="a-frame-in-a-composed-max",
            ),
            pytest.param(
                f"min(at(last: x) {TL}) - sum(x) >= -25",
                ge(reduce("min", At(LAST, X, TIMELINE)) - reduce("sum", X), -25),
                MAXIMIZE_X,
                id="a-frame-in-a-composed-min",
            ),
            pytest.param(
                f"max(at(previous else 9: x) {TL}) + sum(x) <= 20",
                le(reduce("max", At(previous(), X, TIMELINE, fallback=Const(9))) + reduce("sum", X), 20),
                MAXIMIZE_X,
                id="a-fallback-in-a-composed-max",
            ),
        ],
    )
    def test_frames_compose(self, scope_solver, decidb_cli, clause_sql, body, objective):
        _judged(
            decidb_cli,
            scope_solver,
            _edge(clause_sql),
            table_rows(EDGE, EDGE_ROWS),
            [Decision("x")],
            [CAP, clause(body)],
            objective,
        )

    def test_frames_under_per_with_a_by_reducer(self, decidb_cli, scope_solver):
        """`per t.product` reads one timeline per class (D75): its `last` is one value there."""
        body = le(reduce("sum", X, by=("product",)), At(LAST, Col("v"), TIMELINE) + 8)
        _judged(
            decidb_cli,
            scope_solver,
            _edge(f"per t.product: sum(x) by (t.product) <= at(last: t.v) {TL} + 8"),
            table_rows(EDGE, EDGE_ROWS),
            [Decision("x")],
            [CAP, clause(body, per=("product",))],
            MAXIMIZE_X,
        )

    def test_variants_and_frames(self, decidb_cli, scope_solver):
        """F3's depots, each shipment with its period in its depot: per depot, one instance
        per region and position its rows read (D70, D82), each bounding the region's
        shipments and the depot's previous shipment; a depot's first period has none."""
        columns = F3_COLUMNS + ("period",)
        data = (
            (F3_DATA[0] + (1,)),
            (F3_DATA[1] + (2,)),
            (F3_DATA[2] + (3,)),
            (F3_DATA[3] + (4,)),
            (F3_DATA[4] + (1,)),
            (F3_DATA[5] + (2,)),
        )
        body = le(
            reduce("sum", SHIP, by=("region",)) + At(previous(), SHIP, Over("period", within=("depotID",))), Col("lim")
        )
        sql = f"""SELECT shipment, ship {table('P', columns, data)} DECIDE ship(INT)
            SUCH THAT ship <= 40 AND per P.depotID: sum(ship) by (P.region)
                + at(previous: ship) over (P.period within P.depotID) <= P.lim
            MAXIMIZE sum(ship) ORDER BY shipment"""
        _judged(
            decidb_cli,
            scope_solver,
            sql,
            table_rows(columns, data),
            [Decision("ship")],
            [clause(le(SHIP, 40)), clause(body, per=("depotID",))],
            Objective(ObjSense.MAXIMIZE, reduce("sum", SHIP)),
        )

    def test_a_frame_over_duplicate_joined_rows(self, decidb_cli, scope_solver):
        """Each product's period joins two warehouses, so every position holds two rows; a
        decision keyed by the product's period reads one instance there, and a frame over
        it one linear form (D73)."""
        periods = (("A", 1, 4), ("A", 2, 6), ("A", 3, 1), ("B", 1, 7), ("B", 2, 3))
        warehouses = (("A", "w1"), ("A", "w2"), ("B", "w1"), ("B", "w3"))
        sql = f"""SELECT T.product, T.period, W.warehouse, x
            FROM {values(periods, 'T', ('product', 'period', 'v'))} JOIN
                 {values(warehouses, 'W', ('product', 'warehouse'))} USING (product)
            DECIDE per T: x(INT)
            SUCH THAT x <= T.v + 3 AND at(previous: x) over (T.period within T.product) <= x
            MAXIMIZE sum(per T: x) ORDER BY T.product, T.period, W.warehouse"""
        joined = [
            {"product": p, "period": t, "v": v, "warehouse": w} for p, t, v in periods for q, w in warehouses if q == p
        ]
        joined.sort(key=lambda r: (r["product"], r["period"], r["warehouse"]))
        decision = Decision("x", key=("product", "period", "v"))
        clauses = [clause(le(X, Col("v") + 3)), clause(le(At(previous(), X, Over("period", within=("product",))), X))]
        objective = Objective(ObjSense.MAXIMIZE, reduce("sum", X, per=("product", "period", "v")))
        _judged(decidb_cli, scope_solver, sql, joined, [decision], clauses, objective)


# ---------------------------------------------------------------------------
# Defects found composing frames
# ---------------------------------------------------------------------------


class TestDefects:
    @pytest.mark.parametrize("objective", [MAXIMIZE_X, MINIMIZE_X], ids=["maximize", "minimize"])
    def test_a_skipped_instance_keeps_a_reducers_members(self, scope_solver, decidb_cli, objective):
        """`sum(abs(x - 3)) + at(previous: x) <= 4`: the first period is no instance, but
        `abs(x1 - 3)` is still a member of the sum the other instances read. Phase 4 skipped
        the rows defining it with the instance, and answered x = (4, 3, 3)."""
        rows = ((1, 1, 4, 2), (2, 2, 6, 1), (3, 3, 1, 3))
        body = le(reduce("sum", Abs(X - 3)) + At(previous(), X, LINE), 4)
        sql = _single(
            "x >= 0 AND sum(abs(x - 3)) + at(previous: x) over (t.period) <= 4",
            f"{_sense(objective)} sum(x)",
            rows=rows,
        )
        _judged(
            decidb_cli,
            scope_solver,
            sql,
            table_rows(SINGLE, rows),
            [Decision("x")],
            [CAP, clause(body)],
            objective,
        )

    def test_a_skipped_instance_keeps_a_products_rows(self, decidb_cli):
        """The same for a Boolean product inside the sum: its rows define each member.
        With b fixed to 1, sum(b * x) is sum(x), and the instances of periods 2 and 3 hold
        sum(x) + x1 <= 4 and sum(x) + x2 <= 4. Judged by enumeration."""
        rows = ((1, 1, 4, 2), (2, 2, 6, 1), (3, 3, 1, 3))
        sql = f"""SELECT id, x, b {table('t', SINGLE, rows)} DECIDE x(INT), b(BOOL)
            SUCH THAT x <= 9 AND b >= 1 AND sum(b * x) + at(previous: x) over (t.period) <= 4
            MAXIMIZE sum(x) ORDER BY id"""
        result = decidb_cli.execute_raw(sql)
        assert result.returncode == 0 and not result.stderr.strip(), result.stderr
        domains = {**{f"x{i}": range(10) for i in range(3)}, **{f"b{i}": range(2) for i in range(3)}}

        def feasible(a):
            total = sum(a[f"b{i}"] * a[f"x{i}"] for i in range(3))
            # Periods 2 and 3 read the previous period's x; period 1 has none, so its instance is skipped.
            return all(a[f"b{i}"] >= 1 for i in range(3)) and all(total + a[f"x{i - 1}"] <= 4 for i in (1, 2))

        judge_rows(answer(decidb_cli, sql), domains, feasible, lambda a: sum(a[f"x{i}"] for i in range(3)))

    @BOTH_SOLVERS
    @pytest.mark.parametrize(
        "clause_sql, body, objective",
        [
            pytest.param(
                "sum(abs(x - at(last: x) over (t.period))) >= 3",
                ge(reduce("sum", Abs(X - At(LAST, X, LINE))), 3),
                MINIMIZE_X,
                id="a-read-of-the-row-itself",
            ),
            pytest.param(
                "abs(x - at(previous else 50: x) over (t.period)) >= 1",
                ge(Abs(X - At(previous(), X, LINE, fallback=Const(50))), 1),
                MAXIMIZE_X,
                id="an-else-beyond-the-box",
            ),
            pytest.param(
                "min(abs(x - at(previous else 20: x) over (t.period))) >= 2",
                ge(reduce("min", Abs(X - At(previous(), X, LINE, fallback=Const(20)))), 2),
                MAXIMIZE_X,
                id="an-else-under-a-pinned-min",
            ),
        ],
    )
    def test_an_exact_abs_reads_its_argument_whole(self, scope_solver, mode_cli, clause_sql, body, objective):
        """An ABS pinned exactly (pushed up, or under a MIN pushed down) states its argument
        as a row and its auxiliary's Big-M off its reach. The last period's `x - at(last: x)`
        names one column twice, which Gurobi refused as a row; and an `else` read as data is
        a term of no decision, which the native row and the Big-M left out, so `|x1 - 50|`
        was read as `|x1|` and the query called infeasible (phase 4)."""
        rows = ((1, 1, 4, 2), (2, 2, 6, 1), (3, 3, 1, 3))
        _judged(
            mode_cli,
            scope_solver,
            _single(clause_sql, f"{_sense(objective)} sum(x)", rows=rows),
            table_rows(SINGLE, rows),
            [Decision("x")],
            [CAP, clause(body)],
            objective,
        )

    def test_two_frames_on_one_payload_are_two_values(self, decidb_cli, scope_solver):
        """`at(previous: t.v)` and `at(next: t.v)` differ only in their frame, which an
        expression comparison did not see: the two sums' NULL tests read as one, their `x`
        terms merged under the first, and x1 + 2 x2 + x3 + x4 + x5 <= 13 was stated as
        2 x2 + 2 x3 + 2 x5 <= 13."""
        body = le(
            reduce("sum", X + At(previous(), Col("v"), TIMELINE)) + reduce("sum", X + At(next_(), Col("v"), TIMELINE)),
            40,
        )
        sql = _edge(f"sum(x + at(previous: t.v) {TL}) + sum(x + at(next: t.v) {TL}) <= 40")
        _judged(
            decidb_cli, scope_solver, sql, table_rows(EDGE, EDGE_ROWS), [Decision("x")], [CAP, clause(body)], MAXIMIZE_X
        )

    @pytest.mark.parametrize(
        "clause_sql, body, objective",
        [
            pytest.param(
                "avg(per t.product: min(when t.period > 1: x) by (t.product)) <= 3",
                le(
                    reduce("avg", reduce("min", X, when=lambda r: r["period"] > 1, by=("product",)), per=("product",)),
                    3,
                ),
                MAXIMIZE_X,
                id="avg-divides-by-the-groups-left",
            ),
            pytest.param(
                "min(per t.product: max(when t.period > 1: x) by (t.product)) >= 2",
                ge(
                    reduce("min", reduce("max", X, when=lambda r: r["period"] > 1, by=("product",)), per=("product",)),
                    2,
                ),
                MINIMIZE_X,
                id="min-reads-no-zero",
            ),
        ],
    )
    def test_a_nested_reducer_over_no_row_drops_its_member(self, decidb_cli, scope_solver, clause_sql, body, objective):
        """C keeps no row of the inner reducer, which is NULL there (D68), and the outer one
        skips that member as it skips any NULL (D67). Its helper stood at 0 instead: the
        average divided by three, and the minimum read the 0."""
        _judged(
            decidb_cli,
            scope_solver,
            _edge(clause_sql, f"{_sense(objective)} sum(x)"),
            table_rows(EDGE, EDGE_ROWS),
            [Decision("x")],
            [CAP, clause(body)],
            objective,
        )

    def test_abs_inside_a_reducer_reads_only_its_rows(self, scope_solver, decidb_cli):
        """`sum(when t.w is not null: abs(x - t.w))` reads `w` only where it is not NULL:
        the rows standing for each `abs` are the reducer's own, not every row its clause
        keeps, where a NULL `w` raised an error."""
        body = le(reduce("sum", Abs(X - Col("w")), when=lambda r: r["w"] is not None), 3)
        sql = _single("sum(when t.w is not null: abs(x - t.w)) <= 3")
        _judged(
            decidb_cli,
            scope_solver,
            sql,
            table_rows(SINGLE, SINGLE_ROWS),
            [Decision("x")],
            [CAP, clause(body)],
            MAXIMIZE_X,
        )


def test_explain_prints_the_clause_as_written(decidb_cli):
    """A dropped member is a NULL test, no rewrite: EXPLAIN prints the clause as written."""
    result = decidb_cli.execute_raw("EXPLAIN " + _edge(f"sum(at(previous: x) {TL}) by (t.product) <= 4"))
    assert result.returncode == 0, result.stderr
    text = "".join(result.stdout.split()).replace("│", "")
    assert "".join(f"sum(at(previous:x){TL})by(t.product)<=4".split()) in text, result.stdout
    assert "helper" not in text, result.stdout
    assert_no_internal_leak(result, "EXPLAIN of a reducer whose members a frame drops")


WHEN_ROWS = ((1, False, "a"), (2, True, "a"), (3, False, "b"), (4, True, "b"))
_clause = clause


def _cap(bound):
    return _clause(le(X, bound))


#: The same rows led by a kept row: group a starts with a kept row, group b with a rejected one.
KEPT_FIRST = WHEN_ROWS[1:] + WHEN_ROWS[:1]


class TestAnAbsUnderAWhen:
    """`abs` of a reducer inside another reducer's `when`: the auxiliary has no value on a row the `when` rejects (D88),
    so its definition stands on a row where it has one, whichever comes first. The oracle judges each answer."""

    @pytest.mark.parametrize(
        "rows, clause, body",
        [
            # |x2 + x4| counts once per kept row, twice: x2 + x4 <= 2, and the rejected rows hold 5 each.
            pytest.param(
                WHEN_ROWS,
                "sum(when t.p: abs(sum(x))) <= 4",
                le(reduce("sum", Abs(reduce("sum", X)), when=lambda row: row["p"]), 4),
                id="rejected-first-sum-of-abs-of-a-sum",
            ),
            pytest.param(
                KEPT_FIRST,
                "sum(when t.p: abs(sum(x))) <= 4",
                le(reduce("sum", Abs(reduce("sum", X)), when=lambda row: row["p"]), 4),
                id="kept-first-sum-of-abs-of-a-sum",
            ),
            # Each group's kept row reads its own sum: x2 + x4 <= 4. The rows lead each group with either kind of row.
            pytest.param(
                KEPT_FIRST,
                "sum(when t.p: abs(sum(x) by (t.g))) <= 4",
                le(reduce("sum", Abs(reduce("sum", X, by=("g",))), when=lambda row: row["p"]), 4),
                id="kept-first-by-key",
            ),
            # The first row is rejected, so the definition skips it.
            pytest.param(
                WHEN_ROWS,
                "max(when t.p: abs(sum(x))) <= 4",
                le(reduce("max", Abs(reduce("sum", X)), when=lambda row: row["p"]), 4),
                id="rejected-first-max-of-abs",
            ),
        ],
    )
    def test_the_definition_stands_whichever_row_comes_first(self, decidb_cli, scope_solver, rows, clause, body):
        sql = f"""SELECT id, x {table('t', ('id', 'p', 'g'), rows)} DECIDE x(REAL)
            SUCH THAT x <= 5 AND {clause} MAXIMIZE sum(x) ORDER BY id"""
        model_rows = table_rows(("id", "p", "g"), sorted(rows))
        _judged(decidb_cli, scope_solver, sql, model_rows, REAL_X, [_cap(5), _clause(body)], MAXIMIZE_X)

    def test_explain_prints_a_row_a_rewrite_added(self, decidb_cli):
        """The definition's own `per` wrapper was never written, so it prints no key. A plain EXPLAIN reads no row."""
        sql = f"""EXPLAIN SELECT id, x {table('t', ('id', 'p', 'g'), WHEN_ROWS)} DECIDE x(REAL)
            SUCH THAT x <= 5 AND sum(when t.p: abs(sum(x))) <= 4 MAXIMIZE sum(x)"""
        result = decidb_cli.execute_raw(sql)
        assert_no_internal_leak(result, "EXPLAIN of a row a rewrite added")
        assert result.returncode == 0, result.stderr
