"""A diagnosis quotes the clause the user wrote, not the one canonicalization built.

Stage 04 puts decisions left and the bound right, and for most constraints that is
invisible: ``SUM(x) >= 100`` is already canonical, so re-rendering the canonical tree
reproduces what was typed. One shape does not survive it. When BOTH sides carry
decisions the canonicalizer has to merge them, and

    ship BETWEEN 0 AND capacity * open        (the paper's Figure 1, line 7)

becomes ``ship - capacity * open <= 0`` — a clause the query does not contain, with a
literal bound that is not in it either. Diagnosis then reported that form and offered
``ship - capacity * open <= 25``: an edit with nothing to apply it to.

The written spelling is captured before canonicalization and quoted instead. The offset
is valid against either form — moving a term across a comparison does not change what
adding a constant to the bound means — so the repair reads ``ship <= capacity * open +
25`` off machinery that already existed for column bounds.

It stays narrow on purpose. When only one side carries decisions the rewrite is a clean
move and the leftover bound folds into something *better* than what was written
(``(SELECT 7) >= x + 2`` becomes ``x <= 5``, an opaque subquery turned into an editable
number). Quoting the written form there would be a regression, so it does not.
"""

import pytest

from suites.diagnose import relation as _diagnose_relation
from suites.diagnose.elastic import DATA, Elastic, data, edit
from testkit.oracle.language import GLOBAL, PER_ROW, AnrModel, Col, Decision, Objective, Var, clause, ge, le, reduce
from testkit.oracle.model import ObjSense, SolverStatus, VarType

_DEPOTS = "(VALUES ('D1', 12000), ('D2', 8000)) D(depotID, opening_cost)"
_ROUTES = "(VALUES ('T1','D1',500), ('T2','D1',350), ('T3','D2',300)) T(routeID, depotID, capacity)"
# The same routes with a floor read from data. A literal floor would take the repair ahead of a bound over `capacity`,
# so a test of how that bound's repair reads needs a floor in the same tier.
_ROUTES_WITH_NEED = (
    "(VALUES ('T1','D1',500,5000), ('T2','D1',350,5000), ('T3','D2',300,5000)) T(routeID, depotID, capacity, need)"
)


def _diagnostics(cli, sql):
    """Run `DIAGNOSE <sql>`. Returns {clause: {attribute: value}}, the raw output and the findings."""
    result = _diagnose_relation.run(cli, sql)
    rows = _diagnose_relation.rows(result)
    out = {r["clause"]: r for r in rows}
    return out, result.stdout + result.stderr, rows


_SHIP, _OPEN, _X, _O = Var("ship"), Var("open"), Var("x"), Var("o")


def _routes(rows, floor):
    """`ship BETWEEN 0 AND capacity * open AND <floor>` over route rows, `ship` per route and `open` per depot: the
    elastic program. The written floor 0 makes `ship` signed (D41); the upper end reads data."""
    model = AnrModel(
        rows,
        [
            Decision("ship", key=("routeID",), lb=float("-inf")),
            Decision("open", key=("depotID",), var_type=VarType.BINARY),
        ],
    )
    between = edit(
        "ship BETWEEN 0 AND capacity * open",
        lambda s: clause(ge(_SHIP, 0 - s)),
        (DATA, lambda s: clause(le(_SHIP, Col("capacity") * _OPEN + s))),
    )
    return Elastic(model, [between, *floor])


def _mixed(rows, knobs, scope="query"):
    """`_MIXED` over `rows`: an INT `x` (default floor 0) and a BOOL `o` per row."""
    model = AnrModel(rows, [Decision("x"), Decision("o", var_type=VarType.BINARY)])
    return Elastic(model, knobs, scope=scope)


def test_decision_bearing_bound_is_quoted_as_written(decidb_cli, oracle_solver):
    """Figure 1's line 7. The clause and its repair both name what the user typed."""
    sql = f"""
        SELECT routeID, ship, open
        FROM {_DEPOTS} JOIN {_ROUTES_WITH_NEED} USING (depotID)
        DECIDE per T: ship(INT), per D: open(BOOL)
        SUCH THAT ship BETWEEN 0 AND capacity * open AND SUM(ship) >= need
        MINIMIZE SUM(ship)
    """
    attrs, message, findings = _diagnostics(decidb_cli, sql)
    # The clause is the BETWEEN the user wrote, not either half of it.
    assert "ship BETWEEN 0 AND capacity * open" in message, message
    # The algebra stage 04 produced must not reach the user at all.
    assert "ship - capacity * open" not in message, message

    routes = [
        {"routeID": r, "depotID": d, "capacity": c, "need": 5000}
        for r, d, c in (("T1", "D1", 500), ("T2", "D1", 350), ("T3", "D2", 300))
    ]
    need = data("SUM(ship) >= need", lambda s: clause(ge(reduce("sum", _SHIP), Col("need") - s)))
    _routes(routes, [need]).judge(oracle_solver, sql, findings)
    # A bound with no number in the query to retype takes an offset, not a new literal.
    assert attrs["ship BETWEEN 0 AND capacity * open"]["kind"] == "add offset", attrs


def test_written_form_is_used_for_a_plain_comparison_too(decidb_cli):
    """Not BETWEEN-specific — the trigger is a decision in the bound."""
    _, message, _ = _diagnostics(
        decidb_cli,
        f"""
        SELECT routeID, ship, open
        FROM {_DEPOTS} JOIN {_ROUTES_WITH_NEED} USING (depotID)
        DECIDE per T: ship(INT), per D: open(BOOL)
        SUCH THAT ship >= 0 AND ship <= capacity * open AND SUM(ship) >= need
        MINIMIZE SUM(ship)
    """,
    )
    assert "ship <= capacity * open" in message, message
    assert "ship - capacity * open" not in message, message


def test_a_data_only_bound_is_untouched(decidb_cli, oracle_solver):
    """Nothing moved, so there is no written form to prefer — and none is invented."""
    sql = f"""
        SELECT routeID, ship FROM {_ROUTES}
        DECIDE per T: ship(INT)
        SUCH THAT ship BETWEEN 0 AND capacity AND SUM(ship) >= 9000
        MINIMIZE SUM(ship)
    """
    _, message, findings = _diagnostics(decidb_cli, sql)
    assert "SUM(ship) >= 9000" in message, message
    model = AnrModel(
        [{"routeID": r, "capacity": c} for r, c in (("T1", 500), ("T2", 350), ("T3", 300))],
        [Decision("ship", key=("routeID",), lb=float("-inf"))],
    )
    knobs = [
        edit(
            "ship BETWEEN 0 AND capacity",
            lambda s: clause(ge(_SHIP, 0 - s)),
            (DATA, lambda s: clause(le(_SHIP, Col("capacity") + s))),
        ),
        edit("SUM(ship) >= 9000", lambda s: clause(ge(reduce("sum", _SHIP), 9000 - s), per=GLOBAL)),
    ]
    Elastic(model, knobs).judge(oracle_solver, sql, findings)


def test_explain_leads_with_the_written_clause(decidb_cli):
    """EXPLAIN reads the same registry, so the written clause is what it leads with.

    A plan shows the layers a clause passed through, so unlike a diagnosis it does not
    suppress the canonical algebra — it subordinates it. ``ship BETWEEN 0 AND capacity *
    open`` is the clause; its two halves, ``ship >= 0`` and ``ship - capacity * open <= 0``,
    are indented ``≡`` continuations of it. What must never happen is the algebra standing
    alone as though the user wrote it.
    """
    plan = decidb_cli.execute_raw(
        f"""
        EXPLAIN SELECT routeID, ship, open
        FROM {_DEPOTS} JOIN {_ROUTES} USING (depotID)
        DECIDE per T: ship(INT), per D: open(BOOL)
        SUCH THAT ship BETWEEN 0 AND capacity * open
        MINIMIZE SUM(ship)
    """
    ).stdout
    # The box wraps mid-token at a fixed column, so no assertion may depend on where
    # the line breaks fall: drop the box's own edges and the whitespace.
    packed = "".join(plan.replace("│", "").split())
    assert "shipBETWEEN0ANDcapacity*open" in packed, plan
    # The algebra appears, but only ever under the canonical marker.
    assert "ship-capacity*open" in packed, plan
    assert "≡ship-capacity*open" in packed, plan
    # Both halves are listed under the clause, in written order.
    assert packed.index("≡ship>=0") < packed.index("≡ship-capacity*open"), plan
    assert packed.count("ship-capacity*open") == packed.count("≡ship-capacity*open"), plan


# The repair tier follows the right side as written (ReadsRowData), whatever canonicalization leaves of it.
_ONE_ROW = "(VALUES (1, 60)) t(id, cap)"
_MIXED = "SELECT id, x, o FROM {} DECIDE x(INT), o(BOOL) SUCH THAT {} MINIMIZE SUM(x)"


@pytest.mark.parametrize(
    "bound",
    [
        pytest.param("cap * o", id="column"),
        pytest.param("(SELECT MAX(r.v) FROM (VALUES (1, 60)) r(i, v) WHERE r.i = t.id) * o", id="correlated_subquery"),
    ],
)
def test_a_written_bound_that_reads_data_repairs_after_a_literal(decidb_cli, oracle_solver, bound):
    """A bound with data in it gives way to the literal floor, with or without a decision in it. Both bounds read
    60 at the one row."""
    sql = _MIXED.format(_ONE_ROW, f"x <= {bound} AND SUM(x) >= 100")
    attrs, _, findings = _diagnostics(decidb_cli, sql)
    knobs = [
        data(f"x <= {bound}", lambda s: clause(le(_X, Col("cap") * _O + s))),
        edit("SUM(x) >= 100", lambda s: clause(ge(reduce("sum", _X), 100 - s), per=GLOBAL)),
    ]
    _mixed([{"id": 1, "cap": 60}], knobs).judge(oracle_solver, sql, findings)
    assert attrs["SUM(x) >= 100"]["kind"] == "change literal", attrs


@pytest.mark.parametrize(
    "written, left, bound",
    [
        pytest.param("2 * x <= 60 * o", lambda: 2 * _X, lambda: 60 * _O, id="constant_and_decision"),
        pytest.param("2 * x <= (SELECT 60) * o", lambda: 2 * _X, lambda: 60 * _O, id="uncorrelated_subquery"),
        pytest.param(
            "2 * x - cap * o <= 0", lambda: 2 * _X - Col("cap") * _O, lambda: 0, id="data_on_the_written_left"
        ),
    ],
)
def test_a_written_bound_with_no_data_repairs_before_a_data_floor(decidb_cli, oracle_solver, written, left, bound):
    """The factor 2 makes this clause's slack cost twice the floor's, so only the tier can send the repair here. The
    written right side reads no data, so the clause is editable (done.md, "Slack-scope policy")."""
    sql = _MIXED.format(_ONE_ROW, f"{written} AND SUM(x) >= cap + 40")
    _, _, findings = _diagnostics(decidb_cli, sql)
    knobs = [
        edit(written, lambda s: clause(le(left(), bound() + s))),
        data("SUM(x) >= cap + 40", lambda s: clause(ge(reduce("sum", _X), Col("cap") + 40 - s))),
    ]
    _mixed([{"id": 1, "cap": 60}], knobs).judge(oracle_solver, sql, findings)


@pytest.mark.smoke
def test_a_data_bound_with_a_decision_reports_per_row_when_expanded(decidb_cli, oracle_solver):
    """A data bound is a profile over its rows, as `x <= cap` is, not one knob the rows share.

    The factor 2 makes the floor's slack cost twice the bound's, so the repair lands on the bound.
    """
    routes = "(VALUES (1, 60, 500), (2, 10, 500)) t(id, cap, need)"
    sql = _MIXED.format(routes, "x <= cap * o AND SUM(2 * x) >= need")
    result = _diagnose_relation.run(decidb_cli, sql, scope="expanded")
    knobs = [
        data("x <= cap * o", lambda s: clause(le(_X, Col("cap") * _O + s)), key=PER_ROW),
        data("SUM(2 * x) >= need", lambda s: clause(ge(reduce("sum", 2 * _X), Col("need") - s)), key=PER_ROW),
    ]
    program = _mixed([{"id": 1, "cap": 60, "need": 500}, {"id": 2, "cap": 10, "need": 500}], knobs, "expanded")
    program.judge(oracle_solver, sql, _diagnose_relation.rows(result))
    rows = [r for r in _diagnose_relation.rows(result) if r["clause"] == "x <= cap * o"]
    assert rows, result.stdout + result.stderr
    assert {r["kind"] for r in rows} == {"add offset"}, rows
    assert all(r["applies_to"].isdigit() for r in rows), rows


@pytest.mark.smoke
def test_paper_figure_3_keeps_its_repair(decidb_cli, oracle_solver):
    """Capacity and demand both read data, so the tier ties and the least data offset is the repair. This is the
    revised paper's Figure 7, and it reads as printed: one offset that applies to all, then the objective the repaired
    query reaches, which is the oracle's optimum of that query."""
    sql = """
        SELECT routeID, depotID, regionID, open, ship
        DECIDE per depotID: open(BOOL), per routeID: ship(INT)
        FROM (VALUES ('D1', 800, 12000), ('D2', 500, 8000)) Depots(depotID, stock, opening_cost)
        JOIN (VALUES ('T1', 'D1', 'R1', 500, 4), ('T2', 'D1', 'R2', 250, 6), ('T3', 'D2', 'R2', 300, 3))
            Routes(routeID, depotID, regionID, capacity, unit_cost) USING (depotID)
        JOIN (VALUES ('R1', 450, 'critical'), ('R2', 600, 'critical')) Regions(regionID, demand, priority)
            USING (regionID)
        SUCH THAT ship BETWEEN 0 AND capacity * open
            AND per depotID: sum(ship) by (depotID) <= stock
            AND when priority = 'critical' per regionID: sum(ship) by (regionID) >= demand
        MINIMIZE sum(unit_cost * ship) + sum(per depotID: opening_cost * open)
    """
    attrs, _, findings = _diagnostics(decidb_cli, sql)
    routes = [
        {
            "routeID": r,
            "depotID": d,
            "regionID": g,
            "capacity": c,
            "stock": stock,
            "demand": demand,
            "priority": "critical",
        }
        for r, d, g, c, stock, demand in (
            ("T1", "D1", "R1", 500, 800, 450),
            ("T2", "D1", "R2", 250, 800, 600),
            ("T3", "D2", "R2", 300, 500, 600),
        )
    ]
    by_depot, by_region = ("depotID",), ("regionID",)
    floors = [
        data(
            "per depotID: sum(ship) by (depotID) <= stock",
            lambda s: clause(le(reduce("sum", _SHIP, by=by_depot), Col("stock") + s), per=by_depot),
        ),
        data(
            "when priority = 'critical' per regionID: sum(ship) by (regionID) >= demand",
            lambda s: clause(
                ge(reduce("sum", _SHIP, by=by_region), Col("demand") - s),
                when=lambda row: row["priority"] == "critical",
                per=by_region,
            ),
        ),
    ]
    _routes(routes, floors).judge(oracle_solver, sql, findings)
    between = "ship BETWEEN 0 AND capacity * open"
    assert [tuple(r.values())[:5] for r in findings] == [
        ("infeasible", between, f"{between} + 25", "add offset", "all"),
        ("infeasible", "NULL", "NULL", "NULL", "NULL"),
    ], findings
    assert findings[0]["objective"] == "NULL", findings
    costs = {"T1": 4, "T2": 6, "T3": 3}
    model = AnrModel(
        [
            {**route, "unit_cost": costs[route["routeID"]], "opening_cost": 12000 if route["depotID"] == "D1" else 8000}
            for route in routes
        ],
        [
            Decision("ship", key=("routeID",), lb=float("-inf")),
            Decision("open", key=("depotID",), var_type=VarType.BINARY),
        ],
    )
    repaired = [
        clause(ge(_SHIP, 0)),
        clause(le(_SHIP, Col("capacity") * _OPEN + 25)),
        *(floor.parts[0](0.0) for floor in floors),
    ]
    cost = reduce("sum", Col("unit_cost") * _SHIP) + reduce("sum", Col("opening_cost") * _OPEN, per=by_depot)
    expected = model.solve(oracle_solver, repaired, Objective(ObjSense.MINIMIZE, cost))
    assert expected.status == SolverStatus.OPTIMAL, expected
    # The figure prints 24425: the oracle's optimum of the repaired query is that number, and DeciDB's is the oracle's.
    assert expected.objective == pytest.approx(24425), expected.objective
    assert float(findings[1]["objective"]) == pytest.approx(expected.objective), (findings, expected.objective)
