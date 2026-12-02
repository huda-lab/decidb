"""Diagnostics on real TPC-H data (sf=0.01) — richer than the constructed
2-tuple / range() cases in the other diagnostics suites.

Real joins produce *heterogeneous* per-row / per-group RHS, which is what makes
the interesting diagnostic branches fire naturally: only some rows escape
(row-scoped unbounded), only some `per` groups are infeasible (per-group loosen),
per-row data conflicts. These cases were surfaced by a Phase-0 exploration over
`decidb.db` (the TPC-H CLI fixture DB).

Data-dependent expectations (row counts, the failing-group set, the binding
literal) are **computed from the same database** rather than hard-coded, so the
assertions stay valid if the fixture data changes.

Seven branches are asserted directly (A row escape, C total escape, D per-group loosen,
F per-row conflict, D2 many failing groups, G deduplicated `drop` edit, and E —
scale-normalized slack weights (T1) loosen the tight budget instead of gutting the count
floor to a degenerate "require nothing").

Runs under both backends.
"""

import csv
import io
import re

import pytest

from suites.diagnose import relation as _diagnose_relation
from testkit.oracle.model import ObjSense, SolverStatus, VarType
from testkit.oracle.tolerance import SOLVER


_BACKENDS = ["decidb_cli_highs", "decidb_cli_gurobi"]


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _diagnose(cli, decide_sql, extra_pragmas=""):
    """`DIAGNOSE <query>` — the only thing that starts the engine — as CSV."""
    return _diagnose_relation.run(cli, decide_sql, pragmas=extra_pragmas, timeout=300)


#: The findings as the relation returns them, one dict per row.
_flat = _diagnose_relation.rows
#: The rows that name a clause or a decision.
_edits = _diagnose_relation.edits
#: How far a finding's repair loosens its clause, read from the repair text.
_amount = _diagnose_relation.amount


def _objective(flat):
    """The final row's objective: the optimum once every edit applies."""
    return float(_diagnose_relation.final(flat)["objective"])


def _csv_query(cli, sql):
    """Run a plain SQL query and return a list of dict rows (CSV mode)."""
    result = cli.execute_script(f".mode csv\n{sql};\n")
    return list(csv.DictReader(io.StringIO(result.stdout)))


def _scalar(cli, sql):
    """First column of the first row of `sql`, as a string."""
    rows = _csv_query(cli, sql)
    return next(iter(rows[0].values()))


# --------------------------------------------------------------------------- #
# solid branches — asserted directly
# --------------------------------------------------------------------------- #
class TestSolidBranches:
    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_A_unbounded_partial_row_escape_lists_its_rows(self, mode_cli):
        """Only l_shipmode='AIR' rows are uncapped -> they escape, and the finding lists
        exactly those rows, counted from 1 in the query's row order."""
        cli = mode_cli
        modes = _csv_query(cli, "SELECT row_number() OVER () AS i, l_shipmode FROM lineitem WHERE l_orderkey <= 300")
        air = ", ".join(r["i"] for r in modes if r["l_shipmode"] == "AIR")
        sql = (
            "SELECT l_orderkey, l_linenumber, buy FROM lineitem WHERE l_orderkey <= 300 "
            "DECIDE buy(REAL) SUCH THAT when l_shipmode <> 'AIR': buy <= 100 "
            "MAXIMIZE SUM(buy * l_extendedprice)"
        )
        flat = _flat(_diagnose(cli, sql))
        assert [(f["clause"], f["repair"], f["applies_to"]) for f in flat] == [("buy(REAL)", "buy <= <cap>", air)]

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_C_unbounded_total_escape_at_scale(self, mode_cli):
        """Every row uncapped -> collapses to the total-escape summary, legible
        at ~1000 rows."""
        cli = mode_cli
        n = _scalar(cli, "SELECT count(*) FROM lineitem WHERE l_orderkey <= 1000")
        sql = (
            "SELECT l_orderkey, l_linenumber, buy FROM lineitem WHERE l_orderkey <= 1000 "
            "DECIDE buy(REAL) SUCH THAT buy >= 0 MAXIMIZE SUM(buy * l_extendedprice)"
        )
        assert int(n) > 1000
        flat = _flat(_diagnose(cli, sql))
        # Every row escapes, so one finding applies to all of them.
        assert [(f["clause"], f["applies_to"]) for f in flat] == [("buy(REAL)", "all")]

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_D_per_group_query_folds_expanded_breaks_out(self, mode_cli, duckdb_conn, oracle_solver):
        """`per l_orderkey: sum(x) by (l_orderkey) >= 5`: exactly the orders with < 5 line
        items are infeasible. T3 query mode (default): the per clause is ONE SQL literal, so
        it folds to a single clause-level edit whose amount is the max shortfall across
        failing groups. Expanded mode breaks it out: one edit per failing order, applying
        to its key, amount = 5 - size."""
        cli = mode_cli
        # group_key -> line count, for the orders that cannot reach 5
        sizes = {
            r["l_orderkey"]: int(r["n"])
            for r in _csv_query(
                cli,
                "SELECT l_orderkey, count(*) AS n FROM lineitem WHERE l_orderkey <= 40 "
                "GROUP BY l_orderkey HAVING count(*) < 5",
            )
        }

        sql = (
            "SELECT l_orderkey, x FROM lineitem WHERE l_orderkey <= 40 "
            "DECIDE x(BOOL) SUCH THAT per l_orderkey: sum(x) by (l_orderkey) >= 5 MAXIMIZE SUM(x)"
        )

        # --- query mode: one folded clause edit, amount = worst shortfall ---
        (q_edit,) = _edits(_flat(_diagnose(cli, sql)))
        assert q_edit["clause"] == "per l_orderkey: sum(x) by (l_orderkey) >= 5"
        assert (q_edit["kind"], q_edit["applies_to"]) == ("change literal", "all")
        assert _amount(q_edit) == max(5 - s for s in sizes.values())

        # --- expanded mode: one edit per failing order ---
        e_result = _diagnose(
            cli,
            sql,
            extra_pragmas="PRAGMA diagnose_decide_infeasible_slack_scope='expanded';\n",
        )
        e = _flat(e_result)
        # The clause reads as written; the order it applies to is its own column.
        by_group = {f["applies_to"]: f for f in _edits(e)}
        assert set(by_group) == set(sizes)
        for gkey, size in sizes.items():
            edit = by_group[gkey]
            assert edit["clause"] == "per l_orderkey: sum(x) by (l_orderkey) >= 5"
            assert _amount(edit) == 5 - size
            assert edit["repair"] == (f"per l_orderkey: sum(x) by (l_orderkey) >= {size}")
        # The objective DIAGNOSE reaches is the optimum of the query with each group's floor as it repaired it.
        keys = [
            str(key)
            for (key,) in duckdb_conn.execute("SELECT l_orderkey FROM lineitem WHERE l_orderkey <= 40").fetchall()
        ]
        oracle_solver.create_model("per_group_floors_repaired")
        for i in range(len(keys)):
            oracle_solver.add_variable(f"x_{i}", VarType.BINARY)
        for key in dict.fromkeys(keys):
            edit = by_group.get(key)
            floor = 5.0 - (_amount(edit) if edit else 0.0)
            oracle_solver.add_constraint({f"x_{i}": 1.0 for i, k in enumerate(keys) if k == key}, ">=", floor)
        oracle_solver.set_objective({f"x_{i}": 1.0 for i in range(len(keys))}, ObjSense.MAXIMIZE)
        expected = oracle_solver.solve()
        assert expected.status == SolverStatus.OPTIMAL
        assert _objective(e) == pytest.approx(expected.objective_value, abs=SOLVER)

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_F_per_row_data_query_mode_virtual_offset(self, mode_cli):
        """T3 query mode (default): x BOOLEAN but x >= l_quantity is a per-row data RHS with
        no single literal to loosen -> ONE query offset `x >= l_quantity - delta`
        (delta = max overshoot), of kind `add offset`. The finding names the
        data-backed clause by its column name and carries the offset."""
        cli = mode_cli
        # A BOOLEAN can reach at most 1, so the tightest row (max l_quantity) needs a
        # -(max-1) offset. Take it from the data, not a hand-computed constant.
        expected_delta = _scalar(cli, "SELECT max(l_quantity) - 1 FROM lineitem WHERE l_orderkey <= 20")

        sql = (
            "SELECT l_orderkey, x FROM lineitem WHERE l_orderkey <= 20 "
            "DECIDE x(BOOL) SUCH THAT x >= l_quantity MAXIMIZE SUM(x)"
        )
        (edit,) = _edits(_flat(_diagnose(cli, sql)))
        assert (edit["clause"], edit["kind"], edit["applies_to"]) == ("x >= l_quantity", "add offset", "all")
        # the repair names the column and subtracts exactly that offset (>= loosens down)
        assert edit["repair"].startswith("x >= l_quantity - "), edit
        assert _amount(edit) == pytest.approx(float(expected_delta))

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_F_per_row_data_expanded_mode_row_profile(self, mode_cli):
        """T3 expanded mode: the same data RHS stays per-row, so every conflicting row is its
        own offset, applying to that row, rather than one folded offset — a debug view of
        which generated rows are tight."""
        cli = mode_cli
        sql = (
            "SELECT l_orderkey, x FROM lineitem WHERE l_orderkey <= 20 "
            "DECIDE x(BOOL) SUCH THAT x >= l_quantity MAXIMIZE SUM(x)"
        )
        result = _diagnose(
            cli,
            sql,
            extra_pragmas="PRAGMA diagnose_decide_infeasible_slack_scope='expanded';\n",
        )
        edits = _edits(_flat(result))
        assert edits and {r["kind"] for r in edits} == {"add offset"}, edits
        assert all(r["applies_to"].isdigit() for r in edits), edits

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_D2_many_groups_each_get_their_own_row(self, mode_cli):
        """In expanded mode, dozens of failing groups produce one row each. The pre-H
        stderr headline capped its group list at three and pointed elsewhere for the
        rest; a relation does not truncate, so the cap is gone and the user filters or
        aggregates the rows themselves. (Query mode folds to one clause, so the group
        list only arises in expanded mode.)"""
        cli = mode_cli
        sql = (
            "SELECT l_orderkey, x FROM lineitem WHERE l_orderkey <= 400 "
            "DECIDE x(BOOL) SUCH THAT per l_orderkey: sum(x) by (l_orderkey) >= 5 MAXIMIZE SUM(x)"
        )
        flat = _flat(
            _diagnose(
                cli,
                sql,
                extra_pragmas="PRAGMA diagnose_decide_infeasible_slack_scope='expanded';\n",
            )
        )
        # Every failing group gets its own row — a relation does not truncate, and the
        # user filters or aggregates it themselves.
        groups = {f["applies_to"] for f in _edits(flat)}
        assert len(groups) > 3, flat

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_G_drop_edit_is_deduplicated(self, mode_cli):
        """A single `x <> 1` clause over an order with several line items yields
        one `drop` edit, not one per row."""
        cli = mode_cli
        sql = (
            "SELECT l_orderkey, x FROM lineitem WHERE l_orderkey = 1 "
            "DECIDE x(BOOL) SUCH THAT x <> 0 AND x <> 1 MINIMIZE SUM(x)"
        )
        drops = [r for r in _flat(_diagnose(cli, sql)) if r["kind"] == "remove rule"]
        assert len(drops) == 1

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_E_loosen_should_not_be_degenerate(self, mode_cli, duckdb_conn, oracle_solver):
        """The tight constraint is the dollar budget; loosening the count floor to
        0 (select nothing, objective 0) is feasible but useless. Scale-normalized
        slack weights (T1) loosen the budget instead, and the achievable objective is
        the optimum of the query with the budget as repaired."""
        cli = mode_cli
        sql = (
            "SELECT l_orderkey, buy FROM lineitem WHERE l_orderkey <= 100 "
            "DECIDE buy(BOOL) "
            "SUCH THAT SUM(buy) >= 30 AND SUM(buy * l_extendedprice) <= 100 "
            "MAXIMIZE SUM(buy)"
        )
        result = _diagnose(cli, sql)
        edits = _edits(_flat(result))
        assert [(f["clause"], f["kind"]) for f in edits] == [("SUM(buy * l_extendedprice) <= 100", "change literal")]
        budget = re.fullmatch(r"SUM\(buy \* l_extendedprice\) <= (\S+)", edits[0]["repair"])
        assert budget, edits

        prices = [
            price
            for (price,) in duckdb_conn.execute(
                "SELECT CAST(l_extendedprice AS DOUBLE) FROM lineitem WHERE l_orderkey <= 100"
            ).fetchall()
        ]
        oracle_solver.create_model("budget_repaired")
        for i in range(len(prices)):
            oracle_solver.add_variable(f"buy_{i}", VarType.BINARY)
        oracle_solver.add_constraint({f"buy_{i}": 1.0 for i in range(len(prices))}, ">=", 30.0)
        oracle_solver.add_constraint({f"buy_{i}": p for i, p in enumerate(prices)}, "<=", float(budget.group(1)))
        oracle_solver.set_objective({f"buy_{i}": 1.0 for i in range(len(prices))}, ObjSense.MAXIMIZE)
        expected = oracle_solver.solve()
        assert expected.status == SolverStatus.OPTIMAL
        achieved = _objective(_flat(result))
        assert achieved == pytest.approx(expected.objective_value, abs=SOLVER)
