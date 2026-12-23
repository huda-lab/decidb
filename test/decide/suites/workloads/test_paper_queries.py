"""Every query the paper publishes, run as printed: ``context/website/assets/DeciDB_Paper.pdf`` (CIDR 2027), Figures 1,
2, 10 and 11, the rules quoted in §3, the benchmark queries of Appendix A, and the 22 queries of the comparison behind
Table 1, read from ``conciseness/``.

The paper is final, so a query's text is never edited here: only the tables under it are this module's, and the figures
use the paper's own rows. Each answer is judged by the language oracle, which states the query on the rows DuckDB gives
its FROM clause.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import duckdb
import pytest

from suites.diagnose import relation
from suites.language.scope_cases import answer
from testkit.judge.alignment import by_template
from testkit.judge.answer import judge_against_oracle, judge_language
from testkit.oracle.language import (
    FIRST,
    GLOBAL,
    LAST,
    Abs,
    AnrModel,
    At,
    Col,
    Decision,
    Objective,
    Over,
    Range,
    Scope,
    Var,
    clause,
    eq,
    ge,
    le,
    next_,
    previous,
    reduce,
)
from testkit.oracle.model import ObjSense, SolverStatus, VarType
from testkit.oracle.tolerance import SOLVER

CONCISENESS = Path(__file__).resolve().parents[4] / "conciseness"

BOOL, INT, REAL = VarType.BINARY, VarType.INTEGER, VarType.CONTINUOUS


def minimize(body) -> Objective:
    return Objective(ObjSense.MINIMIZE, body)


def maximize(body) -> Objective:
    return Objective(ObjSense.MAXIMIZE, body)


def total(body, **scope):
    return reduce("sum", body, **scope)


def between(body, low, high) -> list[Scope]:
    return [clause(ge(body, low)), clause(le(body, high))]


@dataclass(frozen=True)
class Query:
    """A printed query and the oracle's statement of it. ``rows`` is the relation its decisions are made over, as plain
    SQL on ``tables``. ``identity`` names the output columns that tell its rows apart; a decision keyed by fewer shows
    one value on each row of its class. ``read`` gives the output rows of a query that does not print its decisions
    row by row the values it chose."""

    tables: str
    rows: str
    identity: tuple[str, ...]
    decisions: Sequence[Decision]
    clauses: Sequence[Scope]
    objective: Objective | None
    distinct: bool = False
    read: Callable[[list[dict], list[dict]], list[dict]] | None = None


def _number(value):
    return float(value) if isinstance(value, Decimal) else value


def _input_rows(query: Query) -> list[dict]:
    with duckdb.connect() as connection:
        connection.execute(query.tables)
        cursor = connection.execute(query.rows)
        names = [column[0] for column in cursor.description]
        return [dict(zip(names, map(_number, row))) for row in cursor.fetchall()]


def _judge(cli, solver, sql: str, query: Query) -> list[dict]:
    """Run ``sql`` as printed and hold its answer to the oracle's model and optimum; returns the rows it printed."""
    rows = _input_rows(query)
    printed = answer(cli, f"{query.tables} {sql}")
    if query.read:
        aligned = query.read(printed, rows)
    else:

        def identity(row: Mapping) -> tuple:
            return tuple(row[column] for column in query.identity)

        by_identity = {identity(row): row for row in printed}
        expected = {identity(row) for row in rows}
        assert len(printed) == (len(expected) if query.distinct else len(rows)), printed
        assert len(by_identity) == len(printed) and set(by_identity) == expected, printed
        aligned = [by_identity[identity(row)] for row in rows]
    model = AnrModel(rows, query.decisions)
    best = model.solve(solver, query.clauses, query.objective)
    assert best.status == SolverStatus.OPTIMAL, best.status
    reached = judge_language(model, aligned, query.clauses, query.objective)
    if query.objective:
        assert reached == pytest.approx(best.objective, abs=SOLVER)
    return printed


# --- The figures ----------------------------------------------------------------------------------------------------


def relief_tables(r2_priority: str, t2_capacity: int) -> str:
    """Figure 1's three tables. Figure 10 changes R2's priority and T2's capacity."""
    return f"""
        CREATE TEMP TABLE Depots AS FROM (VALUES ('D1', 800, 12000), ('D2', 500, 8000)) t(depotID, stock, opening_cost);
        CREATE TEMP TABLE Regions AS FROM (VALUES ('R1', 450, 'critical'), ('R2', 600, '{r2_priority}'))
            t(regionID, demand, priority);
        CREATE TEMP TABLE Routes AS FROM (VALUES ('T1', 'D1', 'R1', 500, 4), ('T2', 'D1', 'R2', {t2_capacity}, 6),
            ('T3', 'D2', 'R2', 300, 3)) t(routeID, depotID, regionID, capacity, unit_cost);
    """


FIGURE_1 = """select routeID, depotID, regionID, open, ship
decide per depotID: open BOOL,
       per routeID: ship INT
from Depots join Routes using (depotID)
join Regions using (regionID)
such that
    ship between 0 and capacity * open and
    per depotID: sum(ship) by (depotID) <= stock and
    when priority = 'critical' per regionID:
        sum(ship) by (regionID) >= demand
minimize sum(unit_cost * ship)
       + sum(per depotID: opening_cost * open);"""

OPEN, SHIP = Var("open"), Var("ship")
RELIEF_DECISIONS = (Decision("open", ("depotID",), BOOL), Decision("ship", ("routeID",)))
RELIEF_CLAUSES = (
    *between(SHIP, 0, Col("capacity") * OPEN),
    clause(le(total(SHIP, by=("depotID",)), Col("stock")), per=("depotID",)),
    clause(
        ge(total(SHIP, by=("regionID",)), Col("demand")), when=lambda r: r["priority"] == "critical", per=("regionID",)
    ),
)
RELIEF_COST = minimize(total(Col("unit_cost") * SHIP) + total(Col("opening_cost") * OPEN, per=("depotID",)))
RELIEF_ROWS = "SELECT * FROM Depots JOIN Routes USING (depotID) JOIN Regions USING (regionID)"


def relief(*rules: Scope, extra: Sequence[Decision] = (), objective: Objective = RELIEF_COST) -> Query:
    """Figure 1's query with ``rules`` and ``extra`` decisions beside its own."""
    return Query(
        relief_tables("standard", 350),
        RELIEF_ROWS,
        ("routeID",),
        (*RELIEF_DECISIONS, *extra),
        (*RELIEF_CLAUSES, *rules),
        objective,
    )


PRESSURE_TABLES = """
    CREATE TEMP TABLE PressureLimits AS FROM (VALUES ('G1', 8, 20, 2), ('G2', 50, 70, 3))
        t(gaugeID, minP, maxP, maxStep);
    CREATE TEMP TABLE Readings AS FROM (VALUES ('G1', 1, 10), ('G1', 2, 40), ('G1', 3, 11), ('G1', 4, 12),
        ('G2', 1, 60), ('G2', 2, 61)) t(gaugeID, timestamp, observed);
"""

FIGURE_2 = """select gaugeID, timestamp, observed, corrected
decide corrected REAL
from Readings join PressureLimits using (gaugeID)
such that
    corrected between minP and maxP and
    abs(corrected - at(previous: corrected)
        over (timestamp within gaugeID)) <= maxStep
minimize sum(abs(corrected - observed));"""

CORRECTED = Var("corrected")
BY_GAUGE = Over("timestamp", within=("gaugeID",))


def pressure(neighbour) -> Query:
    """Figure 2's query, whose rule keeps a reading within ``maxStep`` of ``neighbour``."""
    return Query(
        PRESSURE_TABLES,
        "SELECT * FROM Readings JOIN PressureLimits USING (gaugeID)",
        ("gaugeID", "timestamp"),
        [Decision("corrected", var_type=REAL)],
        [
            *between(CORRECTED, Col("minP"), Col("maxP")),
            clause(le(Abs(CORRECTED - neighbour), Col("maxStep"))),
        ],
        minimize(total(Abs(CORRECTED - Col("observed")))),
    )


@pytest.mark.smoke
def test_figure_1_the_relief_query(decidb_cli, oracle_solver):
    """The answer is the one printed; a BOOL reads 1 and 0 where the figure prints true and false (D93)."""
    printed = _judge(decidb_cli, oracle_solver, FIGURE_1, relief())
    assert sorted((r["routeID"], r["depotID"], r["regionID"], r["open"], r["ship"]) for r in printed) == [
        ("T1", "D1", "R1", 1, 450),
        ("T2", "D1", "R2", 1, 0),
        ("T3", "D2", "R2", 0, 0),
    ]


def test_figure_2_the_pressure_query(decidb_cli, oracle_solver):
    """Several corrections cost the least, so the answer is held to the optimum and not to the figure's rows, whose own
    cost is that optimum: 28, all of it at G1's second reading."""
    query = pressure(At(previous(), CORRECTED, BY_GAUGE))
    printed = _judge(decidb_cli, oracle_solver, FIGURE_2, query)
    figure = {("G1", 1): 10, ("G1", 2): 12, ("G1", 3): 11, ("G1", 4): 12, ("G2", 1): 60, ("G2", 2): 61}
    rows = _input_rows(query)
    shown = [{**row, "corrected": figure[row["gaugeID"], row["timestamp"]]} for row in rows]
    cost = judge_language(AnrModel(rows, query.decisions), shown, query.clauses, query.objective)
    assert sum(abs(r["corrected"] - r["observed"]) for r in printed) == pytest.approx(cost, abs=SOLVER)


COLUMNS = ("outcome", "clause", "repair", "kind", "applies_to", "objective")


def test_figure_10_the_diagnosis_of_an_infeasible_query(decidb_cli):
    """Figure 1's query, unchanged, on the data that makes it infeasible. The relation is the one printed, but for the
    capitals of a rebuilt repair and the ``outcome`` of the final row (pipeline/architecture.md §5). The oracle judges
    this repair and its objective in ``suites/diagnose/test_written_clause.py``."""
    result = relation.run(decidb_cli, FIGURE_1.rstrip(";"), setup=relief_tables("critical", 250))
    written = "ship between 0 and capacity * open"
    rows = relation.rows(result)
    assert [tuple(row[column] for column in COLUMNS[:5]) for row in rows] == [
        ("infeasible", written, "ship BETWEEN 0 AND capacity * open + 25", "add offset", "all"),
        ("infeasible", "NULL", "NULL", "NULL", "NULL"),
    ], (
        result.stdout + result.stderr
    )
    assert rows[0]["objective"] == "NULL" and float(rows[1]["objective"]) == pytest.approx(24425), rows


FIGURE_11 = """diagnose select routeID, regionID, ship
decide per routeID: ship INT
from Routes join Regions using (regionID)
such that
    when priority = 'critical' per regionID:
        sum(ship) by (regionID) >= demand
maximize sum(ship);"""


def test_figure_11_the_diagnosis_of_an_unbounded_query(decidb_cli):
    """The relation is the one printed. The oracle judges it in ``suites/diagnose/test_unbounded_variables.py``."""
    result = decidb_cli.execute_script(".mode csv\n" + relief_tables("critical", 250) + FIGURE_11)
    assert [tuple(row[column] for column in COLUMNS) for row in relation.rows(result)] == [
        ("unbounded", "per routeID: ship INT", "per routeID: ship <= <cap>", "add bound", "all", "NULL")
    ], (result.stdout + result.stderr)


# --- The rules of §3, each in the query the section reads it with -----------------------------------------------------

STOCK_RULE = "per depotID: sum(ship) by (depotID) <= stock and"
SHIP_BY_REGION = reduce("avg", SHIP, by=("regionID",))


def _with_rule(rule: str) -> str:
    return FIGURE_1.replace(STOCK_RULE, f"{STOCK_RULE}\n    {rule} and")


def _minimizing_a_bound(rule: str, declaration: str) -> str:
    """Figure 1's query with a query-wide decision that ``rule`` holds above a value of each group, minimized."""
    name = declaration.split()[-2]
    sql = (
        _with_rule(rule)
        .replace("ship INT", f"ship INT,\n       {declaration}")
        .replace("open, ship", f"open, ship, {name}")
    )
    return sql[: sql.index("minimize")] + f"minimize {name};"


def _with_neighbour(neighbour: str) -> str:
    return FIGURE_2.replace("at(previous: corrected)", neighbour)


SECTION_3 = {
    "a-query-wide-cost-limit": (
        _with_rule("per (): sum(unit_cost * ship) <= 15000"),
        relief(clause(le(total(Col("unit_cost") * SHIP), 15000), per=GLOBAL)),
    ),
    "a-query-wide-decision": (
        _minimizing_a_bound(
            "per regionID: demand - sum(ship) by (regionID) <= max_shortfall", "per (): max_shortfall INT"
        ),
        relief(
            clause(le(Col("demand") - total(SHIP, by=("regionID",)), Var("max_shortfall")), per=("regionID",)),
            extra=[Decision("max_shortfall", GLOBAL)],
            objective=minimize(Var("max_shortfall")),
        ),
    ),
    "half-of-the-network": (
        _with_rule("per routeID: ship <= 0.5 * sum(ship)"),
        relief(clause(le(SHIP, 0.5 * total(SHIP)), per=("routeID",))),
    ),
    "a-regional-average": (
        _with_rule("per routeID: ship <= 1.1 * (avg(ship) by (regionID))"),
        relief(clause(le(SHIP, 1.1 * SHIP_BY_REGION), per=("routeID",))),
    ),
    "a-nested-objective": (
        FIGURE_1[: FIGURE_1.index("minimize")] + "minimize max(per routeID: ship - (avg(ship) by (regionID)));",
        relief(objective=minimize(reduce("max", SHIP - SHIP_BY_REGION, per=("routeID",)))),
    ),
    "the-nested-objective-by-hand": (
        _minimizing_a_bound("per routeID: ship - (avg(ship) by (regionID)) <= max_excess", "per (): max_excess REAL"),
        relief(
            clause(le(SHIP - SHIP_BY_REGION, Var("max_excess")), per=("routeID",)),
            extra=[Decision("max_excess", GLOBAL, REAL)],
            objective=minimize(Var("max_excess")),
        ),
    ),
    "equal-shipments": (
        _with_rule("when regionID = 'R2': ship = avg(ship) by (regionID)"),
        relief(clause(eq(SHIP, SHIP_BY_REGION), when=lambda r: r["regionID"] == "R2")),
    ),
    "per-star": (
        FIGURE_2.replace("decide corrected", "decide per *: corrected"),
        pressure(At(previous(), CORRECTED, BY_GAUGE)),
    ),
    "a-neighbourhood-average": (
        _with_neighbour("avg(from previous to next: corrected)"),
        pressure(Range("avg", previous(), next_(), CORRECTED, BY_GAUGE)),
    ),
    "a-complete-neighbourhood": (
        _with_neighbour("avg(from previous to next all: corrected)"),
        pressure(Range("avg", previous(), next_(), CORRECTED, BY_GAUGE, all=True)),
    ),
}


@pytest.mark.parametrize("name", SECTION_3)
def test_a_rule_of_section_3(decidb_cli, oracle_solver, name):
    sql, query = SECTION_3[name]
    _judge(decidb_cli, oracle_solver, sql, query)


# --- Appendix A -------------------------------------------------------------------------------------------------------

#: 40 part offers of TPC-H's shape, 4 suppliers a part, no two offers of one supplier tied.
PARTSUPP = """CREATE TEMP TABLE partsupp AS
    SELECT p AS ps_partkey, s AS ps_suppkey, (p * 2477 + s * 991) % 9999 + 1 AS ps_availqty,
        ((p * 37 + s * 73) % 1000 + 1)::DECIMAL(15, 2) AS ps_supplycost FROM range(1, 11) a(p), range(1, 5) b(s);"""

PICK, COST, STOCK = Var("pick"), Col("ps_supplycost"), Col("ps_availqty")


def offers(decision: Decision, clauses, objective) -> Query:
    return Query(PARTSUPP, "SELECT * FROM partsupp", ("ps_partkey", "ps_suppkey"), [decision], clauses, objective)


APPENDIX_A = {
    "Q1A": (
        """select ps_partkey, ps_suppkey, ps_supplycost, ship
decide ship REAL
from partsupp
such that
    ship between 0 and ps_availqty and
    per ps_partkey: sum(ship) by (ps_partkey) <= 5000
maximize sum(ps_supplycost * ship);""",
        offers(
            Decision("ship", var_type=REAL),
            [*between(SHIP, 0, STOCK), clause(le(total(SHIP, by=("ps_partkey",)), 5000), per=("ps_partkey",))],
            maximize(total(COST * SHIP)),
        ),
    ),
    "Q1B": (
        """select ps_partkey, ps_suppkey, ps_availqty, ps_supplycost, ship
decide ship REAL
from partsupp
such that
    ship between 0 and 1 and
    per (): sum(ship * ps_supplycost) <= 0.1 * sum(ps_supplycost)
maximize sum(ps_availqty * ship);""",
        offers(
            Decision("ship", var_type=REAL),
            [*between(SHIP, 0, 1), clause(le(total(SHIP * COST), 0.1 * total(COST)), per=GLOBAL)],
            maximize(total(STOCK * SHIP)),
        ),
    ),
    "Q2A": (
        """select ps_partkey, ps_suppkey, ps_availqty, pick
decide pick BOOL
from partsupp
such that
    per ps_suppkey: sum(pick) by (ps_suppkey) <= 2
maximize sum(ps_availqty * pick);""",
        offers(
            Decision("pick", var_type=BOOL),
            [clause(le(total(PICK, by=("ps_suppkey",)), 2), per=("ps_suppkey",))],
            maximize(total(STOCK * PICK)),
        ),
    ),
    "Q2B": (
        """select ps_partkey, ps_suppkey, ps_availqty, pick
decide pick BOOL
from partsupp
such that
    per (): sum(pick) <= 0.1 * count(*)
maximize sum(ps_availqty * pick);""",
        offers(
            Decision("pick", var_type=BOOL),
            [clause(le(total(PICK), 0.1 * total(1)), per=GLOBAL)],
            maximize(total(STOCK * PICK)),
        ),
    ),
}

Q3 = """select ps_partkey, ps_suppkey, ship
decide ship REAL
from partsupp
such that
    ship between 0 and ps_availqty
minimize sum(power(ship - 5000, 2));"""


@pytest.mark.parametrize("name", APPENDIX_A)
def test_a_benchmark_query_of_appendix_a(decidb_cli, oracle_solver, name):
    sql, query = APPENDIX_A[name]
    _judge(decidb_cli, oracle_solver, sql, query)


def test_the_separable_benchmark_query_of_appendix_a(decidb_cli, oracle_solver):
    """Q3 squares its decision, which the language oracle does not state, so the solver's own oracle does."""
    with duckdb.connect() as connection:
        stock = connection.execute(f"{PARTSUPP} SELECT ps_partkey, ps_suppkey, ps_availqty FROM partsupp").fetchall()
    oracle_solver.create_model("appendix_a_q3")
    names = [f"ship_{part}_{supplier}" for part, supplier, _ in stock]
    for name, (_, _, available) in zip(names, stock):
        oracle_solver.add_variable(name, REAL, lb=0.0, ub=float(available))
    oracle_solver.set_quadratic_objective(
        dict.fromkeys(names, -10000.0),
        {(name, name): 1.0 for name in names},
        ObjSense.MINIMIZE,
        constant=5000.0**2 * len(names),
    )
    result = oracle_solver.solve()
    assert result.status == SolverStatus.OPTIMAL
    rows, columns = decidb_cli.execute(f"{PARTSUPP} {Q3}")
    assert len(rows) == len(stock)
    judge_against_oracle(rows, columns, result, by_template({"ship": "ship_{ps_partkey}_{ps_suppkey}"}))


# --- The comparison behind Table 1 ------------------------------------------------------------------------------------


def _var(name: str, *key: str, kind=REAL) -> tuple[Var, Decision]:
    return Var(name), Decision(name, key or None, kind)


HOURS, _HOURS = _var("hours", "workload_id")
CHOSEN, _CHOSEN = _var("chosen", "product_id", kind=BOOL)
ACTIVE, _ACTIVE = _var("active", "wh_id", "store_id", kind=BOOL)
QUANTITY, _QUANTITY = _var("quantity", "wh_id", "store_id")
RESERVED, _RESERVED = _var("reserved", "region")
SPOT, _SPOT = _var("spot", "region", "store_id")
ASSIGNED, _ASSIGNED = _var("assigned", "item_id", "batch_id", kind=BOOL)
START, _START = _var("start_time", "batch_id")
SERVINGS, _SERVINGS = _var("servings", "item_id")
UNITS, _UNITS = _var("units_produced", "product_id", kind=INT)
SHIFT, _SHIFT = _var("assigned", "worker_id", "shift_id", kind=BOOL)
OPENED, _OPENED = _var("opened", "facility_id", kind=BOOL)
AMOUNT, _AMOUNT = _var("amount", "facility_id", "customer_id")
USED, _USED = _var("active", "pool_id", "workload_id", kind=BOOL)
SERVED, _SERVED = _var("quantity", "pool_id", "workload_id")
PRODUCE, _PRODUCE = _var("produce", "product", "period")
INVENTORY, _INVENTORY = _var("inventory", "product", "period")
BY_PRODUCT = Over("period", within=("product",))

BATCHES = Query(
    """CREATE TEMP TABLE items AS FROM (VALUES ('i1', 4, 10), ('i2', 5, 30), ('i3', 3, 20))
        t(item_id, weight, ready_time);
    CREATE TEMP TABLE batches AS FROM (VALUES ('b1', 8, 60), ('b2', 6, 45)) t(batch_id, capacity, processing_time);""",
    "SELECT * FROM items CROSS JOIN batches",
    ("item_id", "batch_id"),
    [_ASSIGNED, _START],
    [
        *between(START, 0, 1440),
        clause(eq(total(ASSIGNED, by=("item_id",)), 1), per=("item_id",)),
        clause(le(total(Col("weight") * ASSIGNED, by=("batch_id",)), Col("capacity")), per=("batch_id",)),
        clause(ge(START, Col("ready_time") * ASSIGNED)),
    ],
    minimize(reduce("max", START + Col("processing_time"))),
)

DEQL = {
    1: Query(
        """CREATE TEMP TABLE jobs AS FROM (VALUES ('w1', 5, 1000), ('w2', 9, 3000), ('w3', 7, 2500))
            t(workload_id, value_per_hour, max_hours);""",
        "SELECT * FROM jobs",
        ("workload_id",),
        [_HOURS],
        [*between(HOURS, 0, Col("max_hours")), clause(le(total(HOURS), 5000))],
        maximize(total(Col("value_per_hour") * HOURS)),
    ),
    2: Query(
        """CREATE TEMP TABLE Catalog AS FROM (VALUES ('p1', 400, 4.5), ('p2', 700, 4.9), ('p3', 300, 3.0),
            ('p4', 250, 4.0)) t(product_id, price, rating);""",
        "SELECT * FROM Catalog",
        ("product_id",),
        [_CHOSEN],
        [clause(le(total(Col("price") * CHOSEN), 1000))],
        maximize(total(Col("rating") * CHOSEN)),
    ),
    3: Query(
        """CREATE TEMP TABLE warehouses AS FROM (VALUES ('W1', 100), ('W2', 80)) t(wh_id, capacity);
        CREATE TEMP TABLE stores AS FROM (VALUES ('S1', 60), ('S2', 70)) t(store_id, demand);
        CREATE TEMP TABLE routes AS FROM (VALUES ('W1', 'S1', 4, 10), ('W1', 'S2', 6, 20), ('W2', 'S1', 5, 30),
            ('W2', 'S2', 3, 60)) t(from_wh, to_store, cost, time_hrs);""",
        """SELECT * FROM routes r JOIN warehouses w ON r.from_wh = w.wh_id JOIN stores s ON r.to_store = s.store_id
            WHERE time_hrs <= 48""",
        ("wh_id", "store_id"),
        [_ACTIVE, _QUANTITY],
        [
            *between(QUANTITY, 0, Col("capacity") * ACTIVE),
            clause(le(total(QUANTITY, by=("wh_id",)), Col("capacity")), per=("wh_id",)),
            clause(eq(total(QUANTITY, by=("store_id",)), Col("demand")), per=("store_id",)),
        ],
        minimize(total(Col("cost") * QUANTITY)),
    ),
    4: Query(
        """CREATE TEMP TABLE Stores AS FROM (VALUES ('E', 'S1', 10, 70), ('E', 'S2', 30, 40), ('W', 'S3', 20, 20))
            t(region, store_id, demand, spot_price);""",
        "SELECT * FROM Stores",
        ("region", "store_id"),
        [_RESERVED, _SPOT],
        [clause(ge(RESERVED, 0)), clause(ge(SPOT, 0)), clause(ge(RESERVED + SPOT, Col("demand")))],
        minimize(50 * total(RESERVED, per=("region",)) + total(Col("spot_price") * SPOT)),
    ),
    5: BATCHES,
    6: BATCHES,
    7: Query(
        """CREATE TEMP TABLE Foods AS FROM (VALUES ('beans', 2, 9, 7), ('rice', 1, 3, 1), ('eggs', 4, 13, 0))
            t(item_id, unit_cost, protein, fiber);""",
        "SELECT * FROM Foods",
        ("item_id",),
        [_SERVINGS],
        [
            *between(SERVINGS, 0, 10),
            clause(ge(total(Col("protein") * SERVINGS), 50)),
            clause(le(total(Col("protein") * SERVINGS), 160)),
            clause(ge(total(Col("fiber") * SERVINGS), 25)),
        ],
        minimize(total(Col("unit_cost") * SERVINGS)),
    ),
    8: Query(
        """CREATE TEMP TABLE Products AS FROM (VALUES ('p1', 3, 10, 5, 40), ('p2', 4, 2, 6, 30))
            t(product_id, production_cost, demand, min_production, max_production);""",
        "SELECT * FROM Products",
        ("product_id",),
        [_UNITS],
        [*between(UNITS, Col("min_production"), Col("max_production")), clause(ge(UNITS, Col("demand")))],
        minimize(total(Col("production_cost") * UNITS)),
    ),
    9: Query(
        """CREATE TEMP TABLE Workers AS FROM (VALUES ('w1', 5), ('w2', 3), ('w3', 8)) t(worker_id, skill_level);
        CREATE TEMP TABLE Shifts AS FROM (VALUES ('s1', 3), ('s2', 5)) t(shift_id, required_skill);""",
        """SELECT *, abs(skill_level - required_skill) AS mismatch FROM Workers CROSS JOIN Shifts
            WHERE skill_level >= required_skill""",
        ("worker_id", "shift_id"),
        [_SHIFT],
        [
            clause(le(total(SHIFT, by=("worker_id",)), 1), per=("worker_id",)),
            clause(eq(total(SHIFT, by=("shift_id",)), 1), per=("shift_id",)),
        ],
        minimize(total(SHIFT * Col("mismatch"))),
    ),
    10: Query(
        """CREATE TEMP TABLE Facilities AS FROM (VALUES ('F1', 100, 60), ('F2', 50, 40))
            t(facility_id, open_cost, capacity);
        CREATE TEMP TABLE Customers AS FROM (VALUES ('C1', 20), ('C2', 30)) t(customer_id, demand);
        CREATE TEMP TABLE TransportCosts AS FROM (VALUES ('F1', 'C1', 2), ('F1', 'C2', 3), ('F2', 'C1', 4),
            ('F2', 'C2', 1)) t(facility_id, customer_id, transport_cost);""",
        "SELECT * FROM Facilities JOIN TransportCosts USING (facility_id) JOIN Customers USING (customer_id)",
        ("facility_id", "customer_id"),
        [_OPENED, _AMOUNT],
        [
            *between(AMOUNT, 0, Col("demand")),
            clause(eq(total(AMOUNT, by=("customer_id",)), Col("demand")), per=("customer_id",)),
            clause(le(total(AMOUNT, by=("facility_id",)), Col("capacity") * OPENED), per=("facility_id",)),
        ],
        minimize(
            total(Col("open_cost") * OPENED, per=("facility_id",)) + total(Col("transport_cost") * AMOUNT),
        ),
    ),
    11: Query(
        """CREATE TEMP TABLE gpu_pools AS FROM (VALUES ('P1', 100, 640), ('P2', 80, 320))
            t(pool_id, capacity, memory_gb);
        CREATE TEMP TABLE workloads AS FROM (VALUES ('K1', 80, 100, 'realtime', 4), ('K2', 60, 300, 'batch', 2))
            t(workload_id, demand, min_memory_gb, qos_class, mem_per_unit);
        CREATE TEMP TABLE assignments AS FROM (VALUES ('P1', 'K1', 3, 50), ('P1', 'K2', 2, 80), ('P2', 'K1', 4, 20),
            ('P2', 'K2', 1, 150)) t(pool_id, workload_id, cost, latency_ms);""",
        """SELECT * FROM assignments JOIN gpu_pools USING (pool_id) JOIN workloads USING (workload_id)
            WHERE memory_gb >= min_memory_gb AND latency_ms <= 200""",
        ("pool_id", "workload_id"),
        [_USED, _SERVED],
        [
            *between(SERVED, 0, Col("capacity") * USED),
            clause(le(total(SERVED, by=("pool_id",)), Col("capacity")), per=("pool_id",)),
            clause(le(total(Col("mem_per_unit") * SERVED, by=("pool_id",)), Col("memory_gb")), per=("pool_id",)),
            clause(eq(total(SERVED, by=("workload_id",)), Col("demand")), per=("workload_id",)),
            clause(
                ge(
                    total(SERVED, when=lambda r: r["qos_class"] == "realtime", by=("pool_id",)),
                    0.4 * Col("capacity"),
                ),
                per=("pool_id",),
            ),
        ],
        minimize(total(Col("cost") * SERVED)),
    ),
    12: Query(
        """CREATE TEMP TABLE Inventory AS FROM (VALUES ('p1', 40, 15, 4.5, 'a', true), ('p2', 50, 10, 4.0, 'a', true),
            ('p3', 30, 20, 3.5, 'b', true), ('p4', 10, 5, 5.0, 'b', false))
            t(product_id, price, weight, rating, category, in_stock);""",
        "SELECT * FROM Inventory WHERE in_stock",
        ("product_id",),
        [_CHOSEN],
        [
            clause(le(total(Col("price") * CHOSEN), 100)),
            clause(le(total(Col("weight") * CHOSEN), 50)),
            clause(le(total(Col("weight") * CHOSEN, by=("category",)), 20), per=("category",)),
        ],
        maximize(total(Col("rating") * CHOSEN)),
    ),
    13: Query(
        """CREATE TEMP TABLE Production AS FROM (VALUES ('A', 1, 5, 12, 20, 4, 6, 3, 1, 2),
            ('A', 2, 5, 12, 20, 8, 6, 3, 1, 2), ('A', 3, 5, 12, 20, 10, 6, 3, 1, 2), ('B', 1, 2, 9, 15, 3, 4, 1, 2, 1),
            ('B', 2, 2, 9, 15, 5, 4, 1, 2, 1)) t(product, period, opening_stock, max_rate, warehouse_cap, demand,
            max_ramp, safety_stock, hold_cost, run_cost);""",
        "SELECT * FROM Production",
        ("product", "period"),
        [_PRODUCE, _INVENTORY],
        [
            *between(PRODUCE, 0, Col("max_rate")),
            *between(INVENTORY, 0, Col("warehouse_cap")),
            clause(
                eq(
                    INVENTORY,
                    At(previous(), INVENTORY, BY_PRODUCT, fallback=Col("opening_stock")) + PRODUCE - Col("demand"),
                )
            ),
            clause(le(At(next_(), PRODUCE, BY_PRODUCT) - PRODUCE, Col("max_ramp"))),
            clause(ge(At(FIRST, INVENTORY, BY_PRODUCT), Col("safety_stock"))),
            clause(ge(At(LAST, INVENTORY, BY_PRODUCT), Col("safety_stock"))),
        ],
        minimize(total(Col("hold_cost") * INVENTORY + Col("run_cost") * PRODUCE)),
    ),
}

ENERGY, KEEP, MEMBER, SHARE, Q = Var("e"), Var("keep"), Var("m"), Var("quantity"), Var("q")
DAILY = Var("exp_daily")
#: What each time slot is out of balance by.
IMBALANCE = minimize(total(Abs(total(ENERGY, by=("tid",))), per=("tid",)))
#: Flexible loads, two of which can produce: a load's lower bound read from data replaces the default floor of 0 (D41).
F_IN = """CREATE TEMP TABLE f_in AS FROM (VALUES (1, 1, -4, 4), (2, 1, 2, 6), (3, 2, -3, -1), (4, 2, 0, 2))
    t(fid, tid, e_l, e_h);"""
ORDERS = """CREATE TEMP TABLE lineitem AS FROM (VALUES (1, 1, 1, 30), (1, 2, 1, 40), (2, 1, 2, 20), (2, 3, 1, 25))
        t(ok, pk, sk, quant);
    CREATE TEMP TABLE partsupp AS FROM (VALUES (1, 1), (1, 2), (2, 1), (2, 3), (3, 1), (3, 2)) t(pk, sk);"""

_SUDOKU = (
    "53..7....",
    "6..195...",
    ".98....6.",
    "8...6...3",
    "4..8.3..1",
    "7...2...6",
    ".6....28.",
    "...419..5",
    "....8..79",
)
SUDOKU = "CREATE TEMP TABLE sudoku AS FROM (VALUES {}) t(id, col, lin, val);".format(
    ", ".join(
        f"(1, {col}, {lin}, {'NULL' if digit == '.' else digit})"
        for lin, line in enumerate(_SUDOKU, 1)
        for col, digit in enumerate(line, 1)
    )
)


def _read_sudoku(printed: list[dict], rows: list[dict]) -> list[dict]:
    """The query prints the candidate it chose for each cell."""
    chosen = {(r["id"], r["col"], r["lin"], r["val"]) for r in printed}
    assert len(printed) == len(chosen) == 81, printed
    return [{"chosen": int((r["id"], r["col"], r["lin"], r["candidate"]) in chosen)} for r in rows]


def _read_diet(printed: list[dict], rows: list[dict]) -> list[dict]:
    """The query prints a commodity bought by the year, and leaves out one that is not bought."""
    yearly = {r["cid"]: r["exp_yearly"] for r in printed}
    assert len(yearly) == len(printed) and set(yearly) <= {r["cid"] for r in rows}, printed
    return [{"exp_daily": yearly.get(r["cid"], 0.0) / 365.25} for r in rows]


SOLVEDB = {
    1: Query(
        F_IN,
        "SELECT * FROM f_in",
        ("fid",),
        [Decision("e", var_type=REAL, lb=float("-inf"))],
        between(ENERGY, Col("e_l"), Col("e_h")),
        IMBALANCE,
    ),
    2: Query(
        F_IN,
        "SELECT * FROM f_in",
        ("fid",),
        [Decision("e", lb=float("-inf"))],
        [*between(ENERGY, Col("e_l"), Col("e_h")), clause(le(total(ENERGY, by=("fid",)), 100))],
        IMBALANCE,
    ),
    3: Query(
        """CREATE TEMP TABLE vertex AS FROM (VALUES (1), (2), (3), (4)) t(vid);
        CREATE TEMP TABLE edge AS FROM (VALUES (1, 2), (2, 3)) t(vid1, vid2);""",
        "SELECT * FROM vertex V LEFT JOIN edge E ON V.vid IN (E.vid1, E.vid2)",
        ("vid",),
        [Decision("m", ("vid",), BOOL)],
        [clause(le(total(MEMBER, by=("vid1", "vid2")), 1), when=lambda r: r["vid1"] is not None)],
        maximize(total(MEMBER, per=("vid",))),
        distinct=True,
    ),
    4: Query(
        """CREATE TEMP TABLE item AS FROM (VALUES (1, 5, 10), (2, 8, 12), (3, 7, 9)) t(id, weight, profit);""",
        "SELECT * FROM item",
        ("id",),
        [Decision("quantity", var_type=REAL)],
        [*between(SHARE, 0, 1), clause(le(total(SHARE * Col("weight")), 15))],
        maximize(total(SHARE * Col("profit"))),
    ),
    5: Query(
        SUDOKU,
        """SELECT *, (col - 1) // 3 AS box_col, (lin - 1) // 3 AS box_lin
            FROM sudoku, generate_series(1, 9) AS g(candidate)""",
        (),
        [Decision("chosen", var_type=BOOL)],
        [
            clause(eq(CHOSEN, 1), when=lambda r: r["val"] == r["candidate"]),
            *(
                clause(eq(total(CHOSEN, by=key), 1))
                for key in (
                    ("id", "lin", "col"),
                    ("id", "lin", "candidate"),
                    ("id", "col", "candidate"),
                    ("id", "candidate", "box_col", "box_lin"),
                )
            ),
        ],
        None,
        read=_read_sudoku,
    ),
    6: Query(
        ORDERS,
        "SELECT * FROM lineitem",
        ("ok", "pk", "sk"),
        [Decision("q")],
        [*between(Q, 0, Col("quant")), clause(le(total(Q, by=("ok",)), 50))],
        maximize(total(Q)),
    ),
    7: Query(
        ORDERS,
        "SELECT * FROM lineitem",
        ("ok", "pk", "sk"),
        [Decision("keep", var_type=BOOL)],
        [clause(le(total(Col("quant") * KEEP, by=("ok",)), 50))],
        maximize(total(KEEP)),
    ),
    8: Query(
        ORDERS,
        "SELECT ok, pk, l.sk AS old_sk, p.sk AS new_sk, quant FROM lineitem l JOIN partsupp p USING (pk)",
        ("ok", "pk", "old_sk", "new_sk"),
        [Decision("pick", var_type=BOOL)],
        [
            clause(eq(total(PICK, by=("ok", "pk", "old_sk")), 1)),
            clause(le(total(PICK, by=("ok", "pk", "new_sk")), 1)),
            clause(le(total(PICK * Col("quant"), by=("ok", "new_sk")), 50)),
        ],
        maximize(total(PICK, when=lambda r: r["old_sk"] == r["new_sk"])),
    ),
    9: Query(
        """CREATE TEMP TABLE commodities AS FROM (VALUES (1, 'wheat'), (2, 'milk'), (3, 'beans')) t(cid, name);
        CREATE TEMP TABLE cnvalues AS FROM (VALUES (1, 1, 4), (1, 2, 1), (2, 1, 1), (2, 2, 5), (3, 1, 3), (3, 2, 2))
            t(cid, nid, value);
        CREATE TEMP TABLE allowance AS FROM (VALUES (1, 8), (2, 10)) t(nid, value);""",
        """SELECT c.cid, v.nid, v.value AS content, a.value AS needed
            FROM commodities c JOIN cnvalues v ON c.cid = v.cid JOIN allowance a ON v.nid = a.nid""",
        (),
        [Decision("exp_daily", ("cid",), REAL)],
        [clause(ge(DAILY, 0)), clause(ge(total(Col("content") * DAILY, by=("nid",)), Col("needed")))],
        minimize(total(DAILY, per=("cid",))),
        read=_read_diet,
    ),
}

COMPARISON = {
    f"DeciQL vs {name}/Example{n}": case
    for name, cases in (("DeQL", DEQL), ("SolveDB", SOLVEDB))
    for n, case in cases.items()
}

ALIAS = pytest.mark.xfail(strict=True, reason="BUG-59: a clause does not read an alias of the SELECT list")
BROKEN = {"DeciQL vs DeQL/Example9": ALIAS, "DeciQL vs SolveDB/Example8": ALIAS}


@pytest.mark.parametrize("path", [pytest.param(path, marks=BROKEN.get(path, ())) for path in COMPARISON])
def test_a_query_of_the_comparison(decidb_cli, oracle_solver, path):
    _judge(decidb_cli, oracle_solver, (CONCISENESS / path / "deciql").read_text(encoding="utf-8"), COMPARISON[path])


def test_every_query_of_the_comparison_has_a_case():
    assert {str(file.parent.relative_to(CONCISENESS)) for file in CONCISENESS.glob("*/*/deciql")} == set(COMPARISON)
