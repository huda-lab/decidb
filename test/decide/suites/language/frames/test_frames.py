"""Frame selectors (language/guide.md §5.6).

A frame reads a payload at a position of the anchor row's timeline: ``at(F [else v]: e)
over (S [desc] [cyclic] [within K])`` for one position, ``agg(from F1 to F2 [every d]
[else v | all]: e) over (...)`` for several. Every spelling parses, binds and is
formulated. ``TestSyntax`` holds the parse, bind and echo contract and every refusal of
D80; ``TestPoint`` and ``TestRange`` run every point and range fixture of ``suites/language/cases.py``,
the deck's examples and the DeQL comparison through DeciDB, each judged by
``testkit/oracle/language.py``, which reads no SQL. A frame with nothing to read is no value (D84): the
comparison's instance is skipped, the member dropped, the objective's term dropped; a range
skips a NULL it reads, as SQL's aggregate does. A frame on the bound side of a clause over groups, or inside a
reducer of a bound, is not supported yet (F19, F21). The exact parse errors are
``test/decidb/test_frame_parser.test``'s, the round trips ``test_decidb_plan_serialization.cpp``'s.

Cites: guide §5.6, D5, D68, D72, D73, D75, D77, D78, D79, D80, D82, D84, D85, D86, D89, D99.
"""

import datetime
import math
import re

import pytest

from suites.language.cases import CASES, F2_CYCLIC, F2_DESC, F2_NEXT, F2_PREVIOUS, F18_CAP_KEPT
from testkit.oracle.language import (
    FIRST,
    GLOBAL,
    LAST,
    PER_ROW,
    Abs,
    AnrModel,
    At,
    Col,
    Const,
    Decision,
    Finite,
    Objective,
    Over,
    Range,
    ScopeError,
    Var,
    clause,
    eq,
    ge,
    le,
    ne,
    next_,
    previous,
    reduce,
)
from suites.diagnose.relation import rows as diagnose_rows
from suites.diagnose.relation import run as run_diagnose
from testkit.harness.config import scaled
from testkit.harness.ledger import CountedWarnings, missing_data
from testkit.harness.output import assert_no_internal_leak
from suites.language.scope_cases import (
    answer,
    dump_counts,
    scope_solver,
    table,
    table_rows,
    values,
)  # noqa: F401 -- fixture
from testkit.oracle.model import ObjSense, SolverStatus, VarType
from testkit.judge.alignment import by_template
from testkit.judge.answer import judge_against_oracle, judge_language, judge_rows
from testkit.oracle.tolerance import QUADRATIC, SOLVER
from testkit.judge.errors import INFEASIBLE

T = table(
    "t", ("id", "product", "period", "demand", "price"), ((1, "A", 1, 5, 2.5), (2, "A", 2, 6, 1.5), (3, "B", 1, 7, 0.5))
)


def _query(clause: str, objective: str = "MAXIMIZE sum(x)") -> str:
    return f"SELECT id, x {T} DECIDE x(REAL), per (): s(REAL) SUCH THAT x <= 9 AND {clause} {objective}"


_BOX = "│┌┐└┘├┤┬┴┼─"


def _explained(cli, sql: str) -> str:
    """EXPLAIN's text with the box's glyphs and every space removed, so a phrase the box
    wrapped mid-token still matches."""
    result = cli.execute_raw("EXPLAIN " + sql)
    assert result.returncode == 0 and not result.stderr.strip(), result.stderr
    return re.sub(r"\s+", "", "".join(" " if ch in _BOX else ch for ch in result.stdout))


def _bare(text: str) -> str:
    return re.sub(r"\s+", "", text)


class TestSyntax:
    @pytest.mark.parametrize(
        "clause, frame",
        [
            pytest.param(
                "x >= at(previous: x) over (t.period within t.product)",
                "at(previous: x) over (t.period within t.product)",
                id="point",
            ),
            pytest.param(
                "x <= at(first: t.demand) over (t.period desc cyclic)",
                "at(first: t.demand) over (t.period desc cyclic)",
                id="data-payload",
            ),
            pytest.param(
                "x >= at(2 next else s: x) over (t.period within t)",
                "at(2 next else s: x) over (t.period within t)",
                id="query-wide-fallback",
            ),
            pytest.param(
                "sum(at(last: x) over (t.period within t.product)) <= 5",
                "at(last: x) over (t.period within t.product)",
                id="inside-a-reducer",
            ),
            pytest.param(
                "t.price * at(previous: x) over (t.period) <= 3",
                "at(previous: x) over (t.period)",
                id="data-coefficient",
            ),
            pytest.param(
                "x >= AT(PREVIOUS ELSE 0: x) OVER (t.period CYCLIC)",
                "at(previous else 0: x) over (t.period cyclic)",
                id="upper-case-words",
            ),
            pytest.param(
                "x <= at(previous else 0.5: x) over (t.period)",
                "at(previous else 0.5: x) over (t.period)",
                id="fractional-fallback",
            ),
            pytest.param(
                "x >= at(1 previous else NULL: x) over (t.period asc within ())",
                "at(previous: x) over (t.period)",
                id="defaults-dropped",
            ),
        ],
    )
    def test_a_point_frame_echoes_as_written(self, decidb_cli, clause, frame):
        """EXPLAIN prints a frame as written, its defaults -- `else NULL` among them (D86) --
        left out."""
        assert _bare(frame) in _explained(decidb_cli, _query(clause))

    @pytest.mark.parametrize(
        "clause, frame",
        [
            pytest.param(
                "sum(from 2 previous to 1 previous every 1: x) over (t.period asc within ()) <= 4",
                "sum(from 2 previous to previous: x) over (t.period)",
                id="range-defaults-dropped",
            ),
            pytest.param(
                "avg(from first to last all: x) over (t.period) >= 1",
                "avg(from first to last all: x) over (t.period)",
                id="range-all",
            ),
            pytest.param(
                "x <= count(from first to last: t.demand) over (t.period)",
                "count(from first to last: t.demand) over (t.period)",
                id="range-count",
            ),
        ],
    )
    def test_a_range_echoes_as_written(self, decidb_cli, clause, frame):
        """EXPLAIN prints a range as written, its defaults left out."""
        assert _bare(frame) in _explained(decidb_cli, _query(clause))

    def test_a_frame_in_the_objective_echoes_as_written(self, decidb_cli):
        sql = _query("x >= 0", "MINIMIZE sum(abs(x - at(previous else 0: x) over (t.period within t.product)))")
        assert _bare("at(previous else 0: x) over (t.period within t.product)") in _explained(decidb_cli, sql)

    def test_a_within_expression_is_refused_at_the_element(self, decidb_cli):
        """The caret is at the expression, not at `over`: the first element of the key that is no column or relation."""
        sql = _query("at(first: t.demand) over (t.period within t.product, t.id + 1) <= 3")
        decidb_cli.assert_error_at(sql, kind="Parser Error", at="t.id + 1")

    @pytest.mark.parametrize(
        "clause, kind, at",
        [
            pytest.param(
                "when at(previous: t.demand) over (t.period) > 1: x <= 3",
                "Binder Error",
                "at(previous: t.demand) over (t.period)",
                id="in-when",
            ),
            pytest.param(
                "sum(x) by (at(first: t.product) over (t.period)) <= 3",
                "Binder Error",
                "at(first: t.product) over (t.period)",
                id="in-by",
            ),
            pytest.param(
                "x <= at(first: t.demand) over (at(first: t.period) over (t.id))",
                "Binder Error",
                "at(first: t.period) over (t.id)",
                id="in-an-order-key",
            ),
            pytest.param("at(previous: x) over (x) <= 3", "Binder Error", "(x)", id="decision-order-key"),
            pytest.param(
                "at(previous: x) over (t.period within x) <= 3", "Binder Error", "within x", id="decision-within"
            ),
            pytest.param(
                "at(previous: sum(x)) over (t.period) <= 3", "Binder Error", "sum(x)", id="reducer-in-a-point"
            ),
            pytest.param(
                "sum(from first to last: max(x)) over (t.period) <= 3",
                "Binder Error",
                "max(x)",
                id="reducer-in-a-range",
            ),
            pytest.param(
                "at(previous: at(next: x) over (t.period)) over (t.period) <= 3",
                "Binder Error",
                "at(next: x) over (t.period)",
                id="frame-in-a-payload",
            ),
            pytest.param(
                "at(previous else at(next: x) over (t.period): x) over (t.period) <= 3",
                "Binder Error",
                "at(next: x) over (t.period)",
                id="frame-in-a-fallback",
            ),
            pytest.param(
                "abs(from first to last: x) over (t.period) <= 3",
                "Not implemented Error",
                "abs(from first to last: x) over (t.period)",
                id="range-reducer",
            ),
            # The caret is at the `else` value, not at the frame.
            pytest.param(
                "at(previous else 'none': x) over (t.period) <= 3", "Binder Error", "'none'", id="fallback-not-a-number"
            ),
            pytest.param("x <= at(previous: x * x) over (t.period)", "Binder Error", "x * x", id="square-in-a-payload"),
            pytest.param(
                "x >= at(previous: abs(x - 3)) over (t.period)",
                "Not implemented Error",
                "abs(x - 3)",
                id="abs-in-a-payload",
            ),
            pytest.param(
                "x >= at(previous: t.price / x) over (t.period)",
                "Not implemented Error",
                "t.price / x",
                id="decision-divisor",
            ),
            # The caret is at the `else` value.
            pytest.param(
                "x >= at(previous else s: t.demand) over (t.period)",
                "Not implemented Error",
                "else s",
                id="decision-fallback-over-data",
            ),
            pytest.param(
                "x <= at(first: t.demand) over (count(*))", "Binder Error", "count(*)", id="reducer-in-an-order-key"
            ),
            pytest.param(
                "at(previous: x) over (t.period)",
                "Binder Error",
                "at(previous: x) over (t.period)",
                id="frame-alone",
            ),
            pytest.param(
                "at(previous: x) over (t.period within t.shelf) <= 3", "Binder Error", "t.shelf", id="unknown-within"
            ),
        ],
    )
    def test_a_refusal_names_the_construct(self, decidb_cli, clause, kind, at):
        """D80: a frame in a condition or a key, a decision in a frame's keys, a reducer or a
        frame in a payload, a frame over decisions times a decision, and a payload that is not
        linear in the decisions."""
        decidb_cli.assert_error_at(_query(clause), kind=kind, at=at)

    def test_an_average_range_under_not_equal_is_fractional(self, decidb_cli):
        """A range is a value of the row, not a reducer `<>` could multiply through by its
        count as it does an AVG: an AVG range under `<>` is refused as fractional, in the
        words a fractional column takes."""
        decidb_cli.assert_error_at(
            f"SELECT id, x {T} DECIDE x(INT) SUCH THAT x <= 9 AND "
            "x + avg(from first to last: x) over (t.period) <> 3 MAXIMIZE sum(x)",
            kind="Not implemented Error",
            at="<>",
            word="'avg(from first to last: x) over (t.period)'",
        )

    def test_ordinary_sql_in_a_clause_keeps_its_meaning(self, decidb_cli, duckdb_conn, oracle_solver):
        """A subquery that starts with FROM or VALUES keeps OVER, WITHIN and a named window
        as SQL's, and a decision may be called `at`. The oracle reads the subquery's value
        from DuckDB."""
        subquery = (
            f'FROM (SELECT t.demand AS "within" {T}) u WINDOW w AS (ORDER BY u.within) QUALIFY row_number() OVER w = 1'
        )
        rows, cols = decidb_cli.execute(
            f"SELECT id, at {T} DECIDE at(REAL) SUCH THAT at <= ({subquery}) MAXIMIZE sum(at)"
        )
        bound = float(duckdb_conn.execute(subquery).fetchone()[0])
        oracle_solver.create_model("sql_window_in_a_clause")
        for i in (1, 2, 3):
            oracle_solver.add_variable(f"at_{i}", VarType.CONTINUOUS, lb=0.0, ub=bound)
        oracle_solver.set_objective({f"at_{i}": 1.0 for i in (1, 2, 3)}, ObjSense.MAXIMIZE)
        result = oracle_solver.solve()
        assert result.status == SolverStatus.OPTIMAL
        judge_against_oracle(rows, cols, result, by_template({"at": "at_{id}"}), tolerance=SOLVER)

    def test_a_window_in_a_subquery_of_the_clause_still_answers(self, decidb_cli, duckdb_conn, oracle_solver):
        """The lexer reads a frame's tokens at the clause's own level only, so a SQL window
        inside a subquery written in the clause keeps its OVER. The oracle reads the
        subquery's value from DuckDB; `s` is in no clause, so the oracle leaves it out."""
        subquery = (
            f"SELECT max(r) FROM (SELECT row_number() OVER (ORDER BY v.id) AS r {table('v', ('id',), ((1,), (2,)))})"
        )
        rows, cols = decidb_cli.execute(_query(f"x <= ({subquery})"))
        bound = float(duckdb_conn.execute(subquery).fetchone()[0])
        oracle_solver.create_model("sql_window_in_a_subquery")
        for i in (1, 2, 3):
            oracle_solver.add_variable(f"x_{i}", VarType.CONTINUOUS, lb=0.0, ub=min(9.0, bound))
        oracle_solver.set_objective({f"x_{i}": 1.0 for i in (1, 2, 3)}, ObjSense.MAXIMIZE)
        result = oracle_solver.solve()
        assert result.status == SolverStatus.OPTIMAL
        judge_against_oracle(rows, cols, result, by_template({"x": "x_{id}"}), tolerance=SOLVER)


# ---------------------------------------------------------------------------
# Point selectors (phase 4)
# ---------------------------------------------------------------------------

POINT_CASES = [pytest.param(case, id=case.name) for case in CASES if case.phase == 4]


class TestPoint:
    @pytest.mark.parametrize("case", POINT_CASES)
    def test_the_engine_answers_each_fixture(self, decidb_cli, scope_solver, case):
        """F2, F4, F7-F9, F15, F18 and the laziness, partition and NULL cases: the
        oracle's optimum, the status, or the error the data raises."""
        result = decidb_cli.execute_raw(case.sql)
        assert_no_internal_leak(result, case.name)
        if case.error:
            case.assert_raised(result.stderr)
            return
        if case.status == SolverStatus.INFEASIBLE:
            assert re.search(INFEASIBLE, result.stderr), result.stderr
            return
        model = case.model()
        warnings = model.warnings(case.clauses, case.objective)
        assert result.returncode == 0 and not decidb_cli.settle_warnings(result.stderr, warnings).strip(), result.stderr
        reached = judge_language(model, answer(decidb_cli, case.sql, warnings), case.clauses, case.objective)
        expected = model.solve(scope_solver, case.clauses, case.objective)
        assert expected.status == SolverStatus.OPTIMAL, expected.status
        assert reached == pytest.approx(expected.objective, abs=SOLVER)

    @pytest.mark.parametrize(
        "case, frame_rows",
        [
            pytest.param(F2_PREVIOUS, 4, id="F2_previous"),
            pytest.param(F2_CYCLIC, 6, id="F2_cyclic"),
            pytest.param(F2_NEXT, 4, id="F2_next"),
            pytest.param(F2_DESC, 4, id="F2_desc"),
        ],
    )
    def test_a_point_frame_reads_another_row_in_place(self, decidb_cli, tmp_path, case, frame_rows):
        """P9 (D78): a decision read at the selected row is that row's own column, so F2 is
        its six inventories and one row per instance -- the frame clause's four (each
        timeline's first period skipped) or, cyclic, six -- its caps folded into the columns'
        boxes: no helper decision and no definition row."""
        assert len(case.model().instances(case.clauses[1])) == frame_rows
        counts = dump_counts(decidb_cli.dump_model(case.sql, tmp_path / "model.dump"))
        assert counts == {"num_vars": 6, "num_rows": frame_rows}


def _judged(cli, solver, sql, rows, decisions, clauses, objective):
    """DeciDB's answer, judged by the oracle against its own optimum; returns it."""
    model = AnrModel(rows, decisions)
    expected = model.solve(solver, clauses, objective)
    assert expected.status == SolverStatus.OPTIMAL, expected.status
    result = cli.execute_raw(sql)
    warnings = model.warnings(clauses, objective)
    assert result.returncode == 0 and not cli.settle_warnings(result.stderr, warnings).strip(), result.stderr
    reached = judge_language(model, answer(cli, sql, warnings), clauses, objective)
    assert reached == pytest.approx(expected.objective, abs=SOLVER)
    return reached


INVENTORY, PRODUCE, X, Y, S = Var("inventory"), Var("produce"), Var("x"), Var("y"), Var("s")
MAXIMIZE_X = Objective(ObjSense.MAXIMIZE, reduce("sum", X))

# The deck's T(productID, period, ...) joined with P(productID, ...) (pp. 44-48).
DECK_T = ("tid", "productID", "period", "dueDate", "demand", "cap")
DECK_T_ROWS = (
    (1, "A", 1, 3, 4, 6),
    (2, "A", 2, 1, 3, 2),
    (3, "A", 3, 2, 5, 7),
    (4, "B", 1, 1, 2, 5),
    (5, "B", 2, 2, 6, 4),
)
DECK_P = ("productID", "openingStock", "scheduleTolerance", "cyclicPlan", "maxInventoryChange")
DECK_P_ROWS = (("A", 2, 1, True, 2), ("B", 0, 0, False, 1))
DECK_FROM = f"FROM {values(DECK_T_ROWS, 'T', DECK_T)} JOIN {values(DECK_P_ROWS, 'P', DECK_P)} USING (productID)"


def _deck_rows():
    policy = {row[0]: dict(zip(DECK_P, row)) for row in DECK_P_ROWS}
    return [dict(zip(DECK_T, row)) | policy[row[1]] for row in DECK_T_ROWS]


class TestPointDeck:
    def test_example_1_previous_position(self, decidb_cli, scope_solver):
        """Deck p. 44: the inventory balance, its first period falling back to the opening
        stock, an equality per tuple."""
        sql = f"""SELECT tid, inventory, produce {DECK_FROM}
            DECIDE inventory(INT), produce(INT)
            SUCH THAT produce <= 5 AND
                inventory = at(previous else P.openingStock: inventory) over (T.period within T.productID)
                            + produce - T.demand
            MINIMIZE sum(2 * produce + inventory) ORDER BY tid"""
        balance = At(previous(), INVENTORY, Over("period", within=("productID",)), fallback=Col("openingStock"))
        clauses = [clause(le(PRODUCE, 5)), clause(eq(INVENTORY, balance + PRODUCE - Col("demand")))]
        objective = Objective(ObjSense.MINIMIZE, reduce("sum", 2 * PRODUCE + INVENTORY))
        _judged(
            decidb_cli,
            scope_solver,
            sql,
            _deck_rows(),
            [Decision("inventory"), Decision("produce")],
            clauses,
            objective,
        )

    def test_example_4_different_orders(self, decidb_cli, scope_solver):
        """Deck p. 47: two frames over one product, each with its own order key."""
        sql = f"""SELECT tid, produce {DECK_FROM}
            DECIDE produce(INT)
            SUCH THAT produce <= T.cap AND
                abs(at(previous else 0: produce) over (T.period within T.productID)
                    - at(previous else 0: produce) over (T.dueDate within T.productID)) <= P.scheduleTolerance
            MAXIMIZE sum(produce) ORDER BY tid"""
        by_period = At(previous(), PRODUCE, Over("period", within=("productID",)), fallback=Const(0))
        by_due = At(previous(), PRODUCE, Over("dueDate", within=("productID",)), fallback=Const(0))
        clauses = [clause(le(PRODUCE, Col("cap"))), clause(le(Abs(by_period - by_due), Col("scheduleTolerance")))]
        _judged(
            decidb_cli,
            scope_solver,
            sql,
            _deck_rows(),
            [Decision("produce")],
            clauses,
            Objective(ObjSense.MAXIMIZE, reduce("sum", PRODUCE)),
        )

    def test_example_5_cyclic_product_plan(self, decidb_cli, scope_solver):
        """Deck p. 48: the final period wraps to the first, for the products whose plan is
        cyclic; a `when` keeps only those rows, and their timelines are read over them."""
        sql = f"""SELECT tid, inventory {DECK_FROM}
            DECIDE inventory(INT)
            SUCH THAT inventory <= T.cap AND
                when P.cyclicPlan: abs(inventory - at(previous: inventory) over (T.period cyclic within T.productID))
                    <= P.maxInventoryChange
            MAXIMIZE sum(inventory) ORDER BY tid"""
        wrap = At(previous(), INVENTORY, Over("period", cyclic=True, within=("productID",)))
        clauses = [
            clause(le(INVENTORY, Col("cap"))),
            clause(le(Abs(INVENTORY - wrap), Col("maxInventoryChange")), when=lambda r: r["cyclicPlan"]),
        ]
        _judged(
            decidb_cli,
            scope_solver,
            sql,
            _deck_rows(),
            [Decision("inventory")],
            clauses,
            Objective(ObjSense.MAXIMIZE, reduce("sum", INVENTORY)),
        )

    def test_the_deql_comparison_as_written(self, decidb_cli, scope_solver):
        """Deck pp. 73-75: balance, ramp, opening and closing stock over a join, the decisions
        keyed per product and period, every constraint tuple-wise. The ramp's `else NULL`
        is the default written out (D86): the final period skips its ramp."""
        demand = (("A", 1, 3), ("A", 2, 5), ("A", 3, 2), ("B", 1, 4), ("B", 2, 4))
        policy_columns = (
            "product",
            "opening_stock",
            "safety_stock",
            "max_rate",
            "warehouse_cap",
            "max_ramp",
            "hold_cost",
            "run_cost",
        )
        policy = (("A", 2, 1, 6, 10, 2, 1, 3), ("B", 0, 1, 6, 10, 3, 2, 1))
        sql = f"""SELECT D.product, D.period, produce, inventory
            FROM {values(demand, 'D', ('product', 'period', 'demand'))}
            JOIN {values(policy, 'P', policy_columns)} ON P.product = D.product
            DECIDE per D.product, D.period: produce(REAL), per D.product, D.period: inventory(REAL)
            SUCH THAT produce <= P.max_rate AND inventory <= P.warehouse_cap
              AND inventory = at(previous else P.opening_stock: inventory) over (D.period within D.product)
                              + produce - D.demand
              AND at(next else NULL: produce) over (D.period within D.product) - produce <= P.max_ramp
              AND at(first else NULL: inventory) over (D.period within D.product) >= P.safety_stock
              AND at(last else NULL: inventory) over (D.period within D.product) >= P.safety_stock
            MINIMIZE sum(P.hold_cost * inventory + P.run_cost * produce)
            ORDER BY D.product, D.period"""
        by_product = {row[0]: dict(zip(policy_columns, row)) for row in policy}
        rows = [dict(zip(("product", "period", "demand"), row)) | by_product[row[0]] for row in demand]
        timeline = Over("period", within=("product",))
        key = ("product", "period")
        decisions = [Decision("produce", key, VarType.CONTINUOUS), Decision("inventory", key, VarType.CONTINUOUS)]
        clauses = [
            clause(le(PRODUCE, Col("max_rate"))),
            clause(le(INVENTORY, Col("warehouse_cap"))),
            clause(
                eq(
                    INVENTORY,
                    At(previous(), INVENTORY, timeline, fallback=Col("opening_stock")) + PRODUCE - Col("demand"),
                )
            ),
            clause(le(At(next_(), PRODUCE, timeline) - PRODUCE, Col("max_ramp"))),
            clause(ge(At(FIRST, INVENTORY, timeline), Col("safety_stock"))),
            clause(ge(At(LAST, INVENTORY, timeline), Col("safety_stock"))),
        ]
        objective = Objective(
            ObjSense.MINIMIZE, reduce("sum", Col("hold_cost") * INVENTORY + Col("run_cost") * PRODUCE)
        )
        _judged(decidb_cli, scope_solver, sql, rows, decisions, clauses, objective)


EDGE = ("id", "product", "period", "v", "w")
EDGE_ROWS = ((1, "A", 1, 4, 2), (2, "A", 2, 6, 1), (3, "A", 3, 1, 3), (4, "B", 1, 7, 2), (5, "B", 2, 3, 1))


def _edge(clause_sql, decide="x(INT)", objective="MAXIMIZE sum(x)", rows=EDGE_ROWS, select="x"):
    return f"""SELECT id, {select} {table('t', EDGE, rows)} DECIDE {decide}
        SUCH THAT x <= 9 AND {clause_sql} {objective} ORDER BY id"""


TIMELINE = Over("period", within=("product",))
CAP = clause(le(X, 9))

# `datediff('day', DATE '2020-01-01', t.d)` and a BOOLEAN read as a number, as the oracle reads them.
DAYS = Col(lambda row: (row["d"] - datetime.date(2020, 1, 1)).days)
FLAG = Col(lambda row: float(row["f"]))
BY_ID_WITHIN_G = Over("id", within=("g",))
DATA_FRAME = ("id", "g", "d", "f")
DATA_FRAME_ROWS = (
    (1, "a", datetime.date(2020, 1, 5), False),
    (2, "a", datetime.date(2020, 1, 9), True),
    (3, "b", datetime.date(2020, 1, 2), True),
)
DATA_RANGE = ("id", "g", "d", "n", "f")
DATA_RANGE_ROWS = (
    (1, "a", datetime.date(2020, 1, 5), 1, False),
    (2, "a", datetime.date(2020, 1, 9), 2, True),
    (3, "b", datetime.date(2020, 1, 2), 2, True),
)


class TestPointShapes:
    @pytest.mark.parametrize(
        "clause_sql, body",
        [
            pytest.param(
                "t.w * at(previous: x) over (t.period within t.product) <= 6",
                le(Col("w") * At(previous(), X, TIMELINE), 6),
                id="data-coefficient",
            ),
            pytest.param(
                "x >= at(previous: 2 * x - t.v) over (t.period within t.product)",
                ge(X, At(previous(), 2 * X - Col("v"), TIMELINE)),
                id="affine-payload",
            ),
            pytest.param(
                "x <> at(previous: x) over (t.period within t.product)",
                ne(X, At(previous(), X, TIMELINE)),
                id="not-equal",
            ),
            pytest.param(
                "x <= at(first: t.v) over (t.period within t.product) "
                "+ at(last: t.v) over (t.period desc within t.product)",
                le(
                    X,
                    At(FIRST, Col("v"), TIMELINE) + At(LAST, Col("v"), Over("period", desc=True, within=("product",))),
                ),
                id="two-data-frames",
            ),
            pytest.param(
                "x <= at(5 previous: x) over (t.period within t.product)",
                le(X, At(previous(5), X, TIMELINE)),
                id="every-position-missing",
            ),
            pytest.param(
                "x - at(previous: x) over (t.period cyclic within t) <= 0",
                le(X - At(previous(), X, Over("period", cyclic=True, within=("id", "product", "period", "v", "w"))), 0),
                id="cyclic-onto-itself",
            ),
            # A frame over data is a coefficient read at another row, as a column is one read at the row.
            pytest.param(
                "x * at(previous: t.v) over (t.period within t.product) <= 12",
                le(X * At(previous(), Col("v"), TIMELINE), 12),
                id="decision-times-data-frame",
            ),
            pytest.param(
                "x / at(previous else 1: t.w) over (t.period within t.product) <= 2",
                le(X, 2 * At(previous(), Col("w"), TIMELINE, fallback=Const(1))),
                id="decision-over-data-frame",
            ),
            pytest.param(
                "at(previous: t.v) over (t.period within t.product) * at(next: x) over (t.period within t.product) "
                "<= 12",
                le(At(previous(), Col("v"), TIMELINE) * At(next_(), X, TIMELINE), 12),
                id="data-frame-times-decision-frame",
            ),
        ],
    )
    def test_a_root_frame(self, decidb_cli, scope_solver, clause_sql, body):
        """A frame outside every reducer, judged by the oracle: a data factor on it, an
        affine payload read at the selected row, `<>`, data frames on the bound side, a
        position no anchor has (every instance skipped, no error), a cyclic timeline of one
        row, where the frame reads the anchor's own column, and a frame over data scaling a
        decision, a coefficient read at another row."""
        _judged(
            decidb_cli,
            scope_solver,
            _edge(clause_sql),
            table_rows(EDGE, EDGE_ROWS),
            [Decision("x")],
            [CAP, clause(body)],
            MAXIMIZE_X,
        )

    @pytest.mark.parametrize(
        "clause_sql, body, objective",
        [
            pytest.param(
                "sum(at(previous else 0: x) over (t.period within t.product)) <= 5",
                le(reduce("sum", At(previous(), X, TIMELINE, fallback=Const(0))), 5),
                MAXIMIZE_X,
                id="sum",
            ),
            pytest.param(
                "avg(at(first: x) over (t.period within t.product)) by (t.product) <= 2",
                le(reduce("avg", At(FIRST, X, TIMELINE), by=("product",)), 2),
                MAXIMIZE_X,
                id="avg-by",
            ),
            pytest.param(
                "max(at(previous else 0: x) over (t.period within t.product)) <= 4",
                le(reduce("max", At(previous(), X, TIMELINE, fallback=Const(0))), 4),
                MAXIMIZE_X,
                id="max-easy",
            ),
            pytest.param(
                "max(at(previous else 0: x) over (t.period within t.product)) >= 8",
                ge(reduce("max", At(previous(), X, TIMELINE, fallback=Const(0))), 8),
                Objective(ObjSense.MINIMIZE, reduce("sum", X)),
                id="max-hard",
            ),
            pytest.param(
                "x <= at(previous else 0: x) over (t.period within t.product) + 0.5 * sum(x)",
                le(X, At(previous(), X, TIMELINE, fallback=Const(0)) + 0.5 * reduce("sum", X)),
                MAXIMIZE_X,
                id="beside-a-reducer",
            ),
            pytest.param(
                "sum(x * at(previous else 1: t.v) over (t.period within t.product)) <= 30",
                le(reduce("sum", X * At(previous(), Col("v"), TIMELINE, fallback=Const(1))), 30),
                MAXIMIZE_X,
                id="data-frame-coefficient",
            ),
        ],
    )
    def test_a_frame_that_cannot_miss_inside_a_reducer(self, decidb_cli, scope_solver, clause_sql, body, objective):
        """Inside a reducer a point frame is read in place too (a choice beyond D78): each
        member reads its selected row, with no helper. One that cannot miss -- `else`,
        `first`, `last` -- is phase 4's; one that can drops the member where it selects
        nothing (suites/language/frames/test_composition.py)."""
        sense = "MINIMIZE" if objective.sense == ObjSense.MINIMIZE else "MAXIMIZE"
        _judged(
            decidb_cli,
            scope_solver,
            _edge(clause_sql, objective=f"{sense} sum(x)"),
            table_rows(EDGE, EDGE_ROWS),
            [Decision("x")],
            [CAP, clause(body)],
            objective,
        )

    @pytest.mark.parametrize(
        "clause_sql, bodies, objective",
        [
            pytest.param(
                "x BETWEEN at(previous: t.v) over (t.period within t.product) AND 8",
                [ge(X, At(previous(), Col("v"), TIMELINE)), le(X, 8)],
                "MINIMIZE sum(x)",
                id="between",
            ),
            pytest.param(
                "x = at(previous: x) over (t.period within t.product) + 1",
                [eq(X, At(previous(), X, TIMELINE) + 1)],
                "MAXIMIZE sum(x)",
                id="equality-chain",
            ),
        ],
    )
    def test_an_absent_bound_skips_its_comparison_only(self, decidb_cli, scope_solver, clause_sql, bodies, objective):
        """A `BETWEEN` is its two comparisons (language/guide.md §3), so a frame absent in
        one bound skips that half alone (D84); and an equality chain is skipped at each
        timeline's first period."""
        sense = ObjSense.MINIMIZE if objective.startswith("MINIMIZE") else ObjSense.MAXIMIZE
        _judged(
            decidb_cli,
            scope_solver,
            _edge(clause_sql, objective=objective),
            table_rows(EDGE, EDGE_ROWS),
            [Decision("x")],
            [CAP] + [clause(body) for body in bodies],
            Objective(sense, reduce("sum", X)),
        )

    def test_a_bound_every_instance_skips_is_no_column_bound(self, decidb_cli, scope_solver):
        """`abs(x - at(previous: x) over (...)) <= -1` can never hold where the frame selects a
        row, but with one period per timeline it selects none, so the clause has no
        instance and the query is feasible: its bound on the ABS auxiliary holds only where
        the frame selects, as under a `when`, and is no column bound (absorption)."""
        rows = ((1, "A", 1, 4, 2), (2, "B", 1, 6, 1))
        sql = _edge("abs(x - at(previous: x) over (t.period within t.product)) <= -1", rows=rows)
        _judged(
            decidb_cli,
            scope_solver,
            sql,
            table_rows(EDGE, rows),
            [Decision("x")],
            [CAP, clause(le(Abs(X - At(previous(), X, TIMELINE)), -1))],
            MAXIMIZE_X,
        )
        rows = rows + ((3, "A", 2, 5, 1),)
        result = decidb_cli.execute_raw(
            _edge("abs(x - at(previous: x) over (t.period within t.product)) <= -1", rows=rows)
        )
        assert re.search(INFEASIBLE, result.stderr), result.stderr

    @pytest.mark.parametrize(
        "clause_sql, body",
        [
            pytest.param(
                "sum(at(previous else 0: t.w * x) over (t.period within t.product)) <= 5",
                le(reduce("sum", At(previous(), Col("w") * X, TIMELINE, fallback=Const(0))), 5),
                id="null-coefficient-at-the-selected-row",
            ),
            pytest.param(
                "sum(x + at(first: t.w) over (t.period within t.product)) <= 20",
                le(reduce("sum", X + At(FIRST, Col("w"), TIMELINE)), 20),
                id="null-data-frame",
            ),
        ],
    )
    def test_a_null_read_through_a_frame_drops_the_member(self, decidb_cli, scope_solver, clause_sql, body):
        """D84: inside a reducer, a frame that reads a NULL has no value, so the member reading
        it is dropped -- a frame over decisions whose coefficient is NULL at the selected row
        (its DEFINED column), and a frame over data whose payload is NULL there."""
        rows = ((1, "A", 1, 4, None), (2, "A", 2, 6, 1), (3, "A", 3, 1, None), (4, "B", 1, 7, 2), (5, "B", 2, 3, 1))
        _judged(
            decidb_cli,
            scope_solver,
            _edge(clause_sql, rows=rows),
            table_rows(EDGE, rows),
            [Decision("x")],
            [CAP, clause(body)],
            MAXIMIZE_X,
        )

    def test_a_keyed_decision_with_no_class_at_the_selected_row(self, decidb_cli, scope_solver):
        """D5: row 2's NULL product puts it in no class of y's key, so y has no value there,
        and the anchor whose previous row is row 2 skips its comparison, as one reading y at
        row 2 itself would."""
        rows = ((1, "A", 1, 4, 2), (2, None, 2, 6, 1), (3, "A", 3, 1, 3))
        sql = _edge(
            "y <= 5 AND x <= at(previous: y) over (t.period)",
            decide="x(INT), per t.product: y(INT)",
            rows=rows,
            select="x, y",
        )
        _judged(
            decidb_cli,
            scope_solver,
            sql,
            table_rows(EDGE, rows),
            [Decision("x"), Decision("y", ("product",))],
            [CAP, clause(le(Y, 5)), clause(le(X, At(previous(), Y, Over("period"))))],
            MAXIMIZE_X,
        )

    def test_a_query_wide_fallback_decision(self, decidb_cli, scope_solver):
        """`else s` with s query-wide: each timeline's first period reads s, the others the
        previous x."""
        sql = _edge(
            "x >= t.v AND s >= 3 AND y >= at(previous else s: x) over (t.period within t.product)",
            decide="x(INT), y(INT), per (): s(INT)",
            objective="MINIMIZE sum(y) + 2 * s",
            select="x, y, s",
        )
        clauses = [
            CAP,
            clause(ge(X, Col("v"))),
            clause(ge(Y, At(previous(), X, TIMELINE, fallback=S))),
            clause(ge(S, 3)),
        ]
        _judged(
            decidb_cli,
            scope_solver,
            sql,
            table_rows(EDGE, EDGE_ROWS),
            [Decision("x"), Decision("y"), Decision("s", GLOBAL)],
            clauses,
            Objective(ObjSense.MINIMIZE, reduce("sum", Y) + 2 * S),
        )

    def test_first_under_per_the_timeline_is_one_instance_per_class(self, decidb_cli, tmp_path, scope_solver):
        """`per t.product` holds `within t.product` (D75), and `first` reads one value per
        timeline, so over a decision keyed per product the clause is one instance per
        product: two rows."""
        sql = _edge(
            "per t.product: x >= at(first: t.v) over (t.period within t.product)",
            decide="per t.product: x(INT)",
            objective="MINIMIZE sum(x)",
        )
        body = clause(ge(X, At(FIRST, Col("v"), TIMELINE)), per=("product",))
        decisions = [Decision("x", ("product",))]
        model = AnrModel(table_rows(EDGE, EDGE_ROWS), decisions)
        assert len(model.instances(body)) == 2
        assert dump_counts(decidb_cli.dump_model(sql, tmp_path / "model.dump"))["num_rows"] == 2
        _judged(
            decidb_cli,
            scope_solver,
            sql,
            table_rows(EDGE, EDGE_ROWS),
            decisions,
            [CAP, body],
            Objective(ObjSense.MINIMIZE, reduce("sum", X)),
        )

    def test_previous_under_per_is_one_variant_per_position(self, decidb_cli, tmp_path, scope_solver):
        """`previous` reads relative to the anchor, so under `per t.product` the anchor's
        order key is a field of the signature (D82): one instance per period with a
        previous one -- three rows over the two products -- though x is keyed per product."""
        sql = _edge(
            "per t.product: x <= at(previous: t.v) over (t.period within t.product)", decide="per t.product: x(INT)"
        )
        body = clause(le(X, At(previous(), Col("v"), TIMELINE)), per=("product",))
        model = AnrModel(table_rows(EDGE, EDGE_ROWS), [Decision("x", ("product",))])
        assert len(model.instances(body)) == 3
        assert dump_counts(decidb_cli.dump_model(sql, tmp_path / "model.dump"))["num_rows"] == 3
        _judged(
            decidb_cli,
            scope_solver,
            sql,
            table_rows(EDGE, EDGE_ROWS),
            [Decision("x", ("product",))],
            [CAP, body],
            MAXIMIZE_X,
        )

    def test_a_reached_else_under_per_is_a_field(self, decidb_cli, tmp_path, scope_solver):
        """D82: what the `else` reads where the anchor reaches it splits the class. Product A's
        first period holds two rows with no previous one, reading their own `t.w`, 5 and 2:
        two instances, so 2 binds -- not the first row's 5."""
        rows = ((1, "A", 1, 4, 5), (2, "A", 1, 4, 2), (3, "A", 2, 6, 1), (4, "B", 1, 7, 3))
        sql = _edge(
            "per t.product: x <= at(previous else t.w: t.v) over (t.period within t.product)",
            decide="per t.product: x(INT)",
            rows=rows,
        )
        body = clause(le(X, At(previous(), Col("v"), TIMELINE, fallback=Col("w"))), per=("product",))
        decisions = [Decision("x", ("product",))]
        model = AnrModel(table_rows(EDGE, rows), decisions)
        assert len(model.instances(body)) == 4
        assert dump_counts(decidb_cli.dump_model(sql, tmp_path / "model.dump"))["num_rows"] == 4
        _judged(decidb_cli, scope_solver, sql, table_rows(EDGE, rows), decisions, [CAP, body], MAXIMIZE_X)

    def test_a_reached_decision_else_under_per_is_a_field(self, decidb_cli, scope_solver):
        """D82: an `else` over a decision splits the class by the instance it reads where the
        anchor reaches it. Product A's one period holds two rows with no previous one, each
        reading its own `x` (at most 4 and 2): y_A <= x1 and y_A <= x2, so y_A is 2 -- not
        the first row's 4 -- and the optimum 9."""
        rows = ((1, "A", 1, 4, 0), (2, "A", 1, 2, 0), (3, "B", 1, 7, 0))
        sql = _edge(
            "x <= t.v AND per t.product: y <= at(previous else x: x) over (t.period within t.product)",
            decide="x(INT), per t.product: y(INT)",
            objective="MAXIMIZE sum(per t.product: y)",
            rows=rows,
            select="x, y",
        )
        decisions = [Decision("x"), Decision("y", ("product",))]
        clauses = [
            CAP,
            clause(le(X, Col("v"))),
            clause(le(Y, At(previous(), X, TIMELINE, fallback=X)), per=("product",)),
        ]
        objective = Objective(ObjSense.MAXIMIZE, reduce("sum", Y, per=("product",)))
        assert len(AnrModel(table_rows(EDGE, rows), decisions).instances(clauses[2])) == 3
        _judged(decidb_cli, scope_solver, sql, table_rows(EDGE, rows), decisions, clauses, objective)

    @pytest.mark.parametrize(
        "clause_sql, body",
        [
            pytest.param(
                "x <= datediff('day', DATE '2020-01-01', at(first: t.d) over (t.id within t.g))",
                le(X, At(FIRST, DAYS, BY_ID_WITHIN_G)),
                id="date",
            ),
            pytest.param(
                "x <= datediff('day', DATE '2020-01-01', at(previous: t.d) over (t.id within t.g))",
                le(X, At(previous(), DAYS, BY_ID_WITHIN_G)),
                id="date-missing",
            ),
            pytest.param(
                "x <= at(previous else true: t.f) over (t.id within t.g)",
                le(X, At(previous(), FLAG, BY_ID_WITHIN_G, fallback=Const(1.0))),
                id="boolean-else",
            ),
        ],
    )
    def test_a_data_frame_reads_its_own_type(self, decidb_cli, scope_solver, clause_sql, body):
        """A frame over data reads one value of its payload's type, a DATE or a BOOLEAN as much
        as a number; no arithmetic joins its payload to its `else`."""
        sql = f"""SELECT t.id, x FROM (VALUES (1, 'a', DATE '2020-01-05', false), (2, 'a', DATE '2020-01-09', true),
                  (3, 'b', DATE '2020-01-02', true)) t(id, g, d, f)
            DECIDE x(INT) SUCH THAT x <= 9 AND {clause_sql} MAXIMIZE sum(x) ORDER BY t.id"""
        rows = table_rows(DATA_FRAME, DATA_FRAME_ROWS)
        _judged(decidb_cli, scope_solver, sql, rows, [Decision("x")], [CAP, clause(body)], MAXIMIZE_X)

    def test_a_decision_frame_in_an_l0_norm(self, decidb_cli):
        """`norm(e, 0)` counts the rows where `e` is not 0; its Big-M reads a frame read's
        base. One change is allowed. Judged by enumeration, which a count of nonzeros needs:
        row 2 reads row 1 (product a), rows 1 and 3 read the `else` 0."""
        sql = """SELECT t.id, x FROM (VALUES (1, 'a', 3), (2, 'a', 4), (3, 'b', 2)) t(id, g, c)
            DECIDE x(INT) SUCH THAT x <= t.c AND norm(x - at(previous else 0: x) over (t.id within t.g), 0) <= 1
            MAXIMIZE sum(x) ORDER BY t.id"""
        caps, previous_row = (3, 4, 2), (None, 0, None)

        def changes(a):
            reads = [0 if p is None else a[f"x{p}"] for p in previous_row]
            return sum(a[f"x{i}"] != reads[i] for i in range(3))

        domains = {f"x{i}": range(cap + 1) for i, cap in enumerate(caps)}
        judge_rows(answer(decidb_cli, sql), domains, lambda a: changes(a) <= 1, lambda a: sum(a.values()))

    def test_peers_with_one_payload_select_once(self, decidb_cli, scope_solver):
        """D73: a selected position of two rows is no error when both read one payload -- the
        same data, the same instance of a keyed decision."""
        rows = ((1, "A", 1, 4, 2), (2, "A", 1, 4, 2), (3, "A", 2, 6, 1))
        sql = f"""SELECT id, x, y {table('t', EDGE, rows)}
            DECIDE x(INT), per t.product, t.period: y(INT)
            SUCH THAT x <= 9 AND y <= 9 AND x <= at(previous: t.v) over (t.period within t.product)
                AND x <= at(previous: y) over (t.period within t.product)
            MAXIMIZE sum(x) + sum(y) ORDER BY id"""
        decisions = [Decision("x"), Decision("y", ("product", "period"))]
        clauses = [
            CAP,
            clause(le(Y, 9)),
            clause(le(X, At(previous(), Col("v"), TIMELINE))),
            clause(le(X, At(previous(), Y, TIMELINE))),
        ]
        _judged(
            decidb_cli,
            scope_solver,
            sql,
            table_rows(EDGE, rows),
            decisions,
            clauses,
            Objective(ObjSense.MAXIMIZE, reduce("sum", X) + reduce("sum", Y)),
        )

    @pytest.mark.parametrize(
        "clause_sql, body, rows",
        [
            pytest.param(
                "x <= at(previous: t.w * x) over (t.period within t.product) + 3",
                le(X, At(previous(), Col("w") * X, TIMELINE) + 3),
                ((1, "A", 1, 4, 1), (2, "A", 1, 3, 1), (3, "A", 2, 6, 1)),
                id="coefficient-on-two-rows",
            ),
            pytest.param(
                "x <= at(previous: t.w * x) over (t.period within t.product) + 3",
                le(X, At(previous(), Col("w") * X, TIMELINE) + 3),
                ((1, "A", 1, 4, 0), (2, "A", 1, 5, 0), (3, "A", 2, 6, 1)),
                id="zero-coefficient",
            ),
            pytest.param(
                "x <= at(previous: s + t.v) over (t.period within t.product)",
                le(X, At(previous(), S + Col("v"), TIMELINE)),
                ((1, "A", 1, 4, 1), (2, "A", 1, 3, 1), (3, "A", 2, 6, 1)),
                id="two-constants",
            ),
            pytest.param(
                "x <= at(previous: s + t.v + t.w) over (t.period within t.product)",
                le(X, At(previous(), S + Col("v") + Col("w"), TIMELINE)),
                ((1, "A", 1, 4, 1), (2, "A", 1, 3, 2), (3, "A", 2, 6, 1)),
                id="sums-alike",
            ),
        ],
    )
    def test_peers_with_two_signatures_are_ambiguous(self, decidb_cli, clause_sql, body, rows):
        """D73: a position holds one signature of the payload, as the deck's frame container
        holds one per position (p. 110) -- each column by value, each decision by instance --
        so `0 * x` at two rows reads two instances of `x`, and `s + 4 + 1` and `s + 3 + 2` two
        values of `(t.v, t.w)`, although the model would read one linear form there."""
        model = AnrModel(table_rows(EDGE, rows), [Decision("x"), Decision("s", GLOBAL)])
        with pytest.raises(ScopeError) as raised:
            model.instances(clause(body))
        assert raised.value.kind == "ambiguous_peer"
        decidb_cli.assert_error_at(
            _edge(f"s <= 2 AND {clause_sql}", decide="x(INT), per (): s(INT)", rows=rows),
            kind="Invalid Input Error",
            at="at(previous:",
            word="the frame finds 2 rows at t.product = 'A', t.period = 1",
        )

    @pytest.mark.smoke
    def test_the_objective_reads_one_position(self, decidb_cli, scope_solver):
        """D72: `at(first: x) over (t.period)` reads one row, so the objective is one value."""
        rows = ((1, "A", 1, 4, 2), (2, "A", 2, 6, 1), (3, "A", 3, 1, 3))
        sql = _edge("x <= t.v", objective="MAXIMIZE at(first: x) over (t.period desc)", rows=rows)
        _judged(
            decidb_cli,
            scope_solver,
            sql,
            table_rows(EDGE, rows),
            [Decision("x")],
            [CAP, clause(le(X, Col("v")))],
            Objective(ObjSense.MAXIMIZE, At(FIRST, X, Over("period", desc=True))),
        )

    def test_a_data_frame_under_abs_is_read_only_on_the_rows_the_when_keeps(self, decidb_cli, scope_solver):
        """The value check of an `ABS` argument reads the frame at the row it selects, on the rows the `when` keeps:
        row 4 would read row 3's infinite value, and it is not kept, so nothing is refused and the sum is 0 (x = 0, 1,
        2 at rows 1 to 3)."""
        data = ((1, 1.0), (2, 2.0), (3, float("inf")), (4, 1.0))
        sql = """SELECT id, x FROM (VALUES (1, 1.0), (2, 2.0), (3, 'Infinity'::DOUBLE), (4, 1.0)) t(id, v)
            DECIDE x(REAL) SUCH THAT x BETWEEN 0 AND 10
            MINIMIZE sum(when t.id < 4: abs(x - at(previous else 0: t.v) over (t.id))) ORDER BY id"""
        frame = At(previous(), Col("v"), Over("id"), fallback=Const(0))
        objective = Objective(ObjSense.MINIMIZE, reduce("sum", Abs(X - frame), when=lambda row: row["id"] < 4))
        _judged(
            decidb_cli,
            scope_solver,
            sql,
            table_rows(("id", "v"), data),
            [Decision("x")],
            [clause(le(X, 10)), clause(ge(X, 0))],
            objective,
        )


class TestPointErrors:
    @pytest.mark.parametrize(
        "objective, at, message",
        [
            pytest.param(
                "MAXIMIZE when t.product = 'A': at(previous: x) over (t.period within t.product)",
                "at(previous: x) over (t.period within t.product)",
                "'at(previous: x) over (t.period within t.product)' reads more than one position over the kept rows "
                "(t.period = 2, 3), so the objective would be produced more than once",
                id="relative",
            ),
            pytest.param(
                "MAXIMIZE at(first: x) over (t.period within t.product)",
                "at(first: x) over (t.period within t.product)",
                "the objective (per ()) does not determine the timeline t.product: its rows span t.product = 'A', 'B'",
                id="two-timelines",
            ),
        ],
    )
    def test_the_objective_is_produced_once(self, decidb_cli, objective, at, message):
        """D72: a root frame read from more than one position is two objectives. The first
        period, which has no previous one, reads none and is no variant (D84): the anchors that
        read differ at periods 2 and 3. Over two products' rows, the objective's one class
        spans two timelines first (D75). The error points at the frame."""
        decidb_cli.assert_error_at(
            _edge("x <= t.v", objective=objective), kind="Invalid Input Error", at=at, word=message
        )

    def test_a_class_spanning_timelines_names_its_key_as_written(self, decidb_cli):
        """D75: the subject and the span of one message name the `per` key by the text the query wrote, not by the
        column's own spelling (`cost` prints quoted)."""
        key = "t.cost"
        rows = ((1, 1, "A", 1, 4), (2, 1, "B", 1, 6))
        sql = f"""SELECT id, x {table('t', ('id', 'cost', 'product', 'period', 'v'), rows)} DECIDE x(INT)
            SUCH THAT x <= 9 AND per {key}: x >= at(first: t.v) over (t.period within t.product) MAXIMIZE sum(x)"""
        decidb_cli.assert_error_at(
            sql,
            kind="Invalid Input Error",
            at="at(first: t.v) over (t.period within t.product)",
            word=f"per {key} does not determine the timeline t.product: {key} = 1 spans t.product = 'A', 'B'",
        )

    @pytest.mark.smoke
    def test_the_objective_falls_back_once(self, decidb_cli):
        """D82: two rows of one position that both reach the `else` read it at their own row,
        5 and 2 here, so the objective would be two values."""
        rows = ((1, "A", 1, 4, 5), (2, "A", 1, 4, 2))
        decidb_cli.assert_error_at(
            _edge("x <= t.v", objective="MAXIMIZE at(previous else t.w: x) over (t.period)", rows=rows),
            kind="Invalid Input Error",
            at="at(previous else t.w: x) over (t.period)",
            word="'at(previous else t.w: x) over (t.period)' falls back to more than one value over the kept rows, "
            "so the objective would be produced more than once",
        )

    def test_a_missing_position_drops_the_objective_term(self, decidb_cli, scope_solver):
        """D84: a frame at the objective's root that selects no position has no value, so its
        term is dropped, as a NULL objective term is; `sum(x)` beside it still counts."""
        rows = ((1, "A", 1, 4, 2),)
        _judged(
            decidb_cli,
            scope_solver,
            _edge("x <= t.v", objective="MAXIMIZE sum(x) + at(previous: x) over (t.period)", rows=rows),
            table_rows(EDGE, rows),
            [Decision("x")],
            [CAP, clause(le(X, Col("v")))],
            Objective(ObjSense.MAXIMIZE, reduce("sum", X) + At(previous(), X, Over("period"))),
        )

    @pytest.mark.parametrize(
        "clause_sql, body, sense",
        [
            pytest.param(
                "max(x) by (t.product) >= at(previous: t.v) over (t.period within t.product)",
                ge(reduce("max", X, by=("product",)), At(previous(), Col("v"), TIMELINE)),
                ObjSense.MINIMIZE,
                id="hard-max-bound",
            ),
            pytest.param(
                "min(x) by (t.product) <= at(previous: t.v) over (t.period within t.product) - 4",
                le(reduce("min", X, by=("product",)), At(previous(), Col("v"), TIMELINE) - 4),
                ObjSense.MAXIMIZE,
                id="hard-min-bound",
            ),
        ],
    )
    def test_a_bound_over_groups_takes_its_tightest_frame_value(
        self, scope_solver, decidb_cli, clause_sql, body, sense
    ):
        """D85: a frame bound of a clause over groups that differs within a group is the group's
        tightest value among the anchors where it has one, which execution takes (no side
        table can read a frame). Here A's anchors read 4 and 6, B's 7, so the largest
        x of A is at least 6 and of B at least 7 (13); the least of A at most 0 and of B at most
        3, the others at their bound 9 (30)."""
        sql = _edge(clause_sql, objective=f"{sense.name} sum(x)")
        objective = Objective(sense, reduce("sum", X))
        rows = table_rows(EDGE, EDGE_ROWS)
        _judged(decidb_cli, scope_solver, sql, rows, [Decision("x")], [CAP, clause(body)], objective)

    def test_an_equal_frame_bound_with_two_values_in_a_group(self, decidb_cli):
        """D85 under `=`: a group's anchors reading two values bound one instance two ways, the
        message a column bound gives (the frame named as written)."""
        decidb_cli.assert_error_at(
            _edge("sum(x) by (t.product) = at(previous: t.v) over (t.period within t.product)"),
            kind="Invalid Input Error",
            at="at(previous: t.v) over (t.period within t.product)",
            word="(4.0 and 6.0) in the group t.product = 'A'",
        )

    def test_an_equal_frame_bound_in_a_group_with_no_member(self, decidb_cli, scope_solver):
        """The same two values in a group whose reducer's `when` keeps no row: 'A' has no instance, so nothing reads
        its bound and only the cap holds there, while 'B' is held at its one value, 7."""
        sql = _edge("sum(when t.product = 'B': x) by (t.product) = at(previous: t.v) over (t.period within t.product)")
        members = reduce("sum", X, when=lambda r: r["product"] == "B", by=("product",))
        clauses = [CAP, clause(eq(members, At(previous(), Col("v"), TIMELINE)))]
        _judged(decidb_cli, scope_solver, sql, table_rows(EDGE, EDGE_ROWS), [Decision("x")], clauses, MAXIMIZE_X)

    @pytest.mark.parametrize(
        "clause_sql, body",
        [
            pytest.param(
                "sum(x) <= sum(at(previous: t.v) over (t.period within t.product))",
                le(reduce("sum", X), reduce("sum", At(previous(), Col("v"), TIMELINE))),
                id="bound-reducer",
            ),
            pytest.param(
                "sum(x) <= sum(per t.product: at(previous: t.v) over (t.period within t.product))",
                le(reduce("sum", X), reduce("sum", At(previous(), Col("v"), TIMELINE), per=("product",))),
                id="bound-reducer-per-position",
            ),
            pytest.param(
                "per t.product: sum(x) by (t.product) <= "
                "sum(per t.product: at(first: t.v) over (t.period within t.product)) by (t.product)",
                le(
                    reduce("sum", X, by=("product",)),
                    reduce("sum", At(FIRST, Col("v"), TIMELINE), per=("product",), by=("product",)),
                ),
                id="bound-reducer-per-timeline",
            ),
            pytest.param(
                "sum(x) <= avg(at(previous: t.v) over (t.period within t.product))",
                le(reduce("sum", X), reduce("avg", At(previous(), Col("v"), TIMELINE))),
                id="avg",
            ),
            pytest.param(
                "sum(x) <= min(at(previous: t.v) over (t.period within t.product))",
                le(reduce("sum", X), reduce("min", At(previous(), Col("v"), TIMELINE))),
                id="min",
            ),
            pytest.param(
                "sum(x) <= count(at(previous: t.v) over (t.period within t.product))",
                le(reduce("sum", X), reduce("count", At(previous(), Col("v"), TIMELINE))),
                id="count",
            ),
            pytest.param(
                "sum(x + max(at(previous: t.v) over (t.period within t.product)) by (t.product)) <= 40",
                le(reduce("sum", X + reduce("max", At(previous(), Col("v"), TIMELINE), by=("product",))), 40),
                id="inside-a-reducer-over-decisions",
            ),
        ],
    )
    def test_a_reducer_over_data_reading_a_frame(self, decidb_cli, scope_solver, clause_sql, body):
        """A reducer over data whose argument reads a frame is computed by execution after the
        frames (no side table can read one), each class of its own `per` once per signature, the
        frame by its keys (D82). Over A (v 4, 6, 1) and B (v 7, 3): the previous
        values are 4, 6 and 7, 17, read from three positions under `per t.product` too; each
        product's first value is one signature, its timeline, so A's sum is at most 4 and B's 7
        (11); their mean is 17/3, their least 4 and their count 3; A's largest previous value is
        6 and B's 7, so `sum(x) + 3 * 6 + 2 * 7 <= 40`."""
        per = ("product",) if clause_sql.startswith("per ") else PER_ROW
        rows = table_rows(EDGE, EDGE_ROWS)
        _judged(
            decidb_cli, scope_solver, _edge(clause_sql), rows, [Decision("x")], [CAP, clause(body, per=per)], MAXIMIZE_X
        )

    @pytest.mark.parametrize(
        "clause_sql, bound",
        [
            pytest.param(
                "sum(x) by (t.product) <= at(last: t.v) over (t.period within t.product)",
                At(LAST, Col("v"), TIMELINE),
                id="last-point",
            ),
            pytest.param(
                "sum(x) by (t.product) <= sum(from first to last: t.v) over (t.period within t.product) - 5",
                Range("sum", FIRST, LAST, Col("v"), TIMELINE) - 5,
                id="whole-timeline-range",
            ),
        ],
    )
    def test_a_bound_over_groups_with_one_value_per_group(self, decidb_cli, scope_solver, clause_sql, bound):
        """A frame on the bound side of a clause over groups is read when it has one value per
        group: `last`, or a range from `first` to `last`, over a timeline the group key holds.
        It takes no tightest value, so no side table is needed."""
        body = le(reduce("sum", X, by=("product",)), bound)
        _judged(
            decidb_cli,
            scope_solver,
            _edge(clause_sql),
            table_rows(EDGE, EDGE_ROWS),
            [Decision("x")],
            [CAP, clause(body)],
            MAXIMIZE_X,
        )

    @pytest.mark.parametrize(
        "objective_sql, objective",
        [
            pytest.param(
                "MINIMIZE max(x) - at(first: x) over (t.id)",
                Objective(ObjSense.MINIMIZE, reduce("max", X) - At(FIRST, X, Over("id"))),
                id="decision-frame",
            ),
            pytest.param(
                "MAXIMIZE min(x) + 2 * at(last: x) over (t.id)",
                Objective(ObjSense.MAXIMIZE, reduce("min", X) + 2 * At(LAST, X, Over("id"))),
                id="beside-min",
            ),
        ],
    )
    def test_a_frame_beside_a_min_or_max_in_the_objective(self, decidb_cli, scope_solver, objective_sql, objective):
        """The objective's terms beside its MIN or MAX keep the objective's own path, a
        frame's among them: one value where it reads one timeline."""
        _judged(
            decidb_cli,
            scope_solver,
            _edge("x <= t.v", objective=objective_sql),
            table_rows(EDGE, EDGE_ROWS),
            [Decision("x")],
            [CAP, clause(le(X, Col("v")))],
            objective,
        )

    def test_a_present_null_payload_is_no_value(self, decidb_cli, scope_solver):
        """D84: a NULL read at the selected row is a NULL bound, as a NULL read at the row is,
        so that instance is skipped."""
        rows = ((1, "A", 1, None, 2), (2, "A", 2, 6, 1))
        _judged(
            decidb_cli,
            scope_solver,
            _edge("x <= at(previous: t.v) over (t.period)", rows=rows),
            table_rows(EDGE, rows),
            [Decision("x")],
            [CAP, clause(le(X, At(previous(), Col("v"), Over("period"))))],
            MAXIMIZE_X,
        )

    def test_a_null_no_anchor_selects_is_never_read(self, decidb_cli, scope_solver):
        """Only selected rows are read: the last period's NULL is no anchor's previous one."""
        rows = ((1, "A", 1, 4, 2), (2, "A", 2, None, 1))
        _judged(
            decidb_cli,
            scope_solver,
            _edge("x <= at(previous: t.v) over (t.period)", rows=rows),
            table_rows(EDGE, rows),
            [Decision("x")],
            [CAP, clause(le(X, At(previous(), Col("v"), Over("period"))))],
            MAXIMIZE_X,
        )

    def test_diagnose_names_no_internal(self, decidb_cli):
        """F18_cap_kept is infeasible: the first period keeps its cap of 10 beside x1 >= 11,
        and its frame comparison is skipped, so DIAGNOSE finds the conflict there."""
        result = run_diagnose(decidb_cli, F18_CAP_KEPT.sql)
        assert result.returncode == 0, result.stderr
        assert diagnose_rows(result), result.stdout
        assert_no_internal_leak(result, "DIAGNOSE of a frame clause")


# ---------------------------------------------------------------------------
# Range selectors
# ---------------------------------------------------------------------------

RANGE_CASES = [pytest.param(case, id=case.name) for case in CASES if case.phase == 5]

#: A position as written, and as the oracle states it.
POSITIONS = [
    ("first", FIRST),
    ("last", LAST),
    ("previous", previous()),
    ("2 previous", previous(2)),
    ("next", next_()),
    ("2 next", next_(2)),
]
#: `else`, `all`, and neither, as written and as the oracle's keywords.
POLICIES = [("", {}), (" else 1", {"fallback": Const(1)}), (" all", {"all": True})]


#: Each row's own offset `k` -- 0, negative, NULL and past the edge among them -- and stride `d`.
COUNTED = ("id", "product", "period", "v", "k", "d")
COUNTED_ROWS = (
    (1, "A", 1, 4, 1, 2),
    (2, "A", 2, 6, 1, 1),
    (3, "A", 3, 1, 2, 3),
    (4, "A", 4, 8, -1, 1),
    (5, "A", 5, 3, 0, 2),
    (6, "A", 6, 5, None, 1),
    (7, "B", 1, 7, 5, 1),
    (8, "B", 2, 2, 1, None),
)
K, D, V = Col("k"), Col("d"), Col("v")


def _counted(clause_sql, objective="MAXIMIZE sum(x)", rows=COUNTED_ROWS, decide="x INT"):
    return f"""SELECT id, x {table('t', COUNTED, rows)} DECIDE {decide}
        SUCH THAT x <= 9 AND {clause_sql} {objective} ORDER BY id"""


class TestOffsetsAndStrides:
    """An offset and a stride are data read at the anchor's row (D77).

    Cites: D77, D82, D84.
    """

    @pytest.mark.parametrize("cyclic", [False, True], ids=["open", "cyclic"])
    @pytest.mark.parametrize(
        "sql, build",
        [
            pytest.param(
                "x <= at(1 + 1 previous: t.v) over ({})", lambda o: le(X, At(previous(2), V, o)), id="constant"
            ),
            pytest.param("x <= at(t.k previous: t.v) over ({})", lambda o: le(X, At(previous(K), V, o)), id="previous"),
            pytest.param("x <= at(k next: t.v) over ({})", lambda o: le(X, At(next_(K), V, o)), id="next"),
            # A NULL offset names no position, so its `else` stands in for none.
            pytest.param(
                "x <= at(t.k + 1 previous else t.d: t.v) over ({})",
                lambda o: le(X, At(previous(K + 1), V, o, fallback=D)),
                id="expression-and-else",
            ),
            pytest.param(
                "x <= at(t.k previous else 3: x) over ({}) + 1",
                lambda o: le(X, At(previous(K), X, o, fallback=Const(3)) + 1),
                id="decision",
            ),
            pytest.param(
                "x <= at((SELECT 2) previous: t.v) over ({})", lambda o: le(X, At(previous(2), V, o)), id="subquery"
            ),
            # Each end and the stride, over data and over decisions (a helper per window).
            pytest.param(
                "x <= sum(from t.k previous to t.d next every 1 + 1: t.v) over ({})",
                lambda o: le(X, Range("sum", previous(K), next_(D), V, o, every=2)),
                id="both-ends",
            ),
            pytest.param(
                "sum(from t.k previous to t.k next else 1: x) over ({}) <= 12",
                lambda o: le(Range("sum", previous(K), next_(K), X, o, fallback=Const(1)), 12),
                id="ends-over-decisions",
            ),
            pytest.param(
                "x <= max(from t.k previous to next all: t.v) over ({})",
                lambda o: le(X, Range("max", previous(K), next_(), V, o, all=True)),
                id="end-and-all",
            ),
            # A stride of the row parts a range whose ends do not move with it.
            pytest.param(
                "sum(from first to last every t.d: x) over ({}) <= 12",
                lambda o: le(Range("sum", FIRST, LAST, X, o, every=D), 12),
                id="stride-over-decisions",
            ),
            pytest.param(
                "x <= avg(from first to last every t.d: t.v) over ({})",
                lambda o: le(X, Range("avg", FIRST, LAST, V, o, every=D)),
                id="stride-over-data",
            ),
        ],
    )
    def test_each_place_reads_its_row(self, decidb_cli, scope_solver, sql, build, cyclic):
        """An offset at a point and at either end of a range, and a stride, each a constant
        expression or a column, on an open and a cyclic order: 0 is the anchor's own position, a
        negative offset goes the other way, and NULL skips the instance."""
        over = f"t.period{' cyclic' if cyclic else ''} within t.product"
        body = build(Over("period", cyclic=cyclic, within=("product",)))
        rows = table_rows(COUNTED, COUNTED_ROWS)
        _judged(
            decidb_cli, scope_solver, _counted(sql.format(over)), rows, [Decision("x")], [CAP, clause(body)], MAXIMIZE_X
        )

    @pytest.mark.parametrize("count", ["at(NULL previous", "sum(from first to last every NULL"])
    def test_a_null_constant_names_no_position(self, decidb_cli, scope_solver, count):
        """Every instance is skipped, as for a column that is NULL everywhere."""
        sql = _counted(f"x <= {count}: t.v) over (t.period within t.product)")
        warning = f"'x <= {count}: t.v) over (t.period within t.product)' constrains nothing"
        reached = answer(decidb_cli, sql, [warning, missing_data(len(COUNTED_ROWS))])
        assert [row["x"] for row in reached] == [9] * len(COUNTED_ROWS)

    # Rows 1 to 3 share period 2 of one keyed decision, so they are one position; rows 1 and 3 hold one offset.
    TIED = (
        (1, "A", 2, 4, 1, 1),
        (2, "A", 2, 4, 0, 1),
        (3, "A", 2, 4, 1, 1),
        (4, "A", 1, 2, 1, 1),
        (5, "A", 3, 3, 1, 1),
    )

    @pytest.mark.parametrize(
        "sql, body",
        [
            pytest.param(
                "per t.product: y <= at(t.k previous: x) over (t.period within t.product)",
                le(Var("y"), At(previous(K), X, TIMELINE)),
                id="point",
            ),
            pytest.param(
                "per t.product: y <= sum(from t.k previous to 0 next else t.d: x) over (t.period within t.product)",
                le(Var("y"), Range("sum", previous(K), next_(0), X, TIMELINE, fallback=D)),
                id="range",
            ),
            pytest.param(
                "per t.product: y <= sum(from first to last every t.k + 1: x) over (t.period within t.product)",
                le(Var("y"), Range("sum", FIRST, LAST, X, TIMELINE, every=K + 1)),
                id="stride",
            ),
        ],
    )
    def test_two_offsets_at_one_position_are_two_variants(self, decidb_cli, scope_solver, sql, body):
        """The columns an offset and a stride read are fields of the signature (D82), so the rows
        of one position holding two offsets state two instances, each reading its own window: `y`
        is held by both."""
        written = f"""SELECT id, x, y {table('t', COUNTED, self.TIED)} DECIDE per t.period: x INT, per (): y INT
            SUCH THAT x <= 9 AND {sql} MAXIMIZE 9 * y - sum(x) ORDER BY id"""
        rows = table_rows(COUNTED, self.TIED)
        decisions = [Decision("x", ("period",)), Decision("y", GLOBAL)]
        stated = clause(body, per=("product",))
        anchors = [instance.row for instance in AnrModel(rows, decisions).instances(stated)]
        assert {0, 1} <= set(anchors) and 2 not in anchors
        objective = Objective(ObjSense.MAXIMIZE, 9 * Var("y") - reduce("sum", X))
        _judged(decidb_cli, scope_solver, written, rows, decisions, [CAP, stated], objective)

    def test_a_point_in_a_square_keeps_its_offset(self, decidb_cli_gurobi):
        """A point a square reads becomes the range of its one position, offset and all: the
        optimum is the one reached with the frame pinned to a decision of its own, which a linear
        clause reads in place. A square of two decisions runs on Gurobi alone."""
        frame = "at(t.k previous else 0: x) over (t.period within t.product)"
        kept = "when t.k IS NOT NULL: "
        squared = _counted("x >= t.v", f"MINIMIZE sum({kept}power(x - {frame}, 2))", decide="x REAL")
        pinned = _counted(f"x >= t.v AND z = {frame}", f"MINIMIZE sum({kept}power(x - z, 2))", decide="x REAL, z REAL")
        rows = table_rows(COUNTED, COUNTED_ROWS)
        model = AnrModel(rows, [])

        def distance(sql, warnings=()):
            found = {row["id"]: float(row["x"]) for row in answer(decidb_cli_gurobi, sql, warnings)}
            read = At(previous(K), Col(lambda row: found[row["id"]]), TIMELINE, fallback=Const(0))
            pairs = model._scope_values(read, None, PER_ROW, range(len(rows)))
            return sum((found[rows[t]["id"]] - form.get("", 0.0)) ** 2 for t, form in pairs)

        no_offset = [missing_data(sum(row["k"] is None for row in rows))]
        assert distance(squared) == pytest.approx(distance(pinned, no_offset), abs=1e-3)

    @pytest.mark.parametrize(
        "clause_sql, message, at",
        [
            pytest.param(
                "x <= at(1.5 previous: t.v) over (t.id)", "'1.5' in a frame is not a whole number", "1.5", id="fraction"
            ),
            pytest.param(
                "x <= sum(from t.v / 2 previous to next: t.v) over (t.id)",
                "'t.v / 2' in a frame is not a whole number",
                "t.v / 2",
                id="fractional-type",
            ),
            pytest.param(
                "x <= sum(from first to last every t.k: t.v) over (t.id)",
                "'-1' in a frame is not a positive whole number",
                "sum(from",
                id="negative-stride",
            ),
            pytest.param(
                "x <= at(x previous: t.v) over (t.id)",
                "'x' is a decision, which a frame's offset, order key and within cannot read",
                "x previous",
                id="decision",
            ),
            pytest.param(
                "x <= at(max(t.k) previous: t.v) over (t.id)",
                "a reducer is not allowed in when, per, by or a frame's offset or order key",
                "max(t.k)",
                id="reducer",
            ),
        ],
    )
    def test_a_refused_offset_or_stride(self, decidb_cli, clause_sql, message, at):
        """A type that can hold fractions, a stride below 1, a decision and a reducer."""
        kind = "Invalid Input Error" if "positive" in message else "Binder Error"
        decidb_cli.assert_error_at(_counted(clause_sql), kind=kind, at=at, word=message)


def _range_sql(reducer, start, end, every, policy, payload, cyclic=False, within="t.product"):
    step = f" every {every}" if every != 1 else ""
    over = f"t.period{' cyclic' if cyclic else ''} within {within}"
    return f"{reducer}(from {start} to {end}{step}{policy}: {payload}) over ({over})"


def _range(reducer, start, end, every, policy, payload, cyclic=False):
    return Range(
        reducer, start, end, payload, Over("period", cyclic=cyclic, within=("product",)), every=every, **policy
    )


class TestRange:
    @pytest.mark.parametrize("case", RANGE_CASES)
    def test_the_engine_answers_each_fixture(self, decidb_cli, scope_solver, case):
        """F5-F7 and the range edge cases: the oracle's optimum, or the error the data
        raises."""
        result = decidb_cli.execute_raw(case.sql)
        assert_no_internal_leak(result, case.name)
        if case.error:
            case.assert_raised(result.stderr)
            return
        model = case.model()
        warnings = model.warnings(case.clauses, case.objective)
        assert result.returncode == 0 and not decidb_cli.settle_warnings(result.stderr, warnings).strip(), result.stderr
        reached = judge_language(model, answer(decidb_cli, case.sql, warnings), case.clauses, case.objective)
        expected = model.solve(scope_solver, case.clauses, case.objective)
        assert expected.status == SolverStatus.OPTIMAL, expected.status
        assert reached == pytest.approx(expected.objective, abs=SOLVER)

    @pytest.mark.parametrize(
        "start_sql, end_sql, every, policy_name, cyclic",
        [
            # A reversed window, one that reads no position, and a missing position the `else` charges (every 2).
            pytest.param("previous", "first", 2, "else", False, id="first-previous-2-else-open"),
            # `all` meeting a missing position skips the window, on every anchor.
            pytest.param("previous", "2 next", 1, "all", False, id="2_next-previous-1-all-open"),
            # A cyclic window wraps past the end and visits a row twice.
            pytest.param("first", "next", 1, "default", True, id="next-first-1-default-cyclic"),
            # Missing positions with no `else`: a partial window, and one that reads nothing.
            pytest.param("2 previous", "previous", 1, "default", False, id="previous-2_previous-1-default-open"),
            # A window whose ends do not move with the anchor.
            pytest.param("first", "first", 1, "default", False, id="first-first-1-default-open"),
            # An `else` standing in for more than one missing position.
            pytest.param("first", "2 next", 1, "else", False, id="2_next-first-1-else-open"),
        ],
    )
    def test_the_ends_of_a_range(self, decidb_cli, scope_solver, start_sql, end_sql, every, policy_name, cyclic):
        """A range over decisions, one case per branch of the window listing (ListRangeWindows):
        a reversed range, `all` meeting a missing position and a range of missing positions with
        no `else` read nothing and skip their instance; the rest are a helper per window, judged
        by the oracle."""
        start, end = dict(POSITIONS)[start_sql], dict(POSITIONS)[end_sql]
        policy_sql, policy = POLICIES[["default", "else", "all"].index(policy_name)]
        frame = _range_sql("sum", start_sql, end_sql, every, policy_sql, "x", cyclic)
        body = le(_range("sum", start, end, every, policy, X, cyclic), 7)
        _judged(
            decidb_cli,
            scope_solver,
            _edge(f"{frame} <= 7"),
            table_rows(EDGE, EDGE_ROWS),
            [Decision("x")],
            [CAP, clause(body)],
            MAXIMIZE_X,
        )

    @pytest.mark.parametrize(
        "reducer, policy_sql, policy, start_sql, start, end_sql, end",
        [
            pytest.param(reducer, *POLICIES[p], *ends, id=f"{window}-{name}-{reducer}")
            for window, ends in {
                "around": ("previous", previous(), "next", next_()),
                "timeline": ("first", FIRST, "last", LAST),
                "before": ("2 previous", previous(2), "previous", previous()),
                "reversed": ("next", next_(), "previous", previous()),
            }.items()
            # `first to last` reads every row and `next to previous` none, so either lists its windows one way
            # whatever the policy; `around` and `before` read each policy.
            for p, name in enumerate(["default", "else", "all"])
            if p == 0 or window not in ("timeline", "reversed")
            # max takes min's path.
            for reducer in ["sum", "avg", "min", "count"]
        ],
    )
    def test_a_range_over_data_is_a_value(
        self, decidb_cli, scope_solver, reducer, policy_sql, policy, start_sql, start, end_sql, end
    ):
        """A range over data is one value per anchor, its reducer's: on the bound side, its
        instance skipped where it reads nothing (`count` reads 0 there, but under `all`)."""
        frame = _range_sql(reducer, start_sql, end_sql, 1, policy_sql, "t.v")
        body = le(X, _range(reducer, start, end, 1, policy, Col("v")))
        _judged(
            decidb_cli,
            scope_solver,
            _edge(f"x <= {frame}"),
            table_rows(EDGE, EDGE_ROWS),
            [Decision("x")],
            [CAP, clause(body)],
            MAXIMIZE_X,
        )

    @pytest.mark.parametrize(
        "reducer, sense, bound, objective",
        [
            pytest.param("max", "<=", 6, MAXIMIZE_X, id="max-easy"),
            pytest.param("max", ">=", 8, Objective(ObjSense.MINIMIZE, reduce("sum", X)), id="max-hard"),
            pytest.param("min", ">=", 2, Objective(ObjSense.MINIMIZE, reduce("sum", X)), id="min-easy"),
            pytest.param("min", "<=", 1, MAXIMIZE_X, id="min-hard"),
            pytest.param("max", "=", 5, MAXIMIZE_X, id="max-equal"),
            pytest.param("avg", ">=", 4.5, Objective(ObjSense.MINIMIZE, reduce("sum", X)), id="avg"),
            pytest.param("sum", "=", 9, MAXIMIZE_X, id="sum-equal"),
        ],
    )
    def test_each_reducer_over_decisions(self, decidb_cli, scope_solver, reducer, sense, bound, objective):
        """A helper per window, pinned on the side its comparison pushes it: a MAX pushed
        down and a MIN pushed up by their envelope, the other way by their closing side,
        both under `=`. A missing position reads the `else`, 2, as one of the values."""
        frame = _range_sql(reducer, "previous", "next", 1, " else 2", "x")
        body = {"<=": le, ">=": ge, "=": eq}[sense](
            _range(reducer, previous(), next_(), 1, {"fallback": Const(2)}, X), bound
        )
        verb = "MINIMIZE" if objective.sense == ObjSense.MINIMIZE else "MAXIMIZE"
        _judged(
            decidb_cli,
            scope_solver,
            _edge(f"{frame} {sense} {bound}", objective=f"{verb} sum(x)"),
            table_rows(EDGE, EDGE_ROWS),
            [Decision("x")],
            [CAP, clause(body)],
            objective,
        )

    @pytest.mark.parametrize(
        "clause_sql, body, rows, key, counts",
        [
            pytest.param(
                "x <= sum(from first to last: x) over (t.period within t.product) - 4",
                le(X, _range("sum", FIRST, LAST, 1, {}, X) - 4),
                EDGE_ROWS,
                PER_ROW,
                {"num_vars": 5 + 2, "num_rows": 5 + 2},
                id="a-helper-per-timeline",
            ),
            pytest.param(
                "sum(from previous to next: x) over (t.period within t.product) <= 7",
                le(_range("sum", previous(), next_(), 1, {}, X), 7),
                EDGE_ROWS,
                PER_ROW,
                {"num_vars": 5, "num_rows": 5},
                id="a-helper-per-position",
            ),
            pytest.param(
                "sum(from previous to next: x) over (t.period within t.product) <= 7",
                le(_range("sum", previous(), next_(), 1, {}, X), 7),
                ((1, "A", 1, 4, 2), (2, "A", 1, 6, 1), (3, "A", 2, 1, 3)),
                ("product", "period"),
                {"num_vars": 2, "num_rows": 2},
                id="tied-rows-share-a-position",
            ),
        ],
    )
    def test_a_helper_per_window(self, decidb_cli, tmp_path, scope_solver, clause_sql, body, rows, key, counts):
        """A range over decisions is a helper per window, defined once: one per timeline
        when neither end depends on the anchor -- n terms in one definition, not n of them
        -- and one per position otherwise, the tied rows of a position -- reading one
        instance of `x` there (D73) -- sharing it. A bound on the range alone is a row
        reading it (deck p. 115), into which a window read by one or two rows is written
        (D89): the decisions alone, a row per distinct anchor window (tied rows read one window)."""
        decide = "x(INT)" if key == PER_ROW else f"per {', '.join('t.' + k for k in key)}: x(INT)"
        sql = _edge(clause_sql, decide=decide, rows=rows)
        assert dump_counts(decidb_cli.dump_model(sql, tmp_path / "model.dump")) == counts
        _judged(
            decidb_cli,
            scope_solver,
            sql,
            table_rows(EDGE, rows),
            [Decision("x", key)],
            [CAP, clause(body)],
            MAXIMIZE_X,
        )

    @pytest.mark.parametrize(
        "clause_sql, body, objective",
        [
            pytest.param(
                "abs(x - avg(from previous to next: x) over (t.period within t.product)) <= 1",
                le(Abs(X - _range("avg", previous(), next_(), 1, {}, X)), 1),
                "MAXIMIZE sum(x)",
                id="abs",
            ),
            pytest.param(
                "abs(sum(from previous to next: x) over (t.period within t.product) - 9) <= 2",
                le(Abs(_range("sum", previous(), next_(), 1, {}, X) - 9), 2),
                "MINIMIZE sum(x)",
                id="abs-of-the-range-alone",
            ),
            pytest.param(
                "x + sum(from previous to next: x) over (t.period within t.product) <> 10",
                ne(X + _range("sum", previous(), next_(), 1, {}, X), 10),
                "MAXIMIZE sum(x)",
                id="not-equal",
            ),
            pytest.param(
                "sum(sum(from previous to next else 0: x) over (t.period within t.product)) by (t.product) " "<= 12",
                le(
                    reduce("sum", _range("sum", previous(), next_(), 1, {"fallback": Const(0)}, X), by=("product",)), 12
                ),
                "MAXIMIZE sum(x)",
                id="inside-a-reducer",
            ),
            pytest.param(
                "max(min(from first to last: x) over (t.period within t.product)) >= 3",
                ge(reduce("max", _range("min", FIRST, LAST, 1, {}, X)), 3),
                "MINIMIZE sum(x)",
                id="inside-a-max",
            ),
            pytest.param(
                "t.w * sum(from previous to next: x) over (t.period within t.product) <= 9",
                le(Col("w") * _range("sum", previous(), next_(), 1, {}, X), 9),
                "MAXIMIZE sum(x)",
                id="data-coefficient",
            ),
            pytest.param(
                "x <= max(from previous to previous: x) over (t.period within t.product) + 2 "
                "AND x <= t.v + at(previous else 0: x) over (t.period within t.product)",
                le(X, _range("max", previous(), previous(), 1, {}, X) + 2),
                "MAXIMIZE sum(x)",
                id="beside-a-point-frame",
            ),
        ],
    )
    def test_a_range_composes(self, decidb_cli, scope_solver, clause_sql, body, objective):
        """The helper is an ordinary keyed decision to every rewrite after it: ABS -- whose rows
        over the helper alone stay one per row, since no key names its windows --, `<>`, a
        reducer around it, a data factor, a point frame beside it."""
        sense = ObjSense.MINIMIZE if objective.startswith("MINIMIZE") else ObjSense.MAXIMIZE
        clauses = [CAP, clause(body)]
        if "AND x <= t.v +" in clause_sql:
            clauses.append(clause(le(X, Col("v") + At(previous(), X, TIMELINE, fallback=Const(0)))))
        _judged(
            decidb_cli,
            scope_solver,
            _edge(clause_sql, objective=objective),
            table_rows(EDGE, EDGE_ROWS),
            [Decision("x")],
            clauses,
            Objective(sense, reduce("sum", X)),
        )

    @pytest.mark.parametrize(
        "objective_sql, objective",
        [
            pytest.param(
                "MAXIMIZE sum(x) - 2 * sum(from first to last: x) over (t.id)",
                reduce("sum", X) - 2 * Range("sum", FIRST, LAST, X, Over("id")),
                id="beside-a-reducer",
            ),
            pytest.param(
                "MINIMIZE sum(max(from previous to next else 0: x) over (t.period within t.product))",
                reduce("sum", Range("max", previous(), next_(), X, TIMELINE, fallback=Const(0))),
                id="a-sum-of-ranges",
            ),
            pytest.param(
                "MAXIMIZE sum(from first to last: t.w * x) over (t.id)",
                Range("sum", FIRST, LAST, Col("w") * X, Over("id")),
                id="one-timeline",
            ),
        ],
    )
    def test_a_range_in_the_objective(self, decidb_cli, scope_solver, objective_sql, objective):
        """A range in the objective's root reads one value when its window is the whole
        timeline (D72); a reducer over ranges reads one per anchor."""
        sense = ObjSense.MINIMIZE if objective_sql.startswith("MINIMIZE") else ObjSense.MAXIMIZE
        clauses = [CAP, clause(ge(X, Col("w")))]
        _judged(
            decidb_cli,
            scope_solver,
            _edge("x >= t.w", objective=objective_sql),
            table_rows(EDGE, EDGE_ROWS),
            [Decision("x")],
            clauses,
            Objective(sense, objective),
        )

    def test_a_relative_range_in_the_objective_is_produced_more_than_once(self, decidb_cli):
        decidb_cli.assert_error_at(
            _edge(
                "x <= t.v",
                objective="MAXIMIZE when t.product = 'A': sum(from previous to next: x) over (t.period within t.product)",
            ),
            kind="Invalid Input Error",
            at="sum(from previous to next: x)",
            word=ScopeError.PHRASES["objective_variants"],
        )

    def test_a_keyed_payload_and_a_decision_else(self, decidb_cli, scope_solver):
        """A payload over a decision keyed per product reads its instance at each selected
        row; an `else` over the anchor's own decision reads it once per missing position,
        so the window splits at each anchor that reaches it."""
        sql = _edge(
            "y <= 6 AND x <= t.v AND sum(from previous to next else x: y + x) over (t.period within t.product) "
            "<= 20",
            decide="x(INT), per t.product: y(INT)",
            objective="MAXIMIZE sum(x) + sum(y)",
            select="x, y",
        )
        frame = Range("sum", previous(), next_(), Y + X, TIMELINE, fallback=X)
        clauses = [CAP, clause(le(Y, 6)), clause(le(X, Col("v"))), clause(le(frame, 20))]
        _judged(
            decidb_cli,
            scope_solver,
            sql,
            table_rows(EDGE, EDGE_ROWS),
            [Decision("x"), Decision("y", ("product",))],
            clauses,
            Objective(ObjSense.MAXIMIZE, reduce("sum", X) + reduce("sum", Y)),
        )

    def test_under_per_a_range_is_one_variant_per_position(self, decidb_cli, tmp_path, scope_solver):
        """D82: a range under `per t.product` is a field by its keys (deck p. 99), so over x
        keyed per product the clause is one row per position of a product -- A's three and B's
        two, although B's window sums agree: five -- while one from `first` to `last` reads one
        timeline -- two."""
        decisions = [Decision("x", ("product",))]
        for clause_sql, body, rows in [
            (
                "per t.product: x <= sum(from previous to next: t.v) over (t.period within t.product)",
                le(X, _range("sum", previous(), next_(), 1, {}, Col("v"))),
                5,
            ),
            (
                "per t.product: x <= max(from first to last: t.v) over (t.period within t.product)",
                le(X, _range("max", FIRST, LAST, 1, {}, Col("v"))),
                2,
            ),
        ]:
            sql = _edge(clause_sql, decide="per t.product: x(INT)")
            scoped = clause(body, per=("product",))
            assert len(AnrModel(table_rows(EDGE, EDGE_ROWS), decisions).instances(scoped)) == rows
            assert dump_counts(decidb_cli.dump_model(sql, tmp_path / "model.dump"))["num_rows"] == rows
            _judged(decidb_cli, scope_solver, sql, table_rows(EDGE, EDGE_ROWS), decisions, [CAP, scoped], MAXIMIZE_X)

    def test_an_unused_else_is_never_evaluated(self, decidb_cli, scope_solver):
        """The `else` is read at the anchors that miss a position, and only there: a cast that
        fails on every other row raises nothing."""
        rows = ((1, "A", 1, 4, 2), (2, "A", 2, 6, 1), (3, "A", 3, 1, 3))
        texts = ("1", "none", "none")
        sql = f"""SELECT t.id, x FROM (VALUES {', '.join(f"({r[0]}, '{r[1]}', {r[2]}, {r[3]}, '{s}')"
                                                         for r, s in zip(rows, texts))}) t(id, product, period, v, s)
            DECIDE x(INT) SUCH THAT x <= 9 AND
                x <= sum(from previous to previous else CAST(t.s AS INTEGER): t.v) over (t.period)
            MAXIMIZE sum(x) ORDER BY t.id"""
        # The oracle casts `s` only where it reads the `else`, as the query must.
        fallback = Col(lambda row: int(row["s"]))
        body = le(X, Range("sum", previous(), previous(), Col("v"), Over("period"), fallback=fallback))
        data = table_rows(("id", "product", "period", "v", "s"), tuple(r[:4] + (s,) for r, s in zip(rows, texts)))
        _judged(decidb_cli, scope_solver, sql, data, [Decision("x")], [CAP, clause(body)], MAXIMIZE_X)

    def test_a_null_value_is_skipped(self, decidb_cli, scope_solver):
        """D84: a range skips a NULL among its values, as SQL's aggregate does -- `sum` adds
        the others, `count` counts them."""
        rows = ((1, "A", 1, None, 2), (2, "A", 2, 6, 1), (3, "A", 3, 1, 3))
        for reducer in ("sum", "count"):
            sql = _edge(f"x <= {reducer}(from previous to next: t.v) over (t.period)", rows=rows)
            body = le(X, Range(reducer, previous(), next_(), Col("v"), Over("period")))
            _judged(
                decidb_cli, scope_solver, sql, table_rows(EDGE, rows), [Decision("x")], [CAP, clause(body)], MAXIMIZE_X
            )

    def test_a_null_coefficient_is_no_member(self, decidb_cli, scope_solver):
        """D84: over decisions, a member whose coefficient is NULL is skipped as a NULL value
        is: the window sums the others, and one left with none reads nothing, so its anchor
        skips its instance."""
        rows = ((1, "A", 1, 4, None), (2, "A", 2, 6, 1), (3, "B", 1, 1, None))
        sql = _edge("sum(from first to last: t.w * x) over (t.period within t.product) <= 2", rows=rows)
        body = le(_range("sum", FIRST, LAST, 1, {}, Col("w") * X), 2)
        _judged(decidb_cli, scope_solver, sql, table_rows(EDGE, rows), [Decision("x")], [CAP, clause(body)], MAXIMIZE_X)

    @pytest.mark.parametrize(
        "clause_sql, body",
        [
            pytest.param(
                "x <= datediff('day', DATE '2020-01-01', max(from previous to next: t.d) over (t.id within t.g))",
                le(X, Range("max", previous(), next_(), DAYS, BY_ID_WITHIN_G)),
                id="date-max",
            ),
            pytest.param(
                "x <= sum(from previous to next else 0.5: t.n) over (t.id within t.g) * 2",
                le(X, Range("sum", previous(), next_(), Col("n"), BY_ID_WITHIN_G, fallback=Const(0.5)) * 2),
                id="fractional-else-over-whole-values",
            ),
            pytest.param(
                "x <= count(from previous to next else true: t.f) over (t.id within t.g)",
                le(X, Range("count", previous(), next_(), FLAG, BY_ID_WITHIN_G, fallback=Const(1.0))),
                id="boolean-count",
            ),
        ],
    )
    def test_a_range_over_data_reads_its_reducer_type(self, decidb_cli, scope_solver, clause_sql, body):
        """A range over data reduces with SQL's own aggregate: a DATE's maximum is a DATE, an
        INTEGER payload with `else 0.5` sums as a decimal (the binder gives both one type)."""
        sql = f"""SELECT t.id, x FROM (VALUES (1, 'a', DATE '2020-01-05', 1, false),
                  (2, 'a', DATE '2020-01-09', 2, true), (3, 'b', DATE '2020-01-02', 2, true)) t(id, g, d, n, f)
            DECIDE x(INT) SUCH THAT x <= 9 AND {clause_sql} MAXIMIZE sum(x) ORDER BY t.id"""
        rows = table_rows(DATA_RANGE, DATA_RANGE_ROWS)
        _judged(decidb_cli, scope_solver, sql, rows, [Decision("x")], [CAP, clause(body)], MAXIMIZE_X)


class TestRangeDeck:
    def test_example_2_rolling_range(self, decidb_cli, scope_solver):
        """Deck p. 45: demand over the previous, current and next period of the same product,
        bounded per tuple; a partial frame at each end keeps the positions that exist."""
        sql = f"""SELECT tid, produce {DECK_FROM}
            DECIDE produce(INT)
            SUCH THAT produce <= T.cap AND
                produce + sum(from previous to next: T.demand) over (T.period within T.productID) <= 15
            MAXIMIZE sum(produce) ORDER BY tid"""
        rolling = Range("sum", previous(), next_(), Col("demand"), Over("period", within=("productID",)))
        clauses = [clause(le(PRODUCE, Col("cap"))), clause(le(PRODUCE + rolling, 15))]
        _judged(
            decidb_cli,
            scope_solver,
            sql,
            _deck_rows(),
            [Decision("produce")],
            clauses,
            Objective(ObjSense.MAXIMIZE, reduce("sum", PRODUCE)),
        )

    @pytest.mark.parametrize("policy_sql, policy", POLICIES, ids=["default", "else-0", "all"])
    def test_example_6_boundary_policies(self, decidb_cli, scope_solver, policy_sql, policy):
        """Deck p. 49: the same rolling demand under each policy -- the default keeps a
        partial frame, `else 0` fills it, `all` requires all three positions (the first and
        last periods then have no instance)."""
        policy_sql = policy_sql.replace("else 1", "else 0")
        policy = {"fallback": Const(0)} if "fallback" in policy else policy
        sql = f"""SELECT tid, produce {DECK_FROM}
            DECIDE produce(INT)
            SUCH THAT produce <= T.cap AND
                produce <= sum(from previous to next{policy_sql}: T.demand) over (T.period within T.productID) - 6
            MAXIMIZE sum(produce) ORDER BY tid"""
        rolling = Range("sum", previous(), next_(), Col("demand"), Over("period", within=("productID",)), **policy)
        clauses = [clause(le(PRODUCE, Col("cap"))), clause(le(PRODUCE, rolling - 6))]
        _judged(
            decidb_cli,
            scope_solver,
            sql,
            _deck_rows(),
            [Decision("produce")],
            clauses,
            Objective(ObjSense.MAXIMIZE, reduce("sum", PRODUCE)),
        )


class TestRangeErrors:
    def test_an_objective_range_that_reads_nothing(self, decidb_cli, scope_solver):
        """D84: a reversed range in the objective reads nothing, so its term is dropped."""
        _judged(
            decidb_cli,
            scope_solver,
            _edge("x <= t.v", objective="MAXIMIZE sum(x) + sum(from last to first: x) over (t.period)"),
            table_rows(EDGE, EDGE_ROWS),
            [Decision("x")],
            [CAP, clause(le(X, Col("v")))],
            Objective(ObjSense.MAXIMIZE, reduce("sum", X) + Range("sum", LAST, FIRST, X, Over("period"))),
        )

    def test_a_range_over_a_large_table_needs_no_setting(self, decidb_cli):
        """A rolling total of 50 rows over 1,000,000 rows, 50,000,000 values read: each `x` is the total SQL's window
        computes (D99)."""
        rows, _ = decidb_cli.execute(
            """SELECT count(*), count(*) FILTER (WHERE abs(x - w) > 1e-6) FROM (SELECT x, w FROM (
                SELECT i, (i * 7919) % 100 AS v, sum((i * 7919) % 100) OVER (ORDER BY i ROWS 49 PRECEDING) AS w
                FROM range(1000000) r(i)) t
            DECIDE x(REAL) SUCH THAT x <= sum(from 49 previous to 0 next: t.v) over (t.i) MAXIMIZE sum(x))"""
        )
        assert [tuple(row) for row in rows] == [(1000000, 0)]

    @pytest.mark.timing
    def test_the_memory_limit_bounds_a_range(self, decidb_cli):
        """A range's lists count against `memory_limit` before they are written (D99): 20,000 rows of 5,000 values, 1.3
        GiB, are refused under 200 MB with little work done, and three queries of 160 MB each fit one after another
        under 300 MB, so each query gives its memory back."""

        def query(previous_rows):
            return f"""SELECT count(*) FROM (SELECT x FROM (SELECT i, i % 7 AS v FROM range(20000) r(i)) t
                DECIDE x(REAL) SUCH THAT x <= sum(from {previous_rows} previous to 0 next: t.v) over (t.i)
                MAXIMIZE sum(x))"""

        refused, cpu = decidb_cli.execute_counting_cpu(f"SET memory_limit='200MB'; {query(5000)}")
        assert refused.stdout == "", refused.stdout
        assert "Out of Memory Error: failed to reserve memory data of size 1.3 GiB" in refused.stderr, refused.stderr
        assert_no_internal_leak(refused, "a range the memory limit refuses")
        # Writing the 88,000,000 values, or reading them, takes longer.
        assert cpu < scaled(0.3), cpu
        fits = decidb_cli.execute_raw("SET memory_limit='300MB'; " + "; ".join([query(500)] * 3))
        assert fits.returncode == 0 and fits.stdout.count("20000") == 3, fits.stderr

    @pytest.mark.parametrize(
        "start, end, every",
        [
            pytest.param(1, 9, 6, id="the-stride-returns-before-every-position"),
            pytest.param(4, 5, 1, id="some-positions-once-more"),
            pytest.param(2, 9, 4, id="a-stride-of-the-timeline"),
        ],
    )
    def test_a_cyclic_range_counts_each_visit(self, decidb_cli, scope_solver, start, end, every):
        """A cyclic range over four positions reads each as often as its stride returns to it (D76): the payload is a
        power of ten a position, so the total spells the visits."""
        rows = tuple((i, 10**i) for i in range(4))
        sql = f"""SELECT id, x {table('t', ('id', 'v'), rows)} DECIDE x(REAL)
            SUCH THAT x <= sum(from {start} previous to {end} next every {every}: t.v) over (t.id cyclic)
            MAXIMIZE sum(x) ORDER BY id"""
        frame = Range("sum", previous(start), next_(end), Col("v"), Over("id", cyclic=True), every=every)
        decisions = [Decision("x", var_type=VarType.CONTINUOUS)]
        _judged(
            decidb_cli, scope_solver, sql, table_rows(("id", "v"), rows), decisions, [clause(le(X, frame))], MAXIMIZE_X
        )

    def test_a_cyclic_range_of_billions_of_visits(self, decidb_cli, scope_solver):
        """3,000,000,000 visits over three positions are 1,000,000,000 of each: the average is the timeline's, and
        the work is the timeline's too."""
        rows = ((0,), (1,), (2,))
        sql = f"""SELECT id, x {table('t', ('id',), rows)} DECIDE x(REAL)
            SUCH THAT x <= 9 AND avg(from 1499999999 previous to 1500000000 next: x) over (t.id cyclic) <= 5
            MAXIMIZE sum(x) ORDER BY id"""
        clauses = [CAP, clause(le(Range("avg", FIRST, LAST, X, Over("id")), 5))]
        decisions = [Decision("x", var_type=VarType.CONTINUOUS)]
        _judged(decidb_cli, scope_solver, sql, table_rows(("id",), rows), decisions, clauses, MAXIMIZE_X)

    def test_explain_names_the_helpers(self, decidb_cli):
        explained = _explained(
            decidb_cli,
            _edge(
                "max(from previous to next: x) over (t.period within t.product) <= 7 "
                "AND x <= max(from first to last: x) over (t.period) - 1"
            ),
        )
        assert _bare("a helper decision per position") in explained, explained
        assert _bare("a helper decision per timeline") in explained, explained

    def test_diagnose_names_no_internal(self, decidb_cli):
        """An infeasible range clause: DIAGNOSE reports it with no internal name."""
        sql = _edge("x >= 5 AND sum(from previous to next: x) over (t.period within t.product) <= 7")
        result = run_diagnose(decidb_cli, sql)
        assert result.returncode == 0, result.stderr
        assert diagnose_rows(result), result.stdout
        assert_no_internal_leak(result, "DIAGNOSE of a range clause")

    @pytest.mark.parametrize("mode_cli", ["decidb_cli_gurobi", "decidb_cli_highs"], indirect=["mode_cli"])
    def test_an_infeasible_model_is_infeasible_on_both_backends(self, mode_cli):
        """Found by the range fuzzer: a range of one position counts 1, less one 0, fixing every
        x at 0, which leaves `3 * y = 1` over a whole y. HiGHS's MIP presolve called a point
        violating a bound optimal and reported a solve error; it is solved once more without
        presolve, and says infeasible as Gurobi does. (The fuzzer counted a reversed range,
        then 0 and now no value, deck p. 50, inside a reducer of the bound, which is not
        supported yet; and it wrote the first clause under `per ()`, whose one class spans
        both timelines, D75.)"""
        cli = mode_cli
        rows = (
            (1, "b", 4, -1),
            (2, "a", 3, 0),
            (3, "b", 1, -1),
            (4, "a", 4, 1),
            (5, "b", 6, 3),
            (6, "b", 7, -3),
            (7, "a", 2, 0),
        )
        sql = f"""SELECT t.id, x, y {table('t', ('id', 'g', 'period', 'w'), rows)}
            DECIDE x(INT), per t.g: y(INT)
            SUCH THAT y <= 4 AND x <= count(from first to first: t.w) over (t.period within t.g) - 1
              AND t.w * at(3 next: x - y) over (t.period desc within t.g) + x
                  = count(from previous to last every 2: t.w) over (t.period within t.g)
            MINIMIZE sum(abs(x - at(next: x - y) over (t.period desc cyclic within t.g))) ORDER BY t.id"""
        cli.assert_error(sql, verdict=INFEASIBLE)


class TestRangeReview:
    """Found by the architecture review of the range selectors."""

    @pytest.mark.parametrize(
        "clause_sql, body, objective",
        [
            pytest.param(
                "x + sum(from previous to previous else 0.5: x) over (t.period within t.product) <= 9",
                le(X + _range("sum", previous(), previous(), 1, {"fallback": Const(0.5)}, X), 9),
                MAXIMIZE_X,
                id="fractional-else",
            ),
            pytest.param(
                "max(from previous to next else 0.5: x) over (t.period within t.product) >= 0.5",
                ge(_range("max", previous(), next_(), 1, {"fallback": Const(0.5)}, X), 0.5),
                Objective(ObjSense.MINIMIZE, reduce("sum", X)),
                id="fractional-else-bound",
            ),
            pytest.param(
                "sum(from previous to next: x + 0.5) over (t.period within t.product) <= 4",
                le(_range("sum", previous(), next_(), 1, {}, X + 0.5), 4),
                MAXIMIZE_X,
                id="fractional-addend",
            ),
            pytest.param(
                "x + sum(from previous to previous else t.f: x) over (t.period within t.product) <= 9",
                le(X + _range("sum", previous(), previous(), 1, {"fallback": Col("f")}, X), 9),
                MAXIMIZE_X,
                id="fractional-data-else",
            ),
        ],
    )
    def test_a_fractional_range_is_no_whole_helper(self, decidb_cli, scope_solver, clause_sql, body, objective):
        """A range's helper is whole-numbered only when the type its payload and `else` share
        is: an INTEGER helper for `else 0.5` called a feasible query infeasible and stepped
        `>= 0.5` to `>= 1`."""
        rows = tuple(row + (0.5,) for row in EDGE_ROWS)
        verb = "MINIMIZE" if objective.sense == ObjSense.MINIMIZE else "MAXIMIZE"
        sql = f"""SELECT id, x {table('t', EDGE + ('f',), rows)} DECIDE x(INT)
            SUCH THAT x <= 9 AND {clause_sql} {verb} sum(x) ORDER BY id"""
        _judged(
            decidb_cli,
            scope_solver,
            sql,
            table_rows(EDGE + ("f",), rows),
            [Decision("x")],
            [CAP, clause(body)],
            objective,
        )

    @pytest.mark.parametrize("sense", ["<", ">", "<>"])
    @pytest.mark.parametrize(
        "frame",
        [
            "sum(from previous to next: x + 0.5) over (t.period)",
            "sum(from previous to next else 0.5: x) over (t.period)",
        ],
    )
    def test_a_strict_bound_on_a_fractional_range_is_refused(self, decidb_cli, sense, frame):
        """The binder reads a range's whole-numberedness the same way, so `<`, `>` and `<>`
        over a fractional range get its fractional message, not an internal error."""
        decidb_cli.assert_error_at(
            _edge(f"{frame} {sense} 3"),
            kind="Not implemented Error",
            at=f"{frame} {sense} 3",
            word="'sum(from previous to next",
        )

    def test_an_else_of_another_type(self, decidb_cli, scope_solver):
        """The `else` takes the type the bound reducer reads, which its overload may widen
        the payload to: a FLOAT `else` beside an INTEGER payload sums as a DOUBLE."""
        sql = _edge("x <= sum(from previous to next else CAST(0.5 AS FLOAT): t.v) over (t.period within t.product)")
        body = le(X, _range("sum", previous(), next_(), 1, {"fallback": Const(0.5)}, Col("v")))
        _judged(
            decidb_cli, scope_solver, sql, table_rows(EDGE, EDGE_ROWS), [Decision("x")], [CAP, clause(body)], MAXIMIZE_X
        )

    def test_count_all_that_cannot_miss_inside_a_reducer_over_decisions(self, decidb_cli, scope_solver):
        """`from first to previous` never requests a position off its timeline, so `count ...
        all` reads 0 at worst and is no absent member: accepted beside a decision."""
        sql = _edge("sum(x + count(from first to previous all: t.v) over (t.period within t.product)) <= 20")
        frame = _range("count", FIRST, previous(), 1, {"all": True}, Col("v"))
        _judged(
            decidb_cli,
            scope_solver,
            sql,
            table_rows(EDGE, EDGE_ROWS),
            [Decision("x")],
            [CAP, clause(le(reduce("sum", X + frame), 20))],
            MAXIMIZE_X,
        )

    def test_a_window_all_makes_absent_reads_nothing(self, decidb_cli, scope_solver):
        """Under `all` a window with a missing position reads no row: the payload is never
        evaluated there, so a cast that fails on a row only such windows select raises
        nothing."""
        sql = """SELECT t.id, x FROM (VALUES (1, 1, '4'), (2, 2, 'none'), (3, 3, '1')) t(id, period, s)
            DECIDE x(INT) SUCH THAT x <= 9 AND
                x <= sum(from previous to next every 2 all: CAST(t.s AS INTEGER)) over (t.period)
            MAXIMIZE sum(x) ORDER BY t.id"""
        # The cast raises where the oracle evaluates the payload on the row of 'none'.
        payload = Col(lambda row: int(row["s"]))
        body = le(X, Range("sum", previous(), next_(), payload, Over("period"), every=2, all=True))
        rows = table_rows(("id", "period", "s"), ((1, 1, "4"), (2, 2, "none"), (3, 3, "1")))
        _judged(decidb_cli, scope_solver, sql, rows, [Decision("x")], [CAP, clause(body)], MAXIMIZE_X)

    def test_count_skips_a_null_else(self, decidb_cli, scope_solver):
        """`count` counts the values that are not NULL, its `else` among them, as SQL's
        `count(e)` does."""
        sql = """SELECT t.id, x FROM (VALUES (1, 1, 4, NULL), (2, 2, 6, 2), (3, 3, 1, 3)) t(id, period, v, n)
            DECIDE x(INT) SUCH THAT x <= 9 AND x <= count(from previous to next else t.n: t.v) over (t.period)
            MAXIMIZE sum(x) ORDER BY t.id"""
        body = le(X, Range("count", previous(), next_(), Col("v"), Over("period"), fallback=Col("n")))
        rows = table_rows(("id", "period", "v", "n"), ((1, 1, 4, None), (2, 2, 6, 2), (3, 3, 1, 3)))
        _judged(decidb_cli, scope_solver, sql, rows, [Decision("x")], [CAP, clause(body)], MAXIMIZE_X)

    def test_an_else_per_anchor_parts_one_position(self, decidb_cli, duckdb_conn, scope_solver):
        """An `else` that reads the anchor's row parts a position's window per anchor: five anchors on one position,
        each reading the position's value once and its own `else` twice."""
        sql = (
            "SELECT id, x FROM (SELECT i AS id, 1 AS p, i AS w FROM range(5) r(i)) t "
            "DECIDE per t.p: x(INT) SUCH THAT x <= 9 AND sum(from previous to next else t.w: x) over (t.p) <= 50 "
            "MAXIMIZE sum(per t.p: x)"
        )
        source = "SELECT i AS id, 1 AS p, i AS w FROM range(5) r(i) ORDER BY id"
        model = AnrModel(table_rows(("id", "p", "w"), duckdb_conn.execute(source).fetchall()), [Decision("x", ("p",))])
        frame = Range("sum", previous(), next_(), X, Over("p"), fallback=Col("w"))
        clauses = [CAP, clause(le(frame, 50))]
        objective = Objective(ObjSense.MAXIMIZE, reduce("sum", X, per=("p",)))
        expected = model.solve(scope_solver, clauses, objective)
        assert expected.status == SolverStatus.OPTIMAL, expected.status
        # The query has no ORDER BY: its rows are put in the oracle's id order.
        rows = sorted(answer(decidb_cli, sql), key=lambda row: row["id"])
        assert judge_language(model, rows, clauses, objective) == pytest.approx(expected.objective, abs=SOLVER)

    @pytest.mark.parametrize("bound, feasible", [(4, False), (8, True)])
    def test_a_reducer_beside_a_range_under_abs_keeps_its_own_helper(self, decidb_cli, scope_solver, bound, feasible):
        """The value rewrite matched a reducer's second occurrence -- the copy an ABS envelope
        holds -- to the link at its own index, which the range rewrite, running first, had
        taken: the copy read the range's helper, and with the bound 4 an infeasible query
        answered, breaking a generated row."""
        sql = _edge(
            f"x <= t.v AND abs(x - 0.5 * sum(x) + sum(from first to last: x) over (t.period within t.product) "
            f"- 10) <= {bound}"
        )
        body = le(Abs(X - 0.5 * reduce("sum", X) + _range("sum", FIRST, LAST, 1, {}, X) - 10), bound)
        clauses = [CAP, clause(le(X, Col("v"))), clause(body)]
        if not feasible:
            model = AnrModel(table_rows(EDGE, EDGE_ROWS), [Decision("x")])
            assert model.solve(scope_solver, clauses, MAXIMIZE_X).status == SolverStatus.INFEASIBLE
            assert re.search(INFEASIBLE, decidb_cli.execute_raw(sql).stderr)
            return
        _judged(decidb_cli, scope_solver, sql, table_rows(EDGE, EDGE_ROWS), [Decision("x")], clauses, MAXIMIZE_X)


class TestAbsenceAndTies:
    """Found by the review of the port: an anchor in no timeline, a tied position a range
    reads, a missing position under `coalesce`, and a square over a frame on HiGHS. Each
    answer is judged by the oracle."""

    COLUMNS = ("id", "g", "p", "d")

    def _sql(self, rows, clause_sql, decide="x(REAL)", objective="MAXIMIZE sum(x)"):
        return f"""SELECT id, x {table('t', self.COLUMNS, rows)} DECIDE {decide}
            SUCH THAT x <= 9 AND {clause_sql} {objective} ORDER BY id"""

    @pytest.mark.parametrize(
        "rows, clause_sql, bodies",
        [
            pytest.param(
                ((1, "A", 1, 5), (2, None, 1, 7)),
                "x <= t.d AND sum(sum(from first to last: x) over (t.p within t.g)) <= 2",
                [le(X, Col("d")), le(reduce("sum", Range("sum", FIRST, LAST, X, Over("p", within=("g",)))), 2)],
                id="range-member",
            ),
            pytest.param(
                ((1, "A", 1, 5), (2, None, 1, 1)),
                "at(first else 2: x) over (t.p within t.g) <= t.d",
                [le(At(FIRST, X, Over("p", within=("g",)), fallback=Const(2)), Col("d"))],
                id="point-else",
            ),
            pytest.param(
                ((1, "A", 1, 5), (2, None, 1, 1)),
                "x <= sum(from first to last else 100: t.d) over (t.p within t.g)",
                [le(X, Range("sum", FIRST, LAST, Col("d"), Over("p", within=("g",)), fallback=Const(100)))],
                id="data-range-else",
            ),
            pytest.param(
                ((1, "u", 1, 0), (2, "u", 2, 0), (3, None, 3, 0)),
                "sum(sum(from previous to next else 1: x) over (t.p)) by (t.g) <= 4",
                [le(reduce("sum", Range("sum", previous(), next_(), X, Over("p"), fallback=Const(1)), by=("g",)), 4)],
                id="range-else-by-group",
            ),
        ],
    )
    def test_an_anchor_in_no_timeline_has_no_value(self, decidb_cli, scope_solver, rows, clause_sql, bodies):
        """The row whose `within` or `by` key is NULL is in no timeline (D75): its frame has
        no value, whatever its `else` (D84), so its member is dropped and its instance
        skipped. It had been read as present -- the range's whole constraint lost --, read
        its `else`, or raised an internal error."""
        result = decidb_cli.execute_raw(self._sql(rows, clause_sql))
        assert_no_internal_leak(result, "an anchor in no timeline")
        clauses = [CAP] + [clause(body) for body in bodies]
        model_rows = table_rows(self.COLUMNS, rows)
        _judged(
            decidb_cli,
            scope_solver,
            self._sql(rows, clause_sql),
            model_rows,
            [Decision("x", var_type=VarType.CONTINUOUS)],
            clauses,
            MAXIMIZE_X,
        )

    @pytest.mark.parametrize(
        "clause_sql, body",
        [
            pytest.param(
                "x <= sum(from previous to previous else 0: t.d) over (t.p)",
                le(X, Range("sum", previous(), previous(), Col("d"), Over("p"), fallback=Const(0))),
                id="sum",
            ),
            pytest.param(
                "x <= count(from first to last: t.d) over (t.p)",
                le(X, Range("count", FIRST, LAST, Col("d"), Over("p"))),
                id="count",
            ),
        ],
    )
    def test_a_range_reads_a_tied_position_once(self, decidb_cli, scope_solver, clause_sql, body):
        """Rows 1 and 2 share period 1, one position holding one payload (D73), which a range
        reads once, as a point does: the previous period's demand is 5, not 10, and the
        timeline has two positions."""
        rows = ((1, "A", 1, 5), (2, "A", 1, 5), (3, "A", 2, 0))
        model_rows = table_rows(self.COLUMNS, rows)
        _judged(
            decidb_cli,
            scope_solver,
            self._sql(rows, clause_sql),
            model_rows,
            [Decision("x", var_type=VarType.CONTINUOUS)],
            [CAP, clause(body)],
            MAXIMIZE_X,
        )

    def test_a_range_over_a_keyed_decision_reads_its_position_once(self, decidb_cli, scope_solver):
        """A decision keyed by the period reads one instance per position, so the window of
        both positions is x1 + x2 <= 10 whichever rows hold them: x1 + x2 is 10, where reading
        period 1's two rows had made it 2 * x1 + x2."""
        rows = ((1, "A", 1, 0), (2, "A", 1, 0), (3, "A", 2, 0))
        sql = self._sql(
            rows, "sum(from first to last: x) over (t.p) <= 10", "per t.p: x(REAL)", "MAXIMIZE sum(per t.p: x)"
        )
        decisions = [Decision("x", ("p",), VarType.CONTINUOUS)]
        clauses = [CAP, clause(le(Range("sum", FIRST, LAST, X, Over("p")), 10))]
        objective = Objective(ObjSense.MAXIMIZE, reduce("sum", X, per=("p",)))
        _judged(decidb_cli, scope_solver, sql, table_rows(self.COLUMNS, rows), decisions, clauses, objective)

    @pytest.mark.parametrize(
        "payload, clause_sql",
        [
            pytest.param("data", "x <= sum(from previous to previous else 0: t.d) over (t.p)", id="data"),
            pytest.param("decisions", "x <= sum(from previous to previous else 0: x) over (t.p) + 1", id="decisions"),
        ],
    )
    def test_a_tied_position_a_range_reads_holds_one_payload(self, decidb_cli, payload, clause_sql):
        """Two rows of period 1 reading different payloads -- demands 5 and 7, or two per-row
        decisions -- leave the range no value to read there: the error names the position, as
        a point's does (D73)."""
        rows = ((1, "A", 1, 5), (2, "A", 1, 7), (3, "A", 2, 0))
        sql = self._sql(rows, clause_sql)
        decidb_cli.assert_error_at(
            sql,
            kind="Invalid Input Error",
            at="sum(from previous to previous else 0:",
            word="the frame finds 2 rows at t.p = 1",
        )
        assert_no_internal_leak(decidb_cli.execute_raw(sql), "a tied position")

    @pytest.mark.parametrize(
        "bound, oracle_bound",
        [
            # A `coalesce` gives a missing position and a NULL payload alike the value an `else` would.
            pytest.param(
                "coalesce(at(previous: t.d) over (t.p), 1)",
                At(previous(), Col(lambda row: 1 if row["d"] is None else row["d"]), Over("p"), fallback=Const(1)),
                id="coalesce",
            ),
            pytest.param(
                "ifnull(at(previous: t.d) over (t.p), 1)",
                At(previous(), Col(lambda row: 1 if row["d"] is None else row["d"]), Over("p"), fallback=Const(1)),
                id="ifnull",
            ),
            pytest.param("at(previous: t.d) over (t.p) + 1", At(previous(), Col("d"), Over("p")) + 1, id="unreduced"),
        ],
    )
    def test_a_missing_position_is_null_where_sql_reads_it(self, decidb_cli, scope_solver, bound, oracle_bound):
        """Period 1 has no previous position and period 2 reads a NULL demand: both are NULL,
        the deck's `else NULL` (pp. 43, 50). A `coalesce` gives each a value; a NULL that
        reaches the comparison skips the instance (D84). The missing position had skipped the
        instance through the `coalesce`."""
        rows = ((1, "A", 1, None), (2, "A", 2, 5), (3, "A", 3, 6))
        sql, model_rows = self._sql(rows, f"x <= {bound}"), table_rows(self.COLUMNS, rows)
        _judged(
            decidb_cli,
            scope_solver,
            sql,
            model_rows,
            [Decision("x", var_type=VarType.CONTINUOUS)],
            [CAP, clause(le(X, oracle_bound))],
            MAXIMIZE_X,
        )

    def test_a_square_over_a_frame_reads_two_columns(self, decidb_cli_gurobi, decidb_cli_highs, oracle_solver):
        """`x - at(previous: x)` reads `x` at two rows, two columns: squared, it couples them,
        which only Gurobi takes. HiGHS is refused by name, where the gate had counted one
        decision and built a model HiGHS could not load. Gurobi's answer is judged against the
        squared L2 norm the guide gives `norm(e, 2)`, over rows 2 and 3, which have a previous period."""
        rows = ((1, "A", 1, 5), (2, "A", 2, 6), (3, "A", 3, 4))
        sql = self._sql(rows, "x <= t.d", objective="MINIMIZE norm(x - at(previous: x) over (t.p), 2) - sum(x)")
        answer_rows, cols = decidb_cli_gurobi.execute(sql)
        oracle_solver.create_model("square_over_a_frame")
        for row in rows:
            oracle_solver.add_variable(f"x_{row[0]}", VarType.CONTINUOUS, lb=0.0, ub=float(row[3]))
        quadratic: dict[tuple[str, str], float] = {}
        for i in (2, 3):
            # (x_i - x_{i-1})^2
            x, prev = f"x_{i}", f"x_{i - 1}"
            quadratic[(x, x)] = quadratic.get((x, x), 0.0) + 1.0
            quadratic[(prev, prev)] = quadratic.get((prev, prev), 0.0) + 1.0
            quadratic[(x, prev)] = -2.0
        linear = {f"x_{row[0]}": -1.0 for row in rows}
        oracle_solver.set_quadratic_objective(linear, quadratic, ObjSense.MINIMIZE)
        result = oracle_solver.solve()
        assert result.status == SolverStatus.OPTIMAL
        judge_against_oracle(answer_rows, cols, result, by_template({"x": "x_{id}"}), tolerance=QUADRATIC)
        decidb_cli_highs.assert_error_at(
            sql,
            kind="Not implemented Error",
            at="norm(x - at(previous: x) over (t.p), 2) - sum(x)",
            word="squaring an expression of more than one decision is not supported on this installation",
        )
        assert_no_internal_leak(decidb_cli_highs.execute_raw(sql), "a square over a frame on HiGHS")


#: EDGE_ROWS' previous period: rows 2, 3 and 5 read rows 1, 2 and 4; rows 1 and 4 read none.
_PREVIOUS = {2: 1, 3: 2, 5: 4}


def _frame_box(oracle_solver, name):
    """`x <= t.v` over EDGE_ROWS, REAL `x_<id>` from 0."""
    oracle_solver.create_model(name)
    for row in EDGE_ROWS:
        oracle_solver.add_variable(f"x_{row[0]}", VarType.CONTINUOUS, lb=0.0, ub=float(row[3]))


def _decision_times_a_frame(oracle_solver):
    """`y <= 2 AND y * at(previous: x) <= 4` with `y` per product, the instance skipped where nothing is
    previous; MAXIMIZE sum(x) + sum(per product: y)."""
    _frame_box(oracle_solver, "decision_times_a_frame")
    for product in ("A", "B"):
        oracle_solver.add_variable(f"y_{product}", VarType.CONTINUOUS, lb=0.0, ub=2.0)
    for anchor, read in _PREVIOUS.items():
        y = f"y_{EDGE_ROWS[anchor - 1][1]}"
        oracle_solver.add_quadratic_constraint({}, {(y, f"x_{read}"): 1.0}, "<=", 4.0, name=f"product_{anchor}")
    objective = {f"x_{row[0]}": 1.0 for row in EDGE_ROWS} | {"y_A": 1.0, "y_B": 1.0}
    oracle_solver.set_objective(objective, ObjSense.MAXIMIZE)


def _square_of_a_frame(oracle_solver):
    """`power(at(previous: x), 2) <= 9`, skipped where nothing is previous; MAXIMIZE sum(x)."""
    _frame_box(oracle_solver, "square_of_a_frame")
    for anchor, read in _PREVIOUS.items():
        oracle_solver.add_quadratic_constraint({}, {(f"x_{read}", f"x_{read}"): 1.0}, "<=", 9.0, name=f"sq_{anchor}")
    oracle_solver.set_objective({f"x_{row[0]}": 1.0 for row in EDGE_ROWS}, ObjSense.MAXIMIZE)


def _square_in_the_objective(oracle_solver):
    """MINIMIZE sum((x - at(previous else 0: x))^2) - sum(x): rows 1 and 4 read the `else` 0."""
    _frame_box(oracle_solver, "square_in_the_objective")
    quadratic: dict[tuple[str, str], float] = {}
    for row in EDGE_ROWS:
        x, read = f"x_{row[0]}", _PREVIOUS.get(row[0])
        quadratic[(x, x)] = quadratic.get((x, x), 0.0) + 1.0
        if read is not None:
            r = f"x_{read}"
            quadratic[(r, r)] = quadratic.get((r, r), 0.0) + 1.0
            quadratic[(x, r)] = -2.0
    linear = {f"x_{row[0]}": -1.0 for row in EDGE_ROWS}
    oracle_solver.set_quadratic_objective(linear, quadratic, ObjSense.MINIMIZE)


@pytest.mark.parametrize(
    "decide, clause_sql, objective, select, model, align, refused_at",
    [
        pytest.param(
            "x(REAL), per t.product: y(REAL)",
            "x <= t.v AND y <= 2 AND y * at(previous: x) over (t.period within t.product) <= 4",
            "MAXIMIZE sum(x) + sum(per t.product: y)",
            "x, t.product, y",
            _decision_times_a_frame,
            {"x": "x_{id}", "y": "y_{product}"},
            "y * at(previous: x) over (t.period within t.product) <= 4",
            id="decision-times-a-frame",
        ),
        pytest.param(
            "x(REAL)",
            "x <= t.v AND power(at(previous: x) over (t.period within t.product), 2) <= 9",
            "MAXIMIZE sum(x)",
            "x",
            _square_of_a_frame,
            {"x": "x_{id}"},
            "power(at(previous: x) over (t.period within t.product), 2) <= 9",
            id="square-of-a-frame",
        ),
        pytest.param(
            "x(REAL)",
            "x <= t.v",
            "MINIMIZE sum(power(x - at(previous else 0: x) over (t.period within t.product), 2)) - sum(x)",
            "x",
            _square_in_the_objective,
            {"x": "x_{id}"},
            "sum(power(x - at(previous else 0: x)",
            id="square-in-the-objective",
        ),
    ],
)
def test_a_frame_over_decisions_in_a_quadratic_term(
    decidb_cli_gurobi, decidb_cli_highs, oracle_solver, decide, clause_sql, objective, select, model, align, refused_at
):
    """A frame over decisions a product of decisions or a square reads is the range of its one
    position first, a helper per position (deck p. 51), so the term is an ordinary quadratic one:
    Gurobi answers, HiGHS refuses it. Gurobi's answer is judged against the quadratic model the
    oracle builds (the language oracle states no square)."""
    sql = _edge(clause_sql, decide=decide, objective=objective, select=select)
    rows, cols = decidb_cli_gurobi.execute(sql)
    model(oracle_solver)
    result = oracle_solver.solve()
    assert result.status == SolverStatus.OPTIMAL
    judge_against_oracle(rows, cols, result, by_template(align), tolerance=QUADRATIC)
    decidb_cli_highs.assert_error_at(
        sql, kind="Not implemented Error", at=refused_at, word="is not supported on this installation"
    )
    assert_no_internal_leak(decidb_cli_highs.execute_raw(sql), clause_sql)


def test_a_range_under_a_max_takes_its_push(scope_solver, decidb_cli):
    """D79: a MAX passes its push on to a range over decisions it reads, as a SUM does.
    Minimizing the largest three-period maximum pushes each window's MAX down, which its
    envelope alone holds, so no bound above x is needed."""
    rows = ((1, "A", 1, 3, 0), (2, "A", 2, 1, 0), (3, "A", 3, 4, 0), (4, "B", 1, 2, 0), (5, "B", 2, 6, 0))
    sql = f"""SELECT id, x {table('t', EDGE, rows)} DECIDE x(REAL) SUCH THAT x >= t.v
        MINIMIZE max(max(from previous to next: x) over (t.period within t.product)) ORDER BY id"""
    clauses = [clause(ge(X, Col("v")))]
    objective = Objective(ObjSense.MINIMIZE, reduce("max", Range("max", previous(), next_(), X, TIMELINE)))
    model = AnrModel(table_rows(EDGE, rows), [Decision("x", var_type=VarType.CONTINUOUS)])
    expected = model.solve(scope_solver, clauses, objective)
    assert expected.status == SolverStatus.OPTIMAL, expected.status
    result = decidb_cli.execute_raw(sql)
    assert result.returncode == 0 and not result.stderr.strip(), result.stderr
    reached = judge_language(model, answer(decidb_cli, sql), clauses, objective)
    assert reached == pytest.approx(expected.objective, abs=SOLVER)


class TestFieldsByKeys:
    """A frame is a signature field by its keys, as the deck's annotated tree holds it (D82,
    deck p. 99): its timeline and the anchor's position there, not the value it reads."""

    def test_two_anchors_reading_one_instance_are_two_members(self, decidb_cli, scope_solver):
        """Product A's periods 2 and 3 both read its one `y` through `previous`, from two
        positions: two members, so the sum is 2 * y_A + y_B <= 10 and the optimum 9. Compared
        by the value they read they would be one, y_A + y_B <= 10, and the optimum 10."""
        sql = f"""SELECT tid, y {table('t', ('tid', 'product', 'period'),
                                       ((1, 'A', 1), (2, 'A', 2), (3, 'A', 3), (4, 'B', 1), (5, 'B', 2)))}
            DECIDE per t.product: y(INT)
            SUCH THAT y <= 9 AND sum(per t.product: at(previous: y) over (t.period within t.product)) <= 10
            MAXIMIZE sum(per t.product: y) ORDER BY tid"""
        rows = table_rows(
            ("tid", "product", "period"), ((1, "A", 1), (2, "A", 2), (3, "A", 3), (4, "B", 1), (5, "B", 2))
        )
        frame = At(previous(), Y, Over("period", within=("product",)))
        clauses = [clause(le(Y, 9)), clause(le(reduce("sum", frame, per=("product",)), 10))]
        objective = Objective(ObjSense.MAXIMIZE, reduce("sum", Y, per=("product",)))
        _judged(decidb_cli, scope_solver, sql, rows, [Decision("y", ("product",))], clauses, objective)


FOLD = ("id", "g", "h", "b", "f", "n")
FOLD_ROWS = ((1, "a", "u", 9007199254740993, 1.0, "12"), (2, "b", None, 1, 4.0, "9"))
ONE_TIMELINE_EACH = "over (t.id within t.id)"


def _folded_sql(bound, rows=FOLD_ROWS):
    sql = f"SELECT id, x {table('t', FOLD, rows)} DECIDE x(REAL) SUCH THAT x <= 7 AND x <= {bound} MAXIMIZE sum(x)"
    return f"{sql} ORDER BY id"


def _judged_folded(cli, solver, bound, oracle_bound, rows=FOLD_ROWS):
    """`_folded_sql`'s query judged by the oracle, which reads `bound` as `oracle_bound`."""
    clauses = [clause(le(X, 7)), clause(le(X, oracle_bound))]
    decisions = [Decision("x", var_type=VarType.CONTINUOUS)]
    _judged(cli, solver, _folded_sql(bound, rows), table_rows(FOLD, rows), decisions, clauses, MAXIMIZE_X)


# `at(first: e) over (t.id within t.id)`: each row is its own timeline, so the frame reads the row's own `e`.
OWN_ROW = Over("id", within=("id",))


def _judged_by_duckdb(cli, duckdb_conn, oracle_solver, sql, relation, bound_sql, cap):
    """`sql`'s answer -- one REAL `x` per row, `x <= cap AND x <= <bound>`, MAXIMIZE sum(x) -- against the model whose
    bound DuckDB evaluates row by row as `bound_sql` over `relation`, named `t`: a reducer the language oracle reads
    in floats is SQL's own aggregate here, in its own type. A NULL bound holds no instance."""
    rows, cols = cli.execute(sql)
    bounds = duckdb_conn.execute(f"WITH t AS (SELECT * FROM {relation}) SELECT id, {bound_sql} FROM t ORDER BY id")
    bounds = bounds.fetchall()
    oracle_solver.create_model("bound_read_by_duckdb")
    for row_id, bound in bounds:
        oracle_solver.add_variable(f"x_{row_id}", VarType.CONTINUOUS, lb=0.0, ub=float(cap))
        if bound is not None:
            oracle_solver.add_constraint({f"x_{row_id}": 1.0}, "<=", float(bound), name=f"bound_{row_id}")
    oracle_solver.set_objective({f"x_{row_id}": 1.0 for row_id, _ in bounds}, ObjSense.MAXIMIZE)
    result = oracle_solver.solve()
    assert result.status == SolverStatus.OPTIMAL
    judge_against_oracle(rows, cols, result, by_template({"x": "x_{id}"}), tolerance=SOLVER)


NAN_READERS = (
    (
        "min-bound",
        f"x <= min(at(first: t.f) {ONE_TIMELINE_EACH})",
        "DOUBLE",
        "bound",
        f"min(at(first: t.f) {ONE_TIMELINE_EACH})",
    ),
    (
        "min-float",
        f"x <= min(at(first: t.f) {ONE_TIMELINE_EACH})",
        "FLOAT",
        "bound",
        f"min(at(first: t.f) {ONE_TIMELINE_EACH})",
    ),
    (
        "min-factor",
        f"sum(x * min(at(first: t.f) {ONE_TIMELINE_EACH})) <= 50",
        "DOUBLE",
        "coefficient",
        f"min(at(first: t.f) {ONE_TIMELINE_EACH})",
    ),
    (
        "max-middle",
        f"x <= max(at(first: t.f) {ONE_TIMELINE_EACH})",
        "DOUBLE",
        "bound",
        f"max(at(first: t.f) {ONE_TIMELINE_EACH})",
    ),
    (
        "range",
        "x <= min(from first to last: t.f) over (t.id)",
        "DOUBLE",
        "bound",
        "min(from first to last: t.f) over (t.id)",
    ),
    # SIGN reads a NaN as 0, so the norm's definition hides what its body reads: the body is checked.
    (
        "l0-norm",
        f"x <= norm(at(first: t.f) {ONE_TIMELINE_EACH}, 0)",
        "DOUBLE",
        "bound",
        f"at(first: t.f) {ONE_TIMELINE_EACH}",
    ),
)


class TestFrameReducerFold:
    """A reducer over data that reads a frame is SQL's aggregate over the rows it reads, in the type it binds to
    (ReduceDecideGroups), as a side table's is."""

    def test_a_sum_keeps_a_whole_number_a_double_cannot_hold(self, decidb_cli, duckdb_conn, oracle_solver):
        """9007199254740993 + 1 - 9007199254740992 is 2; a DOUBLE rounds the sum to 0. Each row's frame reads its own
        `b`, so DuckDB's `sum(b)` over the rows is the reducer."""
        bound = f"sum(at(first: t.b) {ONE_TIMELINE_EACH}) - 9007199254740992"
        sql, relation = _folded_sql(bound), values(FOLD_ROWS, "t", FOLD)
        oracle_bound = "(SELECT sum(b) FROM t) - 9007199254740992"
        _judged_by_duckdb(decidb_cli, duckdb_conn, oracle_solver, sql, relation, oracle_bound, 7)

    @pytest.mark.parametrize("reducer", ["max", "min"])
    def test_a_text_payload_reduces_as_text(self, decidb_cli, duckdb_conn, oracle_solver, reducer):
        """'12' < '9' as text: the greatest is '9', of length 1, and the least '12', of length 2."""
        sql = _folded_sql(f"length({reducer}(at(first: t.n) {ONE_TIMELINE_EACH}))")
        oracle_bound = f"(SELECT length({reducer}(n)) FROM t)"
        _judged_by_duckdb(decidb_cli, duckdb_conn, oracle_solver, sql, values(FOLD_ROWS, "t", FOLD), oracle_bound, 7)

    @pytest.mark.parametrize("clause", NAN_READERS, ids=[c[0] for c in NAN_READERS])
    def test_a_nan_it_reads_is_an_error(self, decidb_cli, clause):
        """What the reducer reads makes its value NaN, which SQL's MIN would pass over: its reader refuses the NaN and
        names the reducer, and a norm's body, which its definition can hide (SIGN reads a NaN as 0)."""
        rows = values(((1, "1"), (2, "NaN"), (3, "4")), "v", ("id", "f"))
        sql = f"""SELECT id, x FROM (SELECT id, CAST(f AS {clause[2]}) AS f FROM {rows}) t
            DECIDE x(REAL) SUCH THAT x <= 100 AND {clause[1]} MAXIMIZE sum(x)"""
        result = decidb_cli.execute_raw(sql)
        decidb_cli.assert_error_at(sql, kind="Invalid Input Error", at=clause[4])
        assert_no_internal_leak(result, "a NaN a frame reducer reads")

    def test_a_norm_reads_only_the_rows_its_when_keeps(self, decidb_cli, scope_solver):
        """Row 2's NaN is out of the clause, and rows 1 and 3 count 2 nonzero values."""
        rows = values(((1, "1"), (2, "NaN"), (3, "4")), "v", ("id", "f"))
        sql = f"""SELECT id, x FROM (SELECT id, CAST(f AS DOUBLE) AS f FROM {rows}) t
            DECIDE x(REAL) SUCH THAT x <= 100 AND when NOT isnan(t.f): x <= norm(at(first: t.f) {ONE_TIMELINE_EACH}, 0)
            MAXIMIZE sum(x) ORDER BY id"""
        # `norm(e, 0)` over data counts the rows whose `e` is not 0.
        nonzero = At(FIRST, Col(lambda row: float(row["f"] != 0)), OWN_ROW)
        clauses = [clause(le(X, 100)), clause(le(X, reduce("sum", nonzero)), when=lambda row: not math.isnan(row["f"]))]
        rows = table_rows(("id", "f"), ((1, 1.0), (2, math.nan), (3, 4.0)))
        _judged(decidb_cli, scope_solver, sql, rows, [Decision("x", var_type=VarType.CONTINUOUS)], clauses, MAXIMIZE_X)

    def test_a_nan_no_row_reads_is_no_error(self, decidb_cli, scope_solver):
        """Row 1 comes first, so no `next` reads its NaN: the frame reads 2, 3 and, at the last row, nothing."""
        rows = values(((1, "NaN"), (2, "2"), (3, "3")), "v", ("id", "f"))
        sql = f"""SELECT id, x FROM (SELECT id, CAST(f AS DOUBLE) AS f FROM {rows}) t
            DECIDE x(REAL) SUCH THAT x <= 100 AND x <= min(at(next: t.f) over (t.id)) MAXIMIZE sum(x) ORDER BY id"""
        clauses = [clause(le(X, 100)), clause(le(X, reduce("min", At(next_(), Col("f"), Over("id")))))]
        rows = table_rows(("id", "f"), ((1, math.nan), (2, 2.0), (3, 3.0)))
        _judged(decidb_cli, scope_solver, sql, rows, [Decision("x", var_type=VarType.CONTINUOUS)], clauses, MAXIMIZE_X)

    def test_a_count_counts_a_nan(self, decidb_cli, scope_solver):
        """COUNT reads no number, so all three rows count (guide §3)."""
        rows = values(((1, "1"), (2, "NaN"), (3, "4")), "v", ("id", "f"))
        sql = f"""SELECT id, x FROM (SELECT id, CAST(f AS DOUBLE) AS f FROM {rows}) t
            DECIDE x(REAL) SUCH THAT x <= count(at(first: t.f) {ONE_TIMELINE_EACH}) MAXIMIZE sum(x) ORDER BY id"""
        clauses = [clause(le(X, reduce("count", At(FIRST, Col("f"), OWN_ROW))))]
        rows = table_rows(("id", "f"), ((1, 1.0), (2, math.nan), (3, 4.0)))
        _judged(decidb_cli, scope_solver, sql, rows, [Decision("x", var_type=VarType.CONTINUOUS)], clauses, MAXIMIZE_X)

    def test_a_row_in_no_group_reads_no_value(self, decidb_cli, scope_solver):
        """Row 2's `h` is NULL, so it is in no group of the reducer: its bound has no value, and only `x <= 7` holds."""
        bound = f"sum(at(first: t.f) {ONE_TIMELINE_EACH}) by (t.h)"
        _judged_folded(decidb_cli, scope_solver, bound, reduce("sum", At(FIRST, Col("f"), OWN_ROW), by=("h",)))

    def test_no_row_in_any_group_reads_no_value(self, decidb_cli, scope_solver):
        """Every `h` is NULL: there is no group at all, and every instance is skipped."""
        rows = tuple(row[:2] + (None,) + row[3:] for row in FOLD_ROWS)
        bound = f"sum(at(first: t.f) {ONE_TIMELINE_EACH}) by (t.h)"
        _judged_folded(decidb_cli, scope_solver, bound, reduce("sum", At(FIRST, Col("f"), OWN_ROW), by=("h",)), rows)

    @pytest.mark.parametrize(
        "reducer",
        [f"max(at(first: t.st) {ONE_TIMELINE_EACH}) by (t.g)", "max(from first to last: t.st) over (t.id within t.g)"],
        ids=["no-group", "no-window"],
    )
    def test_a_struct_with_no_row_to_read_is_null_in_every_field(self, decidb_cli, duckdb_conn, oracle_solver, reducer):
        """Every `g` is NULL, so the reducer has no group, or the range no window: its value is a NULL STRUCT, and each
        field of it NULL too. `coalesce` sees that NULL, so the bound is 5; a field left unset reads as a value. The
        oracle's group, or window, is the rows of the row's own `g`, which a NULL matches none of."""
        rows = "(SELECT id, NULL::VARCHAR AS g, {'a': id, 'b': repeat('q', 40)} AS st FROM (VALUES (1), (2)) r(id)) t"
        sql = f"""SELECT id, x FROM {rows} DECIDE x(REAL)
            SUCH THAT x <= 100 AND x <= coalesce(struct_extract({reducer}, 'a'), 5) MAXIMIZE sum(x) ORDER BY id"""
        oracle_bound = "coalesce(struct_extract((SELECT max(u.st) FROM t u WHERE u.g = t.g), 'a'), 5)"
        _judged_by_duckdb(decidb_cli, duckdb_conn, oracle_solver, sql, rows, oracle_bound, 100)

    def test_a_count_of_nothing_is_zero(self, decidb_cli, scope_solver):
        """The payload is NULL on every row: its one group counts 0 (deck p. 50; D68), which bounds every `x`."""
        bound = f"count(at(first: nullif(t.f, t.f)) {ONE_TIMELINE_EACH})"
        _judged_folded(decidb_cli, scope_solver, bound, reduce("count", At(FIRST, Col(lambda row: None), OWN_ROW)))


TIGHT = ("id", "g", "s", "c")
TIGHT_ROWS = ((1, "a", 1, 3.0), (2, "a", 2, 4.0), (3, "a", 3, 9.0), (4, "b", 1, 2.0), (5, "b", 2, 6.0))
OVER_S = "over (t.s within t.g)"

# The oracle's reading of the frame bounds below: `c` at a position of the row's timeline `over (t.s within t.g)`.
C_OVER_S = Over("s", within=("g",))
FRAMES = {
    "frame_previous": At(previous(), Col("c"), C_OVER_S),
    "frame_next": At(next_(), Col("c"), C_OVER_S),
    "first": At(FIRST, Col("c"), C_OVER_S),
    "previous": At(previous(), Col("c"), C_OVER_S),
}
SUM_X, SUM_X_G, MAX_X_G = reduce("sum", X), reduce("sum", X, by=("g",)), reduce("max", X, by=("g",))
# `(SELECT NULL::DOUBLE)`: one NULL, read on every row.
NULL_FACTOR = Col(lambda row: None)


# Each clause template of the tests below, as the oracle states it, given its frames.
TIGHT_BODIES = {
    "sum(x) by (t.g) <= {frame}": lambda f: le(SUM_X_G, f["frame"]),
    "sum(x) by (t.g) = {frame}": lambda f: eq(SUM_X_G, f["frame"]),
    "max(x) by (t.g) >= {frame}": lambda f: ge(MAX_X_G, f["frame"]),
    "max(x) by (t.g) <= {frame}": lambda f: le(MAX_X_G, f["frame"]),
    "sum(x) = {frame}": lambda f: eq(SUM_X, f["frame"]),
    "sum(when t.c > 3: x) by (t.g) <= {frame}": lambda f: le(
        reduce("sum", X, when=lambda r: r["c"] > 3, by=("g",)), f["frame"]
    ),
    "sum(when t.c > 3: x) <= {frame}": lambda f: le(reduce("sum", X, when=lambda r: r["c"] > 3), f["frame"]),
    "max(when t.c > 3: x) by (t.g) <= {frame}": lambda f: le(
        reduce("max", X, when=lambda r: r["c"] > 3, by=("g",)), f["frame"]
    ),
    "sum(when t.c > 100: x) = {frame}": lambda f: eq(reduce("sum", X, when=lambda r: r["c"] > 100), f["frame"]),
    "sum(x) by (t.g) + sum(when t.c > 100: x) by (t.g) = {frame}": lambda f: eq(
        SUM_X_G + reduce("sum", X, when=lambda r: r["c"] > 100, by=("g",)), f["frame"]
    ),
    "sum(x) by (t.g) + sum(when t.g = 'b': x) by (t.g) = {frame}": lambda f: eq(
        SUM_X_G + reduce("sum", X, when=lambda r: r["g"] == "b", by=("g",)), f["frame"]
    ),
    "sum(when t.k > 0: x) by (t.g) <= {frame}": lambda f: le(
        reduce("sum", X, when=lambda r: None if r["k"] is None else r["k"] > 0, by=("g",)), f["frame"]
    ),
    "2 * sum(x) <= {first} + 1": lambda f: le(2 * SUM_X, f["first"] + 1),
    "-sum(x) >= -{first}": lambda f: ge(-SUM_X, -f["first"]),
    "2 * sum(x) + 1 <= {first}": lambda f: le(2 * SUM_X + 1, f["first"]),
    "2 * sum(x) - {first} <= 0": lambda f: le(2 * SUM_X - f["first"], 0),
    "2 * sum(x) by (t.g) <= {previous} + 1": lambda f: le(2 * SUM_X_G, f["previous"] + 1),
    "2 * max(x) by (t.g) >= {previous} + 1": lambda f: ge(2 * MAX_X_G, f["previous"] + 1),
    "(SELECT NULL::DOUBLE) * sum(x) by (t.g) = {frame}": lambda f: eq(NULL_FACTOR * SUM_X_G, f["frame"]),
    "(SELECT NULL::DOUBLE) * sum(x) = {frame}": lambda f: eq(NULL_FACTOR * SUM_X, f["frame"]),
}


def _judged_tight(cli, solver, sql, columns, rows, clauses, sense=ObjSense.MAXIMIZE, lb=0.0):
    """`_judged` over `columns` and `rows` with one REAL decision `x` of floor `lb`, `sense` its sum; the oracle reads
    the rows in `id` order, as the query returns them."""
    decisions = [Decision("x", var_type=VarType.CONTINUOUS, lb=lb)]
    objective = Objective(sense, reduce("sum", X))
    return _judged(cli, solver, sql, table_rows(columns, sorted(rows)), decisions, clauses, objective)


def _tight_clause(template, cap, frame=None, per=PER_ROW, when=None):
    """The clauses of a test below: `x <= cap`, and `template` read with the frame named `frame` (or with both
    `first` and `previous`), under `per` and `when`."""
    frames = {"frame": FRAMES[frame]} if frame else {"first": FRAMES["first"], "previous": FRAMES["previous"]}
    return [clause(le(X, cap)), clause(TIGHT_BODIES[template](frames), when=when, per=per)]


class TestATightestFrameBound:
    """A frame bound that differs within a group takes the group's tightest value (D85). The comparison carries the
    tag (`tightest_frame_bound`), so a cast around the frame reads the same. The oracle judges each answer."""

    @pytest.mark.parametrize("rows", [TIGHT_ROWS, TIGHT_ROWS[::-1]], ids=["rows-in-order", "rows-reversed"])
    def test_a_clause_over_every_row_takes_the_least_first_value(self, decidb_cli, scope_solver, rows):
        """`at(first)` reads 3 in group a and 2 in group b, and the one instance holds the least, in any row order."""
        sql = f"""SELECT id, x {table('t', TIGHT, rows)} DECIDE x(REAL)
            SUCH THAT x <= 10 AND sum(x) <= at(first: t.c) {OVER_S} MAXIMIZE sum(x) ORDER BY id"""
        clauses = [clause(le(X, 10)), clause(le(SUM_X, FRAMES["first"]))]
        _judged_tight(decidb_cli, scope_solver, sql, TIGHT, rows, clauses)

    @pytest.mark.parametrize(
        "clause, objective",
        [
            # `previous` reads NULL, 3, 4 in group a and NULL, 2 in group b.
            pytest.param("sum(x) by (t.g) <= {frame}", "MAXIMIZE", id="by-group-takes-its-least"),
            pytest.param("max(x) by (t.g) >= {frame}", "MINIMIZE", id="hard-max-takes-its-greatest"),
            pytest.param("max(x) by (t.g) <= {frame}", "MAXIMIZE", id="easy-max-takes-its-least"),
        ],
    )
    def test_a_clause_over_groups_takes_each_groups_tightest_value(self, decidb_cli, scope_solver, clause, objective):
        template = clause
        frame = f"at(previous: t.c) {OVER_S}"
        sql = f"""SELECT id, x {table('t', TIGHT, TIGHT_ROWS)} DECIDE x(REAL)
            SUCH THAT x <= 100 AND {template.format(frame=frame)} {objective} sum(x) ORDER BY id"""
        clauses = _tight_clause(template, 100, "frame_previous")
        _judged_tight(
            decidb_cli,
            scope_solver,
            sql,
            TIGHT,
            TIGHT_ROWS,
            clauses,
            {"MAXIMIZE": ObjSense.MAXIMIZE, "MINIMIZE": ObjSense.MINIMIZE}[objective],
        )

    def test_an_equal_bound_with_two_values_raises(self, decidb_cli):
        """Group a's `previous` reads 3 and 4, and `=` holds one value."""
        sql = f"""SELECT id, x {table('t', TIGHT, TIGHT_ROWS)} DECIDE x(REAL)
            SUCH THAT x <= 100 AND sum(x) by (t.g) = at(previous: t.c) {OVER_S} MAXIMIZE sum(x)"""
        decidb_cli.assert_error_at(
            sql, kind="Invalid Input Error", at="at(previous: t.c)", word="(3.0 and 4.0) in the group t.g = 'a'"
        )
        assert_no_internal_leak(decidb_cli.execute_raw(sql), "an = frame bound with two values")

    # `previous` reads NULL, 3, 4 in group a and NULL, 2 in group b; each class of `k` lies in one timeline.
    CLASSED_TIGHT = ("id", "g", "s", "c", "k")
    CLASSED_TIGHT_ROWS = (
        (1, "a", 1, 3.0, "p"),
        (2, "a", 2, 4.0, "p"),
        (3, "a", 3, 9.0, "p"),
        (4, "b", 1, 2.0, "q"),
        (5, "b", 2, 6.0, "q"),
    )

    @pytest.mark.parametrize(
        "clause, values",
        [
            # The class `k = 'p'` holds 3 and 4, and the group of the whole query (no key) takes 2 and 4.
            pytest.param("per t.k: sum(x) = {frame}", "(2.0 and 4.0)", id="per-class-whole-query-group"),
            # The `by` group a takes 3 and 4.
            pytest.param(
                "per t.k: sum(x) by (t.g) = {frame}", "(3.0 and 4.0) in the group t.g = 'a'", id="per-class-by-group"
            ),
            # A class key that is the `by` key: one check, the group named once.
            pytest.param(
                "per t.g: sum(x) by (t.g) = {frame}", "(3.0 and 4.0) in the group t.g = 'a'", id="class-is-by-key"
            ),
        ],
    )
    def test_an_equal_bound_under_per_takes_one_value_in_each_by_group(self, decidb_cli, clause, values):
        """`per K:` is one instance per class, and the groups merge them, so the bound holds one value in each `by`
        group: one check per group raises when it takes two, whatever the classes of K are."""
        frame = f"at(previous: t.c) {OVER_S}"
        sql = f"""SELECT id, x {table('t', self.CLASSED_TIGHT, self.CLASSED_TIGHT_ROWS)} DECIDE x(REAL)
            SUCH THAT x <= 100 AND {clause.format(frame=frame)} MAXIMIZE sum(x)"""
        decidb_cli.assert_error_at(
            sql, kind="Invalid Input Error", at="at(previous: t.c)", word=f"takes two values {values}"
        )

    @pytest.mark.parametrize(
        "clause",
        [
            # `next` reads 4, 9, NULL in group a and 6, NULL in group b; the reducer's `when` drops the rows of c 3 and
            # 2, whose `next` are the least of their groups. Rows it drops are free, at 100 each.
            pytest.param("sum(when t.c > 3: x) by (t.g) <= {frame}", id="by-group"),
            pytest.param("sum(when t.c > 3: x) <= {frame}", id="one-group"),
            pytest.param("max(when t.c > 3: x) by (t.g) <= {frame}", id="easy-max"),
        ],
    )
    def test_a_row_a_reducers_when_drops_still_bounds_its_group(self, decidb_cli, scope_solver, clause):
        """Every kept row of a group bounds it, as a column read by `lead` would."""
        template = clause
        frame = f"at(next: t.c) {OVER_S}"
        sql = f"""SELECT id, x {table('t', TIGHT, TIGHT_ROWS)} DECIDE x(REAL)
            SUCH THAT x <= 100 AND {template.format(frame=frame)} MAXIMIZE sum(x) ORDER BY id"""
        _judged_tight(decidb_cli, scope_solver, sql, TIGHT, TIGHT_ROWS, _tight_clause(template, 100, "frame_next"))

    def test_a_row_the_clauses_when_drops_does_not(self, decidb_cli, scope_solver):
        """`when t.s > 1` keeps 4, 9 in group a, whose `next` reads 9, NULL, and 6 in group b, whose `next` reads NULL:
        a's two rows share 9, b has no instance, and the rows the `when` drops hold 100 each."""
        sql = f"""SELECT id, x {table('t', TIGHT, TIGHT_ROWS)} DECIDE x(REAL) SUCH THAT x <= 100
            AND when t.s > 1: sum(x) by (t.g) <= at(next: t.c) {OVER_S} MAXIMIZE sum(x) ORDER BY id"""
        clauses = _tight_clause("sum(x) by (t.g) <= {frame}", 100, "frame_next", when=lambda r: r["s"] > 1)
        _judged_tight(decidb_cli, scope_solver, sql, TIGHT, TIGHT_ROWS, clauses)

    def test_an_equal_bound_counts_a_row_a_reducers_when_drops(self, decidb_cli):
        """Group a reads `next` 4 and 9 among its kept rows, though the reducer keeps only the rows of 9 and of NULL."""
        sql = f"""SELECT id, x {table('t', TIGHT, TIGHT_ROWS)} DECIDE x(REAL) SUCH THAT x <= 100
            AND sum(when t.c > 3: x) by (t.g) = at(next: t.c) {OVER_S} MAXIMIZE sum(x)"""
        decidb_cli.assert_error_at(
            sql, kind="Invalid Input Error", at="at(next: t.c)", word="(4.0 and 9.0) in the group t.g = 'a'"
        )
        assert_no_internal_leak(decidb_cli.execute_raw(sql), "an = frame bound over a filtered anchor")


CLASSED = ("id", "g", "k", "s", "c")


class TestAFrameBoundReadsOnlyInstances:
    """A frame bound reads the kept rows of the groups its clause holds an instance of (D68), and of those the rows in
    a class of its `per` key (D5), as a column's does. The oracle judges each answer."""

    @pytest.mark.parametrize(
        "clause",
        [
            pytest.param("sum(x) by (t.g) <= {frame}", id="by-under-a-least"),
            pytest.param("sum(x) by (t.g) = {frame}", id="by-under-equal"),
            pytest.param("max(x) by (t.g) <= {frame}", id="easy-max"),
            pytest.param("max(x) by (t.g) >= {frame}", id="hard-max"),
            pytest.param("sum(x) = {frame}", id="no-by-under-equal"),
        ],
    )
    def test_a_clause_with_no_class_holds_no_instance(self, decidb_cli, scope_solver, clause):
        """Every `k` is NULL, so `per t.k` names no class and the clause constrains nothing: `x` is free, at 100 each.
        `previous` reads 3 and 4 in group a, which is no error here."""
        template = clause
        rows = tuple((r[0], r[1], None, r[2], r[3]) for r in TIGHT_ROWS)
        frame = f"at(previous: t.c) {OVER_S}"
        sql = f"""SELECT id, x {table('t', CLASSED, rows)} DECIDE x(REAL)
            SUCH THAT x <= 100 AND per t.k: {template.format(frame=frame)} MAXIMIZE sum(x) ORDER BY id"""
        clauses = _tight_clause(template, 100, "frame_previous", per=("k",))
        _judged_tight(decidb_cli, scope_solver, sql, CLASSED, rows, clauses)

    @pytest.mark.parametrize(
        "clause",
        [
            # `next` reads 4, 9, NULL in group a and 6, NULL in group b.
            pytest.param("sum(when t.c > 100: x) = {frame}", id="its-one-group-is-empty"),
            pytest.param("sum(x) by (t.g) + sum(when t.c > 100: x) by (t.g) = {frame}", id="every-group-is-empty"),
            # Group a's reducer reads no row, so its two values are no error; group b reads 6, twice its `x`s' sum.
            pytest.param("sum(x) by (t.g) + sum(when t.g = 'b': x) by (t.g) = {frame}", id="one-group-is-empty"),
        ],
    )
    def test_a_group_a_reducer_reads_no_row_of_is_no_check(self, decidb_cli, scope_solver, clause):
        template = clause
        frame = f"at(next: t.c) {OVER_S}"
        sql = f"""SELECT id, x {table('t', TIGHT, TIGHT_ROWS)} DECIDE x(REAL)
            SUCH THAT x <= 100 AND {template.format(frame=frame)} MAXIMIZE sum(x) ORDER BY id"""
        _judged_tight(decidb_cli, scope_solver, sql, TIGHT, TIGHT_ROWS, _tight_clause(template, 100, "frame_next"))

    @pytest.mark.parametrize(
        "clause, c",
        [
            # `previous` reads NULL, 2, 5, 7; row 2's `k` is NULL, so the least of the others, 5, holds.
            pytest.param("sum(x) by (t.g) <= {frame}", (2, 5, 7, 8), id="under-a-least"),
            # Row 2 is free of the reducer's `when`, at 100, and the others share 5.
            pytest.param("sum(when t.k > 0: x) by (t.g) <= {frame}", (2, 5, 7, 8), id="under-a-reducers-when"),
            # `previous` reads NULL, 2, 5, 5: one value among the rows in a class.
            pytest.param("sum(x) by (t.g) = {frame}", (2, 5, 5, 5), id="under-equal"),
        ],
    )
    def test_a_row_in_no_class_bounds_nothing(self, decidb_cli, scope_solver, clause, c):
        template = clause
        rows = tuple((i + 1, "a", None if i == 1 else 1, i + 1, value) for i, value in enumerate(c))
        frame = f"at(previous: t.c) {OVER_S}"
        sql = f"""SELECT id, x {table('t', CLASSED, rows)} DECIDE x(REAL)
            SUCH THAT x <= 100 AND per t.k: {template.format(frame=frame)} MAXIMIZE sum(x) ORDER BY id"""
        clauses = _tight_clause(template, 100, "frame_previous", per=("k",))
        _judged_tight(decidb_cli, scope_solver, sql, CLASSED, rows, clauses)

    @pytest.mark.parametrize("rows", [TIGHT_ROWS, TIGHT_ROWS[::-1]], ids=["rows-in-order", "rows-reversed"])
    @pytest.mark.parametrize(
        "clause, objective",
        [
            # `first` reads 3 and 2: each of these rebuilds the comparison, whose bound is then a new node.
            pytest.param("2 * sum(x) <= {first} + 1", "MAXIMIZE", id="factor-and-an-added-term"),
            pytest.param("-sum(x) >= -{first}", "MAXIMIZE", id="negation-on-both-sides"),
            pytest.param("2 * sum(x) + 1 <= {first}", "MAXIMIZE", id="a-constant-moved-over"),
            pytest.param("2 * sum(x) - {first} <= 0", "MAXIMIZE", id="the-frame-moved-over"),
            # `previous` reads NULL, 3, 4 and NULL, 2: +1 gives 4 and 3 as the tightest, so `sum` reads 2 and 1.5.
            pytest.param("2 * sum(x) by (t.g) <= {previous} + 1", "MAXIMIZE", id="a-null-anchor-binds-nothing"),
            # One row of each group reaches 2.5 and 1.5, and the others rest at -50.
            pytest.param("2 * max(x) by (t.g) >= {previous} + 1", "MINIMIZE", id="hard-max"),
        ],
    )
    def test_a_rebuilt_bound_is_still_tightest(self, decidb_cli, scope_solver, clause, objective, rows):
        """A factor, a negation or a term moved across rebuilds the comparison through the canonicalizer, which keeps
        its own tags and makes a new right side: the first row's value bound, and row order changed the answer."""
        template = clause
        first, previous = f"at(first: t.c) {OVER_S}", f"at(previous: t.c) {OVER_S}"
        sql = f"""SELECT id, x {table('t', TIGHT, rows)} DECIDE x(REAL) SUCH THAT x >= -50 AND x <= 100
            AND {template.format(first=first, previous=previous)} {objective} sum(x) ORDER BY id"""
        # `x >= -50` on the bare decision replaces its floor 0 (D41).
        clauses = _tight_clause(template, 100)
        _judged_tight(
            decidb_cli,
            scope_solver,
            sql,
            TIGHT,
            rows,
            clauses,
            {"MAXIMIZE": ObjSense.MAXIMIZE, "MINIMIZE": ObjSense.MINIMIZE}[objective],
            lb=-50.0,
        )

    def test_a_rebuilt_equal_bound_with_two_values_raises(self, decidb_cli):
        """`first` reads 3 and 2, so 3 - 10 and 2 - 10 are two values, and `=` holds one."""
        sql = f"""SELECT id, x {table('t', TIGHT, TIGHT_ROWS)} DECIDE x(REAL) SUCH THAT x >= -50 AND x <= 100
            AND -sum(x) = at(first: t.c) {OVER_S} - 10 MAXIMIZE sum(x)"""
        decidb_cli.assert_error_at(
            sql, kind="Invalid Input Error", at="at(first: t.c) over (t.s within t.g) - 10", word="(-8.0 and -7.0)"
        )
        assert_no_internal_leak(decidb_cli.execute_raw(sql), "a rebuilt = frame bound")

    @pytest.mark.parametrize(
        "clause",
        [
            # The factor is NULL, so every instance's left side is, and each is skipped; `previous` reads 3 and 4 in
            # group a, which is no error then.
            pytest.param("(SELECT NULL::DOUBLE) * sum(x) by (t.g) = {frame}", id="every-group"),
            pytest.param("(SELECT NULL::DOUBLE) * sum(x) = {frame}", id="no-by"),
        ],
    )
    def test_a_group_a_null_left_side_skips_is_no_check(self, decidb_cli, scope_solver, clause):
        template = clause
        frame = f"at(previous: t.c) {OVER_S}"
        sql = f"""SELECT id, x {table('t', TIGHT, TIGHT_ROWS)} DECIDE x(REAL)
            SUCH THAT x <= 100 AND {template.format(frame=frame)} MAXIMIZE sum(x) ORDER BY id"""
        _judged_tight(decidb_cli, scope_solver, sql, TIGHT, TIGHT_ROWS, _tight_clause(template, 100, "frame_previous"))

    def test_a_group_a_null_factor_on_a_square_skips_is_no_check(self, decidb_cli_gurobi, oracle_solver):
        """A square's NULL factor is read after the others, so the check has to wait for it. Only Gurobi takes a square.
        Every instance's left side is NULL, so the oracle holds none (D84): `x <= 100` alone."""
        sql = f"""SELECT id, x {table('t', TIGHT, TIGHT_ROWS)} DECIDE x(REAL) SUCH THAT x <= 100
            AND (SELECT NULL::DOUBLE) * sum(power(x, 2)) by (t.g) = at(previous: t.c) {OVER_S} MAXIMIZE sum(x) ORDER BY id"""
        groups = len({row[TIGHT.index("g")] for row in TIGHT_ROWS})
        rows, cols = decidb_cli_gurobi.execute(sql, expect_warnings=CountedWarnings(1, groups))
        oracle_solver.create_model("null_factor_on_a_square")
        for row in TIGHT_ROWS:
            oracle_solver.add_variable(f"x_{row[0]}", VarType.CONTINUOUS, lb=0.0, ub=100.0)
        oracle_solver.set_objective({f"x_{row[0]}": 1.0 for row in TIGHT_ROWS}, ObjSense.MAXIMIZE)
        result = oracle_solver.solve()
        assert result.status == SolverStatus.OPTIMAL
        judge_against_oracle(rows, cols, result, by_template({"x": "x_{id}"}), tolerance=SOLVER)

    def test_a_group_with_a_value_on_its_left_side_still_raises(self, decidb_cli):
        """The same clause with a factor that has a value: group a holds an instance, whose two values are an error."""
        sql = f"""SELECT id, x {table('t', TIGHT, TIGHT_ROWS)} DECIDE x(REAL)
            SUCH THAT x <= 100 AND (SELECT 2.0::DOUBLE) * sum(x) by (t.g) = at(previous: t.c) {OVER_S} MAXIMIZE sum(x)"""
        decidb_cli.assert_error_at(
            sql, kind="Invalid Input Error", at="at(previous: t.c)", word="(3.0 and 4.0) in the group t.g = 'a'"
        )

    @pytest.mark.parametrize(
        "bound, c",
        [
            # `previous` reads NULL, NaN, 5, and row 2, in no class, is the only row that reads the NaN.
            pytest.param("at(previous: t.c) {over}", ("NaN", 5.0, 7.0), id="a-nan"),
            # `previous` reads NULL, -4, 9, and only row 2 reads the -4 that `sqrt` refuses.
            pytest.param("sqrt(at(previous: t.c) {over})", (-4.0, 9.0, 7.0), id="an-error-computing-it"),
        ],
    )
    def test_a_row_in_no_class_computes_no_bound(self, decidb_cli, scope_solver, bound, c):
        """No instance reads the row's bound, so the bound is not computed there, as for a column."""
        rows = ", ".join(f"({i + 1}, 'a', {'NULL' if i == 1 else 1}, {i + 1}, '{v}'::DOUBLE)" for i, v in enumerate(c))
        sql = f"""SELECT id, x FROM (VALUES {rows}) t({', '.join(CLASSED)}) DECIDE x(REAL)
            SUCH THAT x <= 100 AND per t.k: sum(x) by (t.g) <= {bound.format(over=OVER_S)} MAXIMIZE sum(x) ORDER BY id"""
        # `sqrt` of a negative value raises: the oracle reads it as a NaN, which raises wherever it is read.
        payload = Col(lambda r: math.sqrt(r["c"]) if r["c"] >= 0 else math.nan) if "sqrt" in bound else Col("c")
        oracle_rows = tuple((i + 1, "a", None if i == 1 else 1, i + 1, float(v)) for i, v in enumerate(c))
        body = le(SUM_X_G, At(previous(), payload, C_OVER_S))
        clauses = [clause(le(X, 100)), clause(body, per=("k",))]
        _judged_tight(decidb_cli, scope_solver, sql, CLASSED, oracle_rows, clauses)

    def test_a_row_in_a_class_still_raises_on_its_nan(self, decidb_cli):
        """Row 2 is in a class now, so its bound reads the NaN of row 1."""
        rows = ", ".join(f"({i + 1}, 'a', 1, {i + 1}, '{v}'::DOUBLE)" for i, v in enumerate(("NaN", 5.0, 7.0)))
        sql = f"""SELECT id, x FROM (VALUES {rows}) t({', '.join(CLASSED)}) DECIDE x(REAL)
            SUCH THAT x <= 100 AND per t.k: sum(x) by (t.g) <= at(previous: t.c) {OVER_S} MAXIMIZE sum(x)"""
        decidb_cli.assert_error_at(sql, kind="Invalid Input Error", at="at(previous: t.c)", word="is NaN on some rows")


def test_a_frames_two_positions_read_in_its_own_order(decidb_cli):
    """The message quotes a frame's first and last position (guide §7.3), so a descending key reads 3 first."""
    sql = """SELECT id, y FROM (VALUES (1, 1), (2, 2), (3, 3)) t(id, k) DECIDE per (): y(REAL)
        SUCH THAT y <= 3 MAXIMIZE at(previous else 0: y) over (t.k desc)"""
    decidb_cli.assert_error_at(
        sql,
        kind="Invalid Input Error",
        at="at(previous else 0: y) over (t.k desc)",
        word="reads more than one position over the kept rows (t.k = 3, 1)",
    )


def test_a_frame_text_holds_no_tag(decidb_cli):
    """A cast under a function in a payload records its text, and the frame's text prints it, not its tag."""
    frame = "at(next else 0: abs(CAST(t.v AS DOUBLE))) over (t.id)"
    sql = f"""SELECT id, x FROM (VALUES (1, 1.0::DOUBLE), (2, 2.0::DOUBLE)) t(id, v) DECIDE x(REAL)
        SUCH THAT x <= 7 MAXIMIZE sum(x) - {frame}"""
    decidb_cli.assert_error_at(sql, kind="Invalid Input Error", at=frame, word=f"'{frame}'")


def test_a_frame_order_key_holds_no_tag(decidb_cli):
    """The order key's name prints in the message, with a cast under a function in it. Rows 2 and 3 are one position."""
    sql = """SELECT id, x FROM (VALUES (1, 1.0::DOUBLE, 10.0::DOUBLE), (2, 2.0::DOUBLE, 20.0::DOUBLE),
            (3, 2.0::DOUBLE, 30.0::DOUBLE)) t(id, k, v) DECIDE x(REAL)
        SUCH THAT x <= at(next else 0: t.v) over (abs(CAST(t.k AS DOUBLE))) MAXIMIZE sum(x)"""
    decidb_cli.assert_error_at(
        sql,
        kind="Invalid Input Error",
        at="at(next else 0: t.v)",
        word="finds 2 rows at abs(CAST(t.k AS DOUBLE)) = 2.0",
    )


def test_a_frame_else_holds_no_tag(decidb_cli):
    """The refusal quotes the `else` as written, with a cast under a function in it."""
    sql = """SELECT id, x FROM (VALUES (1, 1.0::DOUBLE)) t(id, c) DECIDE x(REAL)
        SUCH THAT x <= at(next else concat(CAST(t.c AS VARCHAR), 'x'): t.c) over (t.id) MAXIMIZE sum(x)"""
    decidb_cli.assert_error_at(
        sql,
        kind="Binder Error",
        at="concat(CAST(t.c AS VARCHAR), 'x')",
        word="else 'concat(CAST(t.c AS VARCHAR), 'x')' is not a number",
    )


NON_FINITE = ("id", "v", "e", "w")
NAN, INF = float("nan"), float("inf")
EACH_ROW = Over("id")


def _number(value):
    if value != value:
        return "'NaN'::DOUBLE"
    return "'Infinity'::DOUBLE" if value == INF else repr(float(value))


def _non_finite_query(rows, tail):
    tuples = ", ".join("(" + ", ".join([str(row[0])] + [_number(value) for value in row[1:]]) + ")" for row in rows)
    return f"SELECT id, x FROM (VALUES {tuples}) t({', '.join(NON_FINITE)}) DECIDE x(REAL) SUCH THAT {tail} ORDER BY id"


X_AT_MOST_TEN = clause(le(X, 10))
FRAME_VALUES = ((1, 1.0, 0.0, 1.0), (2, 2.0, 0.0, 1.0), (3, 3.0, 0.0, 1.0), (4, 1.0, 0.0, 1.0))


def _with(rows, column, at, value):
    """`rows` with `value` in `column` of the row whose id is `at`."""
    index = NON_FINITE.index(column)
    return tuple(row[:index] + (value,) + row[index + 1 :] if row[0] == at else row for row in rows)


# (rows, the SUCH THAT tail with `{v}` where the refused value stands, that value as written, its role, the oracle's
# clauses and objective given the edit that wraps a value). Each case reaches a place that reads a frame's value, or a
# value beside a frame, that no other does.
NON_FINITE_EDITS = [
    pytest.param(
        _with(FRAME_VALUES, "w", 2, NAN),
        "AND x <= at(previous else 0: t.v) over (t.id) AND sum(x * {v}) <= 50 MAXIMIZE sum(x)",
        "t.w",
        "coefficient",
        lambda edit: (
            [
                clause(le(X, At(previous(), Col("v"), EACH_ROW, fallback=Const(0)))),
                clause(le(reduce("sum", X * edit(Col("w"))), 50)),
            ],
            MAXIMIZE_X,
        ),
        id="plain-column-beside-a-frame",
    ),
    pytest.param(
        ((1, 1.0, NAN, 1.0), (2, 2.0, 1.0, 1.0)),
        "AND x <= {v} MAXIMIZE sum(x)",
        "at(previous else t.e: t.v) over (t.id)",
        "bound",
        lambda edit: (
            [clause(le(X, edit(At(previous(), Col("v"), EACH_ROW, fallback=Col("e")))))],
            MAXIMIZE_X,
        ),
        id="point-else-not-finite",
    ),
    pytest.param(
        _with(FRAME_VALUES, "v", 1, NAN),
        "AND x <= {v} MAXIMIZE sum(x)",
        "at(previous: t.v) over (t.id)",
        "bound",
        lambda edit: ([clause(le(X, edit(At(previous(), Col("v"), EACH_ROW))))], MAXIMIZE_X),
        id="point-bound",
    ),
    pytest.param(
        _with(FRAME_VALUES, "v", 3, INF),
        "AND x * {v} <= 6 MAXIMIZE sum(x)",
        "sum(from previous to next: t.v) over (t.id)",
        "coefficient",
        lambda edit: (
            [clause(le(X * edit(Range("sum", previous(), next_(), Col("v"), EACH_ROW)), 6))],
            MAXIMIZE_X,
        ),
        id="range-infinite",
    ),
    pytest.param(
        _with(FRAME_VALUES, "v", 3, NAN),
        "AND x <= {v} MAXIMIZE sum(x)",
        "min(from previous to next: t.v) over (t.id)",
        "bound",
        lambda edit: (
            [clause(le(X, edit(Range("min", previous(), next_(), Col("v"), EACH_ROW))))],
            MAXIMIZE_X,
        ),
        id="range-window-reads-a-nan",
    ),
    pytest.param(
        _with(FRAME_VALUES, "v", 2, NAN),
        "AND x <= {v} MAXIMIZE sum(x)",
        "min(at(previous: t.v) over (t.id))",
        "bound",
        lambda edit: (
            [clause(le(X, edit(reduce("min", At(previous(), Col("v"), EACH_ROW)))))],
            MAXIMIZE_X,
        ),
        id="reducer-over-frames",
    ),
    pytest.param(
        _with(FRAME_VALUES, "v", 3, INF),
        "MINIMIZE sum(abs(x - {v}))",
        "at(previous else 0: t.v) over (t.id)",
        "coefficient",
        lambda edit: (
            [],
            Objective(
                ObjSense.MINIMIZE,
                reduce("sum", Abs(X - edit(At(previous(), Col("v"), EACH_ROW, fallback=Const(0))))),
            ),
        ),
        id="abs-argument",
    ),
    pytest.param(
        _with(FRAME_VALUES[:3], "v", 2, NAN),
        "AND x <= norm({v}, 0) MAXIMIZE sum(x)",
        "at(first: t.v) over (t.id within t.id)",
        "bound",
        lambda edit: (
            [clause(le(X, reduce("count", edit(At(FIRST, Col("v"), Over("id", within=("id",)))))))],
            MAXIMIZE_X,
        ),
        id="norm-body",
    ),
]


class TestNonFiniteEdit:
    """A NaN or an infinite value is refused where it stands. Writing it again as `CASE WHEN <test> THEN <value> END`,
    whatever kind of value it is, makes it NULL on the rows it fails, as the oracle's `Finite` does, and the query
    answers as the oracle does: a `when` would drop its rows before any frame is computed, and so move every frame's
    timeline, even for a plain column."""

    @pytest.mark.parametrize("rows, tail, written, role, model", NON_FINITE_EDITS)
    def test_the_edit_a_message_gives_runs_and_answers_as_the_oracle_does(
        self, decidb_cli, scope_solver, rows, tail, written, role, model
    ):
        refused = decidb_cli.execute_raw(_non_finite_query(rows, "x <= 10 " + tail.format(v=written)))
        assert refused.returncode != 0, refused.stderr
        decidb_cli.assert_error_at(
            _non_finite_query(rows, "x <= 10 " + tail.format(v=written)), kind="Invalid Input Error", at=written
        )
        test = f"NOT isnan({written})" if role == "bound" else f"isfinite({written})"
        edit = f"CASE WHEN {test} THEN {written} END"
        clauses, objective = model(lambda value: Finite(value, nan_only=role == "bound"))
        _judged(
            decidb_cli,
            scope_solver,
            _non_finite_query(rows, "x <= 10 " + tail.format(v=edit)),
            table_rows(NON_FINITE, rows),
            [Decision("x", var_type=VarType.CONTINUOUS)],
            [X_AT_MOST_TEN] + clauses,
            objective,
        )

    def test_a_range_counts_the_nan_it_reads(self, decidb_cli, scope_solver):
        """COUNT reads no number: a window with a NaN in it counts it (guide §3) and no refusal follows, so the
        bound is each window's size."""
        rows = _with(FRAME_VALUES, "v", 3, NAN)
        _judged(
            decidb_cli,
            scope_solver,
            _non_finite_query(rows, "x <= 10 AND x <= count(from previous to next: t.v) over (t.id) MAXIMIZE sum(x)"),
            table_rows(NON_FINITE, rows),
            [Decision("x", var_type=VarType.CONTINUOUS)],
            [clause(le(X, Range("count", previous(), next_(), Col("v"), EACH_ROW)))],
            MAXIMIZE_X,
        )
