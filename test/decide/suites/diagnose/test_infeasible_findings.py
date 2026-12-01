"""The shared diagnostic reporting surface: the relation `DIAGNOSE <query>` returns.

`DIAGNOSE` is the only thing that starts the diagnostics engine. It runs the query and
returns its findings directly, one row per finding:

    state | clause | suggested_change | amount | total | scope | edit_source | group | row

A feasible query returns one row saying so; an infeasible or unbounded one returns the
findings and does NOT raise. The same query without the prefix reports its state and
stops.

These tests read the relation as CSV so its rows parse unambiguously, and most of them
read it through `_rows`, which re-expresses each finding as the (subject, attribute,
value) facts it carries — they are about *what* the engine finds, not about the column
layout. The layout itself is asserted directly in `TestDiagnoseRelationShape`. Runs under
both backends.
"""

import csv
import io
import itertools
import re

import pytest

from testkit.judge.answer import judge_language
from testkit.oracle.language import (
    GLOBAL,
    PER_ROW,
    Abs,
    AnrModel,
    Col,
    Decision,
    Objective,
    Solution,
    Var,
    clause,
    eq,
    ge,
    gt,
    le,
    lt,
    ne,
    reduce,
)
from testkit.oracle.model import ObjSense, SolverStatus, VarType
from suites.diagnose import relation as _diagnose_relation
from suites.diagnose.elastic import DATA, Elastic, Rows, data, drop, edit
from testkit.judge.invariants import assert_backends_agree
from testkit.harness.config import Mode, Native
from testkit.oracle.tolerance import SOLVER
from testkit.judge.errors import INFEASIBLE, UNBOUNDED, assert_error_text


_BACKENDS = ["decidb_cli_highs", "decidb_cli_gurobi"]

_UNBOUNDED_SQL = "SELECT id, x FROM (VALUES (1), (2)) t(id) " "DECIDE x(REAL) SUCH THAT x >= 0 MAXIMIZE SUM(x)"

_EXPECTED_SCHEMA = [
    "state",
    "clause",
    "suggested_change",
    "amount",
    "total",
    "scope",
    "edit_source",
    "group",
    "row",
]


#: Run `DIAGNOSE <decide_sql>` on one stdin session and return the result.
_diagnose = _diagnose_relation.run


#: The findings, expressed as long-form (subject, attribute, value) facts.
_rows = _diagnose_relation.eav_rows
#: The findings as the relation actually returns them, one dict per row.
_flat = _diagnose_relation.rows


def _errors(result):
    """stderr lines that are real errors — DIAGNOSE reports findings, it does not raise."""
    return [line for line in result.stderr.strip().splitlines() if line and not line.startswith("Warning:")]


def _attrs(rows, subject_kind, subject):
    return {r["attribute"]: r["value"] for r in rows if r["subject_kind"] == subject_kind and r["subject"] == subject}


def _enumerated_optimum(domains, holds, value, maximize):
    """Oracle for the achievable objective of a repaired query small enough to enumerate: the best `value` over every
    assignment of `domains` (a name to its range) that `holds`."""
    names = list(domains)
    points = [dict(zip(names, point)) for point in itertools.product(*domains.values())]
    values = [value(a) for a in points if holds(a)]
    return max(values) if maximize else min(values)


def _repaired(written, edits):
    """The clauses of `written` with the reported `edits` applied, as statements for an oracle. `written` maps each
    clause's text to its statement as a function of how far the clause is loosened: a dropped clause leaves, and a
    loosened one moves outward by the edit's amount. Subjects echo function names in lower case (D32)."""
    key = lambda text: re.sub(r"\s", "", text.lower())
    by_subject = {key(e["subject"]): e for e in edits}
    assert len(by_subject) == len(edits), edits
    assert set(by_subject) <= {key(text) for text in written}, (edits, list(written))
    statements = []
    for text, state in written.items():
        edit = by_subject.get(key(text), {"edit_kind": "loosen", "amount": 0.0})
        if edit["edit_kind"] != "drop":
            statements.append(state(float(edit["amount"])))
    return statements


def _assert_is_optimum(value, expected):
    """`value` is `expected`'s optimum, the oracle's for the repaired model, which must be feasible."""
    assert expected.status == SolverStatus.OPTIMAL, expected
    assert float(value) == pytest.approx(expected.objective, abs=SOLVER * max(1.0, abs(expected.objective)))


def _assert_repair_reaches(cli, fixed_sql, reported, expected, reached, **execute):
    """The repair's claims against `expected`, the oracle's optimum of the repaired model: the reported achievable
    objective is that optimum, and so is what the edited query reaches when solved (`reached` reads it off its rows)."""
    _assert_is_optimum(reported, expected)
    rows, columns = cli.execute(fixed_sql, **execute)
    _assert_is_optimum(reached([dict(zip(columns, row)) for row in rows]), expected)


def _contrib(answer):
    """The total of the `contrib` column: the objective of a query that projects its objective's terms."""
    return sum(row["contrib"] for row in answer)


def _per_group_max_oracle(text, weight):
    """`SELECT g, x FROM (VALUES (0,1),(0,2),(1,3),(1,4)) t(g,c) DECIDE x(REAL) SUCH THAT x >= 0 AND x <= 9 AND <text>
    MAXIMIZE SUM(x)`, where `text` is `per g: max(x * <weight> + c) by (g) >= 25`, for the language oracle: its model,
    its clauses as written, and its objective."""
    x = Var("x")
    model = AnrModel(
        [{"g": g, "c": c} for g, c in ((0, 1), (0, 2), (1, 3), (1, 4))],
        [Decision("x", var_type=VarType.CONTINUOUS, lb=float("-inf"))],
    )
    written = {
        "x >= 0": lambda d: clause(ge(x, 0 - d)),
        "x <= 9": lambda d: clause(le(x, 9 + d)),
        text: lambda d: clause(ge(reduce("max", x * weight + Col("c"), by=("g",)), 25 - d), per=("g",)),
    }
    return model, written, Objective(ObjSense.MAXIMIZE, reduce("sum", x))


def _per_group_floor(groups, floor, scope="query", name="x"):
    """`DECIDE <name>(BOOL) SUCH THAT per grp: sum(<name>) by (grp) >= <floor>` over one row per entry of `groups`,
    its `grp`: the elastic program."""
    x = Var(name)
    model = AnrModel([{"id": i, "grp": g} for i, g in enumerate(groups, 1)], [Decision(name, var_type=VarType.BINARY)])
    text = f"per grp: sum({name}) by (grp) >= {floor}"
    knob = edit(
        text,
        lambda s: clause(ge(reduce("sum", x, by=("grp",)), floor - s), per=("grp",)),
        key=("grp",),
        label=lambda row: f"grp = '{row['grp']}'",
    )
    return Elastic(model, [knob], scope=scope)


def _sum_floor(n, floor):
    """`DECIDE x(BOOL) SUCH THAT SUM(x) >= <floor>` over `n` rows: the elastic program. A BOOLEAN's 0/1 domain is
    rigid, so it is no clause of the model."""
    x = Var("x")
    model = AnrModel([{"id": i} for i in range(1, n + 1)], [Decision("x", var_type=VarType.BINARY)])
    return Elastic(model, [edit(f"SUM(x) >= {floor}", lambda s: clause(ge(reduce("sum", x), floor - s), per=GLOBAL))])


def _cap_over_data_floor(text, cap, lo):
    """`DECIDE x(REAL) SUCH THAT <text> AND x >= lo` over one row, `<text>` a cap `x <= <cap>` as DIAGNOSE quotes it:
    the elastic program."""
    x = Var("x")
    model = AnrModel([{"id": 1, "lo": lo}], [Decision("x", var_type=VarType.CONTINUOUS)])
    knobs = [edit(text, lambda s: clause(le(x, cap + s))), data("x >= lo", lambda s: clause(ge(x, Col("lo") - s)))]
    return Elastic(model, knobs)


def _floor_over_data_cap(text, caps, cap):
    """`DECIDE x(REAL) SUCH THAT <text> AND x >= 100` over one row per entry of `caps`, its `lo`, `<text>` the data
    cap `x <= <cap>`: the elastic program. The floor is written, so it is editable and replaces the default one (D41).
    """
    x = Var("x")
    model = AnrModel(
        [{"id": i, "lo": c} for i, c in enumerate(caps, 1)],
        [Decision("x", var_type=VarType.CONTINUOUS, lb=float("-inf"))],
    )
    knobs = [data(text, lambda s: clause(le(x, cap + s))), edit("x >= 100", lambda s: clause(ge(x, 100 - s)))]
    return Elastic(model, knobs)


def _member(name, values, n=1):
    """`<name> IN (<values>)` over `n` rows, as recorder statements: per row one indicator per value, exactly one of
    them on, and the decision their weighted sum. A drop-only part, so it takes no slack."""
    flags = [[f"__in_{name}_{i}_{value}" for value in values] for i in range(n)]
    return Rows(
        lambda column, slack: [("add_variable", flag, VarType.BINARY) for row in flags for flag in row]
        + [
            statement
            for i, row in enumerate(flags)
            for statement in (
                ("add_constraint", {column(name, i): 1.0, **{f: -float(v) for f, v in zip(row, values)}}, "=", 0.0),
                ("add_constraint", {f: 1.0 for f in row}, "=", 1.0),
            )
        ]
    )


def _shipping(group, floor, cap, avail, n):
    """`ship BETWEEN <floor> AND avail AND SUM(ship) BY (p) <= <cap>` over `n` rows, `p` = i // `group` and `avail` =
    `avail(i)`: the elastic program. The floor is written, so `ship` is signed (D41); the upper end reads data."""
    ship = Var("ship")
    model = AnrModel(
        [{"p": i // group, "avail": avail(i)} for i in range(n)],
        [Decision("ship", var_type=VarType.CONTINUOUS, lb=float("-inf"))],
    )
    knobs = [
        edit(
            f"ship BETWEEN {floor} AND avail",
            lambda s: clause(ge(ship, floor - s)),
            (DATA, lambda s: clause(le(ship, Col("avail") + s))),
        ),
        edit(f"SUM(ship) BY (p) <= {cap}", lambda s: clause(le(reduce("sum", ship, by=("p",)), cap + s), per=("p",))),
    ]
    return Elastic(model, knobs)


def _not_equal_pair_drops(names):
    """`DECIDE <name>(BOOL), ... SUCH THAT <name> <> 0 AND <name> <> 1 AND ...` over one row: the elastic program."""
    model = AnrModel([{"id": 1}], [Decision(n, var_type=VarType.BINARY) for n in names])
    knobs = [drop(f"{n} <> {v}", lambda s, n=n, v=v: clause(ne(Var(n), v))) for n in names for v in (0, 1)]
    return Elastic(model, knobs)


def _clause_edits(rows):
    """Group the EAV clause rows into one dict per edit. Each edit's rows are emitted as
    a contiguous run starting at `edit_kind`, so a new `edit_kind` row opens a new edit.
    Lets two `per`-group edits that share the same folded `subject` be told apart by their
    separate `group` attribute."""
    edits = []
    cur = None
    for r in rows:
        if r["subject_kind"] != "clause":
            continue
        if r["attribute"] == "edit_kind":
            cur = {"subject": r["subject"], "edit_kind": r["value"]}
            edits.append(cur)
        elif cur is not None:
            cur[r["attribute"]] = r["value"]
    return edits


def _edited_sql(sql, rows):
    """`sql` with the reported edits pasted in: a loosened clause replaced by its suggested change, a dropped one
    removed. The echo spells function names in lower case (D32); SQL reads them in any case."""
    edits = _clause_edits(rows)
    assert edits, f"diagnosis reported no edit:\n{rows}"
    for edit in edits:
        text = edit["subject"]
        if edit["edit_kind"] == "drop":
            found = re.search(re.escape(text) + " AND ", sql, re.IGNORECASE) or re.search(
                " AND " + re.escape(text), sql, re.IGNORECASE
            )
            assert found, f"cannot locate dropped clause {text!r} in:\n{sql}"
            sql = sql[: found.start()] + sql[found.end() :]
        else:
            found = re.search(re.escape(text), sql, re.IGNORECASE)
            assert found, f"cannot locate {text!r} in:\n{sql}"
            sql = sql[: found.start()] + edit["suggested_change"] + sql[found.end() :]
    return sql


class TestDiagnoseRelationShape:
    """The relation itself: its columns, its types, and the fact that it composes."""

    @pytest.mark.smoke
    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_relation_has_fixed_schema(self, mode_cli):
        cli = mode_cli
        desc_rows, _ = cli.execute(f"DESCRIBE SELECT * FROM (DIAGNOSE {_UNBOUNDED_SQL})")
        names = [str(r[0]).lower() for r in desc_rows]
        assert names == _EXPECTED_SCHEMA
        types = [str(r[1]).upper() for r in desc_rows]
        # Real types, not the all-VARCHAR EAV shape this replaced: `amount` is a
        # number you can compare against, `total` and `row` integer identities/counts.
        assert types[3] == "DOUBLE"
        assert types[4] == "BIGINT"
        assert types[8] == "BIGINT"

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_unbounded_names_the_runaway_and_does_not_raise(self, mode_cli):
        cli = mode_cli
        result = _diagnose(cli, _UNBOUNDED_SQL)

        # DIAGNOSE reports on the run; the failure is the answer, not an error.
        assert not _errors(result), result.stderr
        flat = _flat(result)
        assert len(flat) == 1
        assert flat[0]["state"] == "unbounded"
        assert flat[0]["clause"] == "x"
        assert flat[0]["suggested_change"] == "x <= <cap>"
        assert flat[0]["edit_source"] == "runaway_+inf"
        # Both instances of x escape, so the count covers the whole variable and no
        # categorical slice is named.
        assert float(flat[0]["amount"]) == 2
        assert int(flat[0]["total"]) == 2
        assert flat[0]["scope"] == "row"
        assert flat[0]["group"] in ("", "NULL")

    @pytest.mark.smoke
    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_a_feasible_query_returns_one_row_saying_so(self, mode_cli):
        """No separate output path for a query that worked: one row, state = feasible."""
        cli = mode_cli
        bounded_sql = (
            "SELECT id, x FROM (VALUES (1), (2)) t(id) " "DECIDE x(REAL) SUCH THAT x >= 0 AND x <= 5 MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, bounded_sql)
        assert not _errors(result), result.stderr
        flat = _flat(result)
        assert len(flat) == 1
        assert flat[0]["state"] == "feasible"
        assert all(flat[0][c] in ("", "NULL") for c in _EXPECTED_SCHEMA[1:])

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_the_relation_composes(self, mode_cli):
        """It is a relation, not a printed report: it can be selected from and filtered."""
        cli = mode_cli
        sql = "SELECT x FROM (VALUES (1)) t(id) " "DECIDE x(REAL) SUCH THAT x <= 5 AND 2 * x >= 30 MAXIMIZE SUM(x)"
        result = cli.execute_script(
            ".mode csv\n" f"SELECT clause, amount FROM (DIAGNOSE {sql}) " "WHERE clause IS NOT NULL AND amount > 1;\n"
        )
        rows = list(csv.DictReader(io.StringIO(result.stdout)))
        assert rows == [{"clause": "x <= 5", "amount": "10.0"}], result.stdout

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_a_bare_failure_reports_its_state_and_stops(self, mode_cli):
        """Without the prefix: the state. No clause name, no
        repair, no second statement to run — naming the clause IS the elastic solve."""
        cli = mode_cli
        result = cli.execute_script(f".mode csv\n{_UNBOUNDED_SQL};\n")
        err = result.stderr.lower()
        assert re.search(UNBOUNDED, result.stderr)
        # None of the diagnosis's own vocabulary leaks into the bare error.
        assert "x <=" not in err
        assert "decide_diagnostics" not in err

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_diagnosis_does_not_outlive_its_statement(self, mode_cli):
        """The findings cross from the DECIDE operator to the DIAGNOSE operator inside
        one statement and no further: a later DIAGNOSE reports its own run, never the
        previous one's."""
        cli = mode_cli
        bounded_sql = (
            "SELECT id, x FROM (VALUES (1), (2)) t(id) " "DECIDE x(REAL) SUCH THAT x >= 0 AND x <= 5 MAXIMIZE SUM(x)"
        )
        result = cli.execute_script(".mode csv\n" f"DIAGNOSE {_UNBOUNDED_SQL};\n" f"DIAGNOSE {bounded_sql};\n")
        # Two relations back to back: the unbounded one, then a clean `feasible`.
        assert "unbounded" in result.stdout
        assert "feasible" in result.stdout

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_diagnose_needs_a_decide_clause(self, mode_cli):
        cli = mode_cli
        result = cli.execute_script(".mode csv\nDIAGNOSE SELECT 1 AS a;\n")
        assert_error_text(result.stderr, kind="Binder Error", at="SELECT 1")

    @pytest.mark.smoke
    @pytest.mark.parametrize(
        "cli_fixture, mode_cli", [(fixture, fixture) for fixture in _BACKENDS], ids=_BACKENDS, indirect=["mode_cli"]
    )
    def test_qp_unbounded_says_why_it_cannot_name_a_variable(self, cli_fixture, mode_cli):
        """A5/C8: an unbounded solve that names no variable must not report a
        content-free row. The runaway sits inside the square, which holds it still, so
        no ray is found and the diagnosis says plainly that it is unavailable and why
        (Gurobi reaches UNBOUNDED here; HiGHS
        rejects the non-convex QP in pre-solve)."""
        cli = mode_cli
        qp_sql = (
            "SELECT id, x FROM (VALUES (1), (2)) t(id) " "DECIDE x(REAL) SUCH THAT x >= 0 MAXIMIZE SUM(POWER(x, 2))"
        )
        result = _diagnose(cli, qp_sql)
        if "gurobi" in cli_fixture:
            flat = _flat(result)
            assert len(flat) == 1
            assert flat[0]["state"] == "unbounded"
            assert flat[0]["edit_source"] == "undiagnosed"
            assert "non-linear" in flat[0]["suggested_change"]
            assert flat[0]["clause"] in ("", "NULL")
        else:
            # HiGHS refuses the model class outright, before any solve.
            assert _errors(result)


class TestDiagnosticsRelation:
    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_contradictory_absorbed_bounds_are_diagnosed(self, mode_cli, oracle_solver):
        """Bug 1: two contradictory USER bounds both folded into the column box
        (`x >= 5 AND x <= 1`) invert it (col_lower > col_upper). The build no longer
        throws under diagnosis; the elastic engine resets the box to the intrinsic
        domain, re-emits both bounds as slackable rows, and reports a least-change
        loosen. Neither bound conflicts with the type domain (both >= 0), so this is a
        user-vs-user conflict, not the Part C static error. The written floor 5 replaces
        the default one (D41), so it is editable."""
        cli = mode_cli
        sql = "SELECT id, x FROM (VALUES (1), (2)) t(id) " "DECIDE x(REAL) SUCH THAT x >= 5 AND x <= 1 MAXIMIZE SUM(x)"
        result = _diagnose(cli, sql)
        assert not _errors(result), result.stderr
        x = Var("x")
        model = AnrModel([{"id": 1}, {"id": 2}], [Decision("x", var_type=VarType.CONTINUOUS, lb=float("-inf"))])
        knobs = [edit("x >= 5", lambda s: clause(ge(x, 5 - s))), edit("x <= 1", lambda s: clause(le(x, 1 + s)))]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result))

    # I1: the elastic engine turns an infeasible solve into the least-change fix.

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_absorbed_bound_is_loosened(self, mode_cli, oracle_solver):
        """Decision 1a end-to-end: a user `x <= 5` is folded into the column bound
        (no row, no provenance), yet the engine must still loosen it. The conflict is
        with the row `2*x >= 30` (x >= 15). Under the scale-normalized weights the cap's
        10 and the row's 20 cost the same, so stage 2 settles it: the cap is the edit that
        raises the objective. Proves the operator re-emits the singleton-row bound as a
        slackable row."""
        cli = mode_cli
        sql = "SELECT x FROM (VALUES (1)) t(id) " "DECIDE x(REAL) SUCH THAT x <= 5 AND 2 * x >= 30 MAXIMIZE SUM(x)"
        result = _diagnose(cli, sql)

        assert not _errors(result), result.stderr
        rows = _rows(result)
        assert {r["state"] for r in rows} == {"infeasible"}
        x = Var("x")
        model = AnrModel([{"id": 1}], [Decision("x", var_type=VarType.CONTINUOUS)])
        knobs = [
            edit("x <= 5", lambda s: clause(le(x, 5 + s))),
            edit("2 * x >= 30", lambda s: clause(ge(2 * x, 30 - s))),
        ]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result))
        assert [e["subject"] for e in _clause_edits(rows)] == ["x <= 5"], rows

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_entity_scoped_label_drops_accumulated_coefficient(self, mode_cli, oracle_solver, duckdb_conn):
        """An entity-scoped variable maps every joined row of an entity onto ONE solver
        column, so the builder accumulates rather than fanning out. Here each region owns
        exactly 5 nation rows, so `sum(keepR)` reaches the matrix as `5*keepR` — one index,
        coefficient 5, no fan-out for the reconstruction to fold. The label must still read
        as written (`sum(keepR)`, never `sum(5*keepR)`), or the suggested edit is not
        pasteable and leaks the entity/row-scope distinction the user never asked about."""
        cli = mode_cli
        sql = (
            "SELECT r_name, keepR "
            "FROM nation n JOIN region r ON n.n_regionkey = r.r_regionkey "
            "DECIDE per r: keepR(BOOL) "
            "SUCH THAT per r.r_name: sum(keepR) by (r.r_name) >= 6 "
            "MAXIMIZE SUM(keepR)"
        )
        result = _diagnose(cli, sql)

        joined = duckdb_conn.execute(
            "SELECT r_regionkey, r_name FROM nation n JOIN region r ON n.n_regionkey = r.r_regionkey"
        ).fetchall()
        keep = Var("keepR")
        model = AnrModel(
            [{"r_regionkey": k, "r_name": name} for k, name in joined],
            [Decision("keepR", key=("r_regionkey",), var_type=VarType.BINARY)],
        )
        floor = lambda s: clause(ge(reduce("sum", keep, by=("r_name",)), 6 - s), per=("r_name",))
        Elastic(model, [edit("per r.r_name: sum(keepR) by (r.r_name) >= 6", floor)]).judge(
            oracle_solver, sql, _flat(result)
        )

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_entity_scoped_label_survives_mixed_multiplicity(self, mode_cli, oracle_solver, duckdb_conn):
        """Same fold, harder shape: one `per` group holding several entities with *different*
        join multiplicities (nations per region own 50-72 customers each), so the accumulated
        coefficients differ across columns of the same variable. The reconstruction reads
        that spread as a data-varying weight and renders the coefficient's source text —
        `sum(keepN * 1)`. Guards the branch a coefficient-of-1 gate would miss, since no
        column here carries the user's written 1."""
        cli = mode_cli
        sql = (
            "SELECT n_name, keepN "
            "FROM customer c JOIN nation n ON c.c_nationkey = n.n_nationkey "
            "JOIN region r ON n.n_regionkey = r.r_regionkey "
            "DECIDE per n: keepN(BOOL) "
            "SUCH THAT per r.r_name: sum(keepN) by (r.r_name) >= 1000 "
            "MAXIMIZE SUM(keepN)"
        )
        result = _diagnose(cli, sql)

        joined = duckdb_conn.execute(
            "SELECT n_nationkey, r_name FROM customer c JOIN nation n ON c.c_nationkey = n.n_nationkey "
            "JOIN region r ON n.n_regionkey = r.r_regionkey"
        ).fetchall()
        keep = Var("keepN")
        model = AnrModel(
            [{"n_nationkey": k, "r_name": name} for k, name in joined],
            [Decision("keepN", key=("n_nationkey",), var_type=VarType.BINARY)],
        )
        floor = lambda s: clause(ge(reduce("sum", keep, by=("r_name",)), 1000 - s), per=("r_name",))
        Elastic(model, [edit("per r.r_name: sum(keepN) by (r.r_name) >= 1000", floor)]).judge(
            oracle_solver, sql, _flat(result)
        )

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_row_scoped_label_unaffected_by_fold_rendering(self, mode_cli, oracle_solver):
        """Guard on the two tests above: a row-scoped variable genuinely fans out over its
        rows, so it never takes the accumulating build path and must keep rendering through
        the existing fan-out fold. Pins that the entity-scoped fix did not reroute the
        common case."""
        cli = mode_cli
        sql = (
            "SELECT id, grp, buy FROM (VALUES (1, 'a'), (2, 'a'), (3, 'b')) t(id, grp) "
            "DECIDE buy(BOOL) "
            "SUCH THAT per grp: sum(buy) by (grp) >= 5 "
            "MAXIMIZE SUM(buy)"
        )
        result = _diagnose(cli, sql)

        _per_group_floor(["a", "a", "b"], 5, name="buy").judge(oracle_solver, sql, _flat(result))

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_keyed_decision_with_a_data_weight_names_the_weight_column(self, mode_cli, oracle_solver):
        """A keyed decision summed with a data weight (`SUM(keepS * cost)`) reaches the matrix as one accumulated
        coefficient per sensor (the sum of the costs of its rows), with no row of its own per cost. The clause is
        named as written, with its weight column, and loosened to what the weights can reach."""
        cli = mode_cli
        costs = [2, 3, 1, 4]
        values = ", ".join(f"({i}, '{'a' if i < 3 else 'b'}', {cost})" for i, cost in enumerate(costs, 1))
        sql = (
            f"SELECT s, keepS FROM (VALUES {values}) t(id, s, cost) "
            "DECIDE per s: keepS(BOOL) "
            "SUCH THAT SUM(keepS * cost) >= 100 "
            "MAXIMIZE SUM(keepS)"
        )
        result = _diagnose(cli, sql)
        keep = Var("keepS")
        model = AnrModel(
            [{"id": i, "s": "a" if i < 3 else "b", "cost": cost} for i, cost in enumerate(costs, 1)],
            [Decision("keepS", key=("s",), var_type=VarType.BINARY)],
        )
        floor = lambda s: clause(ge(reduce("sum", keep * Col("cost")), 100 - s), per=GLOBAL)
        Elastic(model, [edit("SUM(keepS * cost) >= 100", floor)]).judge(oracle_solver, sql, _flat(result))

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_stage2_picks_objective_best_edit(self, mode_cli, oracle_solver):
        """I3: two editable caps `x <= 0` and `y <= 0` tie with the floor `x + y >= 10`
        on total loosening (S* = 10), so the minimal fix is non-unique. Stage 2 freezes
        the budget and maximizes the user's objective, so it must loosen x's cap (not y's)
        and report the achievable objective, which is the oracle's optimum of the fixed query."""
        cli = mode_cli
        sql = (
            "SELECT x, y FROM (VALUES (1)) t(id) "
            "DECIDE x(REAL), y(REAL) "
            "SUCH THAT x <= 0 AND y <= 0 AND x + y >= 10 MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)

        rows = _rows(result)
        assert {r["state"] for r in rows} == {"infeasible"}
        x, y = Var("x"), Var("y")
        model = AnrModel([{"id": 1}], [Decision(n, var_type=VarType.CONTINUOUS) for n in ("x", "y")])
        knobs = [
            edit("x <= 0", lambda s: clause(le(x, 0 + s))),
            edit("y <= 0", lambda s: clause(le(y, 0 + s))),
            edit("x + y >= 10", lambda s: clause(ge(x + y, 10 - s))),
        ]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result))
        # Stage 2 loosens x's cap (raises the objective), never y's.
        x_cap = _attrs(rows, "clause", "x <= 0")
        # I5: every edit row carries a uniform edit_kind so the relation self-describes.
        assert x_cap["edit_kind"] == "loosen"
        assert "suggested_change" not in _attrs(rows, "clause", "y <= 0")
        # The achievable objective is surfaced as a model-level fact (NULL subject).
        written = {knob.text: knob.parts[0] for knob in knobs}
        expected = model.solve(
            oracle_solver, _repaired(written, _clause_edits(rows)), Objective(ObjSense.MAXIMIZE, reduce("sum", x))
        )
        _assert_is_optimum(_attrs(rows, "model", "NULL")["achievable_objective"], expected)

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_no_objective_loosen_tie_is_solver_agnostic(self, mode_cli, oracle_solver):
        """A5 tie-break on loosen edits — the same cap/floor tie as the stage-2 test but
        WITHOUT an objective, so stage 2 cannot arbitrate: any split of the 10 units of
        loosening across `x <= 0`, `y <= 0`, and `x + y >= 10` is an equally-minimal
        repair, and each backend used to name a different clause (Gurobi loosened
        `x <= 0`, HiGHS the floor; an LP tie can even split one repair fractionally
        across two clauses). The rank-weighted tie-break re-solves under the frozen tier
        budgets and concentrates the repair on the lowest-ranked clause — ranks follow
        slack emission order: matrix rows in declaration order first, then re-emitted
        singleton-row bounds — so both backends report the single floor edit. Asserting the
        SAME clause on both backends is the solver-agnosticism guarantee."""
        cli = mode_cli
        sql = (
            "SELECT x, y FROM (VALUES (1)) t(id) " "DECIDE x(REAL), y(REAL) SUCH THAT x <= 0 AND y <= 0 AND x + y >= 10"
        )
        result = _diagnose(cli, sql)

        rows = _rows(result)
        assert {r["state"] for r in rows} == {"infeasible"}
        edits = _clause_edits(rows)
        # One clause carries the whole repair — never a fractional split across two.
        assert len(edits) == 1, rows
        assert edits[0]["subject"] == "x + y >= 10", rows  # same clause on both backends
        x, y = Var("x"), Var("y")
        model = AnrModel([{"id": 1}], [Decision(n, var_type=VarType.CONTINUOUS) for n in ("x", "y")])
        knobs = [
            edit("x <= 0", lambda s: clause(le(x, 0 + s))),
            edit("y <= 0", lambda s: clause(le(y, 0 + s))),
            edit("x + y >= 10", lambda s: clause(ge(x + y, 10 - s))),
        ]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result))

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_between_is_quoted_whole_when_its_upper_end_moves(self, mode_cli, oracle_solver):
        """INF-3: `x BETWEEN 0 AND 5` is one clause with two halves. `2*x >= 30` loosens the upper
        end to 15; the lower end (0) takes no slack. The finding quotes the clause as written and
        its suggestion spells the whole BETWEEN, so pasting it back replaces the clause. Moving the
        BETWEEN and moving `2 * x >= 30` cost the same under the scale-normalized weights, and stage 2
        picks the BETWEEN, the edit that raises the objective."""
        cli = mode_cli
        sql = (
            "SELECT x FROM (VALUES (1)) t(id) "
            "DECIDE x(REAL) SUCH THAT x BETWEEN 0 AND 5 AND 2 * x >= 30 MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)

        x = Var("x")
        model = AnrModel([{"id": 1}], [Decision("x", var_type=VarType.CONTINUOUS, lb=float("-inf"))])
        knobs = [
            edit("x BETWEEN 0 AND 5", lambda s: clause(ge(x, 0 - s)), lambda s: clause(le(x, 5 + s))),
            edit("2 * x >= 30", lambda s: clause(ge(2 * x, 30 - s))),
        ]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result))
        assert [e["subject"] for e in _clause_edits(_rows(result))] == ["x BETWEEN 0 AND 5"], result.stdout

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_between_keeps_its_upper_end_when_its_lower_end_moves(self, mode_cli, oracle_solver):
        """INF-3: two rows must sum to at most 20 while each is at least 18. The lower end moves to
        10 and the suggestion keeps the 25 the user wrote, where it used to lose the upper half."""
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (VALUES (1), (2)) t(id) "
            "DECIDE x(REAL) SUCH THAT x BETWEEN 18 AND 25 AND SUM(x) <= 20 MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)

        x = Var("x")
        model = AnrModel([{"id": 1}, {"id": 2}], [Decision("x", var_type=VarType.CONTINUOUS, lb=float("-inf"))])
        knobs = [
            edit("x BETWEEN 18 AND 25", lambda s: clause(ge(x, 18 - s)), lambda s: clause(le(x, 25 + s))),
            edit("SUM(x) <= 20", lambda s: clause(le(reduce("sum", x), 20 + s), per=GLOBAL)),
        ]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result))

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_between_keeps_its_scope_in_front(self, mode_cli, oracle_solver):
        """INF-3: a `when c:` in front of the BETWEEN stays in front of the quoted clause and of its edit. Moving
        the BETWEEN and moving `2 * x >= 30` cost the same under the scale-normalized weights; stage 2 picks the
        BETWEEN, the edit that raises the objective."""
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (VALUES (1), (2)) t(id) "
            "DECIDE x(REAL) SUCH THAT x <= 100 AND when id = 1: x BETWEEN 0 AND 5 AND when id = 1: 2 * x >= 30 "
            "MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)

        x = Var("x")
        first = lambda row: row["id"] == 1
        model = AnrModel([{"id": 1}, {"id": 2}], [Decision("x", var_type=VarType.CONTINUOUS)])
        knobs = [
            edit("x <= 100", lambda s: clause(le(x, 100 + s))),
            edit(
                "when id = 1: x BETWEEN 0 AND 5",
                lambda s: clause(ge(x, 0 - s), when=first),
                lambda s: clause(le(x, 5 + s), when=first),
            ),
            edit("when id = 1: 2 * x >= 30", lambda s: clause(ge(2 * x, 30 - s), when=first)),
        ]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result))
        assert [e["subject"] for e in _clause_edits(_rows(result))] == ["when id = 1: x BETWEEN 0 AND 5"]

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_between_with_a_removable_half_is_dropped_as_one_clause(self, mode_cli, oracle_solver):
        """INF-3: `norm(x, 0) by (g) BETWEEN 1 AND 2` is removed or kept whole, so one removal fixes a
        conflict that one half alone cannot (group a needs more than 2 nonzero values, group b needs
        fewer than 1). Counted as two halves it would cost two removals."""
        cli = mode_cli
        sql = (
            "SELECT id, g, x FROM (VALUES (1, 'a'), (2, 'a'), (3, 'a'), (4, 'b')) t(id, g) "
            "DECIDE x(BOOL) SUCH THAT when g = 'a': x <> 0 AND when g = 'b': x <> 1 "
            "AND per g: norm(x, 0) by (g) BETWEEN 1 AND 2 MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)

        # A BOOLEAN's nonzero count is its sum.
        x = Var("x")
        model = AnrModel(
            [{"id": i, "g": g} for i, g in ((1, "a"), (2, "a"), (3, "a"), (4, "b"))],
            [Decision("x", var_type=VarType.BINARY)],
        )
        count = reduce("sum", x, by=("g",))
        knobs = [
            drop("when g = 'a': x <> 0", lambda s: clause(ne(x, 0), when=lambda row: row["g"] == "a")),
            drop("when g = 'b': x <> 1", lambda s: clause(ne(x, 1), when=lambda row: row["g"] == "b")),
            drop(
                "per g: norm(x, 0) by (g) BETWEEN 1 AND 2",
                lambda s: clause(ge(count, 1), per=("g",)),
                lambda s: clause(le(count, 2), per=("g",)),
            ),
        ]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result))

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    @pytest.mark.parametrize("aggregate", ["max", "min"])
    @pytest.mark.parametrize("side", ["low", "high"])
    @pytest.mark.parametrize("scoped", [False, True])
    def test_infeasible_extremum_equality_is_quoted_as_written_and_suggests_a_range(
        self, mode_cli, oracle_solver, aggregate, side, scoped
    ):
        """INF-1: stage 05 splits `max(e) = K` into a cheap bound per member and a hard extremum bound
        (`min` the other way round), and both keep the clause. A finding names the clause as written
        and suggests the range through the BETWEEN spelling: the end the data pushes moves, the other
        stays K, so the edit repairs whichever half failed. `x <= c` (c = 3) starves the lower end;
        `x >= c` (c = 30) pushes the upper end."""
        cli = mode_cli
        bound = "x <= c" if side == "low" else "x >= c"
        value = 3 if side == "low" else 30
        clause_text = f"per g: {aggregate}(2 * x) by (g) = 20" if scoped else f"{aggregate}(2 * x) = 20"
        sql = (
            f"SELECT g, x FROM (VALUES (1, 'a', {value}), (2, 'a', {value}), (3, 'b', {value})) t(id, g, c) "
            f"DECIDE x(REAL) SUCH THAT x >= 0 AND x <= 100 AND {bound} AND {clause_text} MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)

        x = Var("x")
        model = AnrModel(
            [{"id": i, "g": g, "c": value} for i, g in ((1, "a"), (2, "a"), (3, "b"))],
            [Decision("x", var_type=VarType.CONTINUOUS, lb=float("-inf"))],
        )
        per = ("g",) if scoped else GLOBAL
        extremum = reduce(aggregate, 2 * x, by=per)
        data_bound = (
            (lambda s: clause(le(x, Col("c") + s))) if side == "low" else (lambda s: clause(ge(x, Col("c") - s)))
        )
        knobs = [
            edit("x >= 0", lambda s: clause(ge(x, 0 - s))),
            edit("x <= 100", lambda s: clause(le(x, 100 + s))),
            data(bound, data_bound),
            edit(
                clause_text,
                lambda s: clause(ge(extremum, 20 - s), per=per),
                lambda s: clause(le(extremum, 20 + s), per=per),
            ),
        ]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result))

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_easy_max_shares_one_slack_max_overshoot(self, mode_cli, oracle_solver):
        """I2.a: `MAX(x) <= 5` is folded as a per-instance 0/1-style cap that shares
        ONE knob across rows. Floors force x@row1 >= 8 (overshoot 3) and x@row2 >= 12
        (overshoot 7). The cap is one shared slack, so the minimal total loosening is
        the MAX overshoot (7) — not the per-row sum (10) independent slacks would force.
        The data floors' offsets are spent first, so none is needed."""
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (VALUES (1, 8), (2, 12)) t(id, lo) "
            "DECIDE x(REAL) SUCH THAT x >= lo AND MAX(x) <= 5 MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)

        x = Var("x")
        model = AnrModel([{"id": 1, "lo": 8}, {"id": 2, "lo": 12}], [Decision("x", var_type=VarType.CONTINUOUS)])
        knobs = [
            data("x >= lo", lambda s: clause(ge(x, Col("lo") - s))),
            edit("MAX(x) <= 5", lambda s: clause(le(reduce("max", x), 5 + s), per=GLOBAL)),
        ]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result))

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_multi_instance_bound_shares_one_slack(self, mode_cli, oracle_solver):
        """I2.a: the singleton-row bound `x <= 5` on a multi-instance variable (2 rows) is
        re-emitted as one row per instance under a single knob → ONE shared slack.
        Floors force overshoots 3 and 7, so the minimal total loosening is the MAX
        (7), the shared saving vs the sum (10). The default non-negativity and any
        BOOLEAN 0/1 domain are NOT re-emitted (they stay rigid)."""
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (VALUES (1, 8), (2, 12)) t(id, lo) "
            "DECIDE x(REAL) SUCH THAT x <= 5 AND x >= lo MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)

        x = Var("x")
        model = AnrModel([{"id": 1, "lo": 8}, {"id": 2, "lo": 12}], [Decision("x", var_type=VarType.CONTINUOUS)])
        knobs = [
            edit("x <= 5", lambda s: clause(le(x, 5 + s))),
            data("x >= lo", lambda s: clause(ge(x, Col("lo") - s))),
        ]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result))

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_reversed_bound_is_absorbed_and_reported(self, mode_cli, oracle_solver):
        """A reversed simple bound (`5 >= x`) normalizes to `x <= 5` before bound
        folding, so the elastic engine still re-emits it as an editable user
        bound instead of losing it behind the rigid column box."""
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (VALUES (1,12)) t(id, lo) " "DECIDE x(REAL) SUCH THAT 5 >= x AND x >= lo MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)

        x = Var("x")
        model = AnrModel([{"id": 1, "lo": 12}], [Decision("x", var_type=VarType.CONTINUOUS)])
        knobs = [
            edit("x <= 5", lambda s: clause(le(x, 5 + s))),
            data("x >= lo", lambda s: clause(ge(x, Col("lo") - s))),
        ]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result))

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_explicit_data_cast_keeps_source_spelling(self, mode_cli, oracle_solver):
        """Diagnostics use source provenance for a data expression, including an
        explicit cast that must not be replaced by a flattened/internal name."""
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (VALUES (1,-1)) t(id, cap) "
            "DECIDE x(REAL) SUCH THAT x <= CAST(cap AS DOUBLE) MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)

        x = Var("x")
        model = AnrModel([{"id": 1, "cap": -1}], [Decision("x", var_type=VarType.CONTINUOUS)])
        knob = data("x <= CAST(cap AS DOUBLE)", lambda s: clause(le(x, Col("cap") + s)))
        Elastic(model, [knob]).judge(oracle_solver, sql, _flat(result))
        assert "__source_" not in result.stdout

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_when_per_source_qualifier_order(self, mode_cli):
        """A source label retains both wrappers in DECIDE grammar order."""
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (VALUES (1,'a',true),(2,'a',false)) t(id, grp, active) "
            "DECIDE x(BOOL) SUCH THAT when active per grp: sum(x) by (grp) >= 5 MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)

        rows = _rows(result)
        clause = "when active per grp: sum(x) by (grp) >= 5"
        edit = _attrs(rows, "clause", clause)
        assert edit["edit_kind"] == "loosen"
        assert "per grp when" not in result.stdout

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_per_group_query_mode_folds_to_one_edit(self, mode_cli, oracle_solver):
        """T3 query mode (default): a per aggregate `per grp: sum(x) by (grp) >= 5` is ONE
        SQL literal the user edits, so all groups fold into a single clause-level edit — the
        shared slack is the max overshoot across groups. Group 'a' (2 BOOLEAN x, max 2) needs
        3; group 'b' (3 x, max 3) needs 2; the fold reports the max,
        `per grp: sum(x) by (grp) >= 2` (amount 3), with no per-group breakdown in the
        relation."""
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (VALUES (1,'a'),(2,'a'),(3,'b'),(4,'b'),(5,'b')) t(id, grp) "
            "DECIDE x(BOOL) SUCH THAT per grp: sum(x) by (grp) >= 5 MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)

        _per_group_floor(["a", "a", "b", "b", "b"], 5).judge(oracle_solver, sql, _flat(result))
        rows = _rows(result)
        (folded,) = _clause_edits(rows)
        assert folded["edit_source"] == "source_literal"
        assert folded["offset_scope"] == "clause"
        # No per-group `group` row in query mode (the clause is one folded edit).
        assert not [r for r in rows if r["attribute"] == "group"]

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_per_group_expanded_mode_reports_per_group(self, mode_cli, oracle_solver):
        """T3 expanded mode: the same per aggregate breaks out per group — group 'a' loosens
        to >= 2 (amount 3), group 'b' to >= 3 (amount 2) — each tagged expanded_group/group
        with a `group` key. This is the per-group profile the query fold summarizes."""
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (VALUES (1,'a'),(2,'a'),(3,'b'),(4,'b'),(5,'b')) t(id, grp) "
            "DECIDE x(BOOL) SUCH THAT per grp: sum(x) by (grp) >= 5 MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql, scope="expanded")

        rows = _rows(result)
        assert {r["state"] for r in rows} == {"infeasible"}
        edits = _clause_edits(rows)
        # The clause reads as written; the group is its own column, not a suffix on the
        # label the user has to parse back out.
        assert [e["subject"] for e in edits] == [
            "per grp: sum(x) by (grp) >= 5",
            "per grp: sum(x) by (grp) >= 5",
        ]
        by_group = {e["group"]: e for e in edits}
        assert set(by_group) == {"grp = 'a'", "grp = 'b'"}
        assert by_group["grp = 'a'"]["edit_source"] == "expanded_group"
        assert by_group["grp = 'a'"]["offset_scope"] == "group"
        _per_group_floor(["a", "a", "b", "b", "b"], 5, "expanded").judge(oracle_solver, sql, _flat(result))

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_per_group_expanded_mode_preserves_empty_string_group(self, mode_cli, oracle_solver):
        """B4: an empty-string per key is a real group value, not the ungrouped case."""
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (VALUES (1,''),(2,'a')) t(id, grp) "
            "DECIDE x(BOOL) SUCH THAT per grp: sum(x) by (grp) >= 2 MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql, scope="expanded")

        rows = _rows(result)
        edits = _clause_edits(rows)
        by_group = {e["group"]: e for e in edits}
        assert set(by_group) == {"grp = ''", "grp = 'a'"}
        assert by_group["grp = ''"]["edit_source"] == "expanded_group"
        assert by_group["grp = ''"]["offset_scope"] == "group"
        _per_group_floor(["", "a"], 2, "expanded").judge(oracle_solver, sql, _flat(result))

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_relation_key_labels_a_null_and_the_string_null_apart(self, mode_cli):
        """INF-2: a `per D` key compares NULL as a value, so a class whose column is NULL and one whose
        column is the string 'NULL' are two classes. A label names the column as the query writes it and
        the value as a SQL literal, as a determination message writes them: `'NULL'` quoted, NULL as `IS NULL`."""
        cli = mode_cli
        sql = (
            "SELECT tag, x FROM (VALUES (NULL), ('NULL')) D(tag) "
            "DECIDE x(BOOL) SUCH THAT per D: sum(x) by (D) >= 2 MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql, scope="expanded")

        groups = sorted(r["group"] for r in _flat(result) if r["edit_source"] == "expanded_group")
        # `.mode csv` renders the label NULL and an SQL NULL alike; the quotes tell the string apart.
        assert groups == ["D.tag = 'NULL'", "D.tag IS NULL"], groups

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_written_key_labels_keep_their_plain_form(self, mode_cli):
        """INF-2: a key the user wrote names its column as written. A NULL value is in no class there, so
        the one class the string 'NULL' makes reads `tag = 'NULL'`."""
        cli = mode_cli
        sql = (
            "SELECT tag, x FROM (VALUES (NULL), ('NULL')) D(tag) "
            "DECIDE x(BOOL) SUCH THAT per tag: sum(x) by (tag) >= 2 MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql, scope="expanded")

        assert [r["group"] for r in _flat(result) if r["edit_source"] == "expanded_group"] == ["tag = 'NULL'"]

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_single_row_when_group_keeps_sum_wrapper(self, mode_cli, oracle_solver):
        """Facet B/C: a single-row aggregate group keeps its `sum(...)` wrapper and the
        when scope in the label. `when grp='a': sum(x) >= 99` matches one BOOLEAN row
        (max 1), so it is infeasible and must render `when grp='a': sum(x) >= 99` — not a
        bare `x >= 99` — even though there is no per-row fan-out to fold. The when
        predicate is echoed as typed (no implicit CAST / extra parens)."""
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (VALUES (1,'a'),(2,'b')) t(id, grp) "
            "DECIDE x(BOOL) SUCH THAT when grp='a': sum(x) >= 99 MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)

        x = Var("x")
        model = AnrModel([{"id": 1, "grp": "a"}, {"id": 2, "grp": "b"}], [Decision("x", var_type=VarType.BINARY)])
        floor = lambda s: clause(ge(reduce("sum", x), 99 - s), when=lambda row: row["grp"] == "a", per=GLOBAL)
        Elastic(model, [edit("when grp='a': sum(x) >= 99", floor)]).judge(oracle_solver, sql, _flat(result))

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_boolean_loosens_constraint_not_domain(self, mode_cli, oracle_solver):
        """Regression guard: a BOOLEAN variable's 0/1 domain must never be loosened.
        `SUM(x) >= 3` over two BOOLEAN x (max achievable 2) is infeasible; the only
        honest fix is loosening the SUM target, NOT widening the 0/1 box to `x <= 2`.
        The domain is no clause of the model, so a repair naming it fails the judge."""
        cli = mode_cli
        sql = "SELECT id, x FROM (VALUES (1), (2)) t(id) " "DECIDE x(BOOL) SUCH THAT SUM(x) >= 3 MAXIMIZE SUM(x)"
        result = _diagnose(cli, sql)

        _sum_floor(2, 3).judge(oracle_solver, sql, _flat(result))

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_boolean_pin_floor_is_diagnosed(self, mode_cli, oracle_solver):
        """A1 (silent-failure repro): a genuine user pin on a BOOLEAN (`x >= 1`) used
        to be erased from the elastic model — folded into the 0/1 box and never
        re-emitted — so this trivially diagnosable conflict fell through to the bare
        static error with an empty relation. Pinning all 3 x to 1 conflicts with
        `SUM(x) <= 2`; the engine must produce a diagnosis whose edit names one of
        the two user clauses, and applying it must make the query solve."""
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (VALUES (1), (2), (3)) t(id) "
            "DECIDE x(BOOL) SUCH THAT x >= 1 AND SUM(x) <= 2 MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)

        assert not _errors(result), result.stderr
        x = Var("x")
        model = AnrModel([{"id": i} for i in (1, 2, 3)], [Decision("x", var_type=VarType.BINARY)])
        knobs = [
            edit("x >= 1", lambda s: clause(ge(x, 1 - s))),
            edit("SUM(x) <= 2", lambda s: clause(le(reduce("sum", x), 2 + s), per=GLOBAL)),
        ]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result))

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_boolean_pin_cap_edit_restores_feasibility(self, mode_cli, oracle_solver):
        """A1 (actively-wrong-edit repro): with the BOOLEAN pin `x <= 0` erased, the
        elastic model reached `SUM(x) + SUM(y) >= 9` by silently setting the erased x
        to 1 and reported `y <= 1` -> `y <= 2` — an edit that leaves the real query
        INFEASIBLE. With the pin re-emitted, whatever edit set is reported must
        restore feasibility, and the reported achievable objective must be the optimum
        of the oracle with the edit applied, which the edited query also reaches."""
        cli = mode_cli
        sql = (
            "SELECT id, x, y FROM (VALUES (1), (2), (3)) t(id) "
            "DECIDE x(BOOL), y(INT) SUCH THAT x <= 0 AND y <= 1 "
            "AND SUM(y) >= 5 AND SUM(x) + SUM(y) >= 9 MAXIMIZE SUM(y)"
        )
        result = _diagnose(cli, sql)

        assert not _errors(result), result.stderr
        rows = _rows(result)
        x, y = Var("x"), Var("y")
        model = AnrModel([{"id": i} for i in (1, 2, 3)], [Decision("x", var_type=VarType.BINARY), Decision("y")])
        written = {
            "x <= 0": lambda d: clause(le(x, 0 + d)),
            "y <= 1": lambda d: clause(le(y, 1 + d)),
            "SUM(y) >= 5": lambda d: clause(ge(reduce("sum", y), 5 - d), per=GLOBAL),
            "SUM(x) + SUM(y) >= 9": lambda d: clause(ge(reduce("sum", x) + reduce("sum", y), 9 - d), per=GLOBAL),
        }
        Elastic(model, [edit(text, state) for text, state in written.items()]).judge(oracle_solver, sql, _flat(result))
        clauses = _repaired(written, _clause_edits(rows))
        maximize = Objective(ObjSense.MAXIMIZE, reduce("sum", y))
        _assert_repair_reaches(
            cli,
            _edited_sql(sql, rows),
            _attrs(rows, "model", "NULL")["achievable_objective"],
            model.solve(oracle_solver, clauses, maximize),
            lambda answer: judge_language(model, answer, clauses, maximize),
        )

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_boolean_equality_pin_is_diagnosed(self, mode_cli, oracle_solver):
        """A1, `=` shape: an equality pin `x = 1` on a BOOLEAN is a genuine user
        constraint (not the domain), so it must reach the elastic model and yield a
        diagnosis whose edit restores feasibility."""
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (VALUES (1), (2), (3)) t(id) "
            "DECIDE x(BOOL) SUCH THAT x = 1 AND SUM(x) <= 2 MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)

        assert not _errors(result), result.stderr
        x = Var("x")
        model = AnrModel([{"id": i} for i in (1, 2, 3)], [Decision("x", var_type=VarType.BINARY)])
        knobs = [
            edit("x = 1", lambda s: clause(eq(x, 1 + s))),
            edit("SUM(x) <= 2", lambda s: clause(le(reduce("sum", x), 2 + s), per=GLOBAL)),
        ]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result))

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_boolean_domain_restatement_stays_rigid(self, mode_cli, oracle_solver):
        """A1 guard: a user-written `x <= 1 AND x >= 0` on a BOOLEAN merely restates
        the intrinsic 0/1 domain and must NOT become an editable knob — widening the
        box (`x <= 2`) is never an honest fix for a BOOLEAN. The only edit loosens
        the SUM floor: the restatement is no clause of the model."""
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (VALUES (1), (2)) t(id) "
            "DECIDE x(BOOL) SUCH THAT x <= 1 AND x >= 0 AND SUM(x) >= 3 "
            "MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)

        _sum_floor(2, 3).judge(oracle_solver, sql, _flat(result))

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_boolean_data_conflict_gets_real_diagnosis(self, mode_cli, oracle_solver):
        """DomainSpec regression guard (issues/code_quality.md: "BOOL domains round-trip
        through the constraint tree instead of being variable bounds" — fixed by applying
        a BOOLEAN's `[0,1]` domain directly to the solver column instead of synthesizing
        `x >= 0 AND x <= 1` rows). Two BOOLEAN variables, no bound anywhere near the 0/1
        domain: `SUM(x) >= 2` needs 2 of 3 rows' x=1, `SUM(x) + SUM(y) <= 1` caps their
        combined total at 1 — a genuine aggregate-vs-aggregate conflict. With the domain no
        longer represented as constraint rows, the elastic engine must still see and
        diagnose this real conflict (it must not lose coverage just because the synthetic
        bound rows are gone), and the reported edit must target one of the two written
        clauses."""
        cli = mode_cli
        sql = (
            "SELECT id, x, y FROM (VALUES (1), (2), (3)) t(id) "
            "DECIDE x(BOOL), y(BOOL) SUCH THAT SUM(x) >= 2 "
            "AND SUM(x) + SUM(y) <= 1 MAXIMIZE SUM(x) + SUM(y)"
        )
        result = _diagnose(cli, sql)

        x, y = Var("x"), Var("y")
        model = AnrModel([{"id": i} for i in (1, 2, 3)], [Decision(n, var_type=VarType.BINARY) for n in ("x", "y")])
        knobs = [
            edit("SUM(x) >= 2", lambda s: clause(ge(reduce("sum", x), 2 - s), per=GLOBAL)),
            edit("SUM(x) + SUM(y) <= 1", lambda s: clause(le(reduce("sum", x) + reduce("sum", y), 1 + s), per=GLOBAL)),
        ]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result))

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_boolean_domain_never_offered_even_as_last_resort(self, mode_cli, oracle_solver):
        """DomainSpec regression guard, companion to the data-conflict test above and to
        `test_infeasible_boolean_loosens_constraint_not_domain`: construct the case so
        widening the 0/1 box is the ONLY numeric change that would make `SUM(x) >= 5` over
        3 BOOLEAN rows satisfiable in isolation (max achievable is 3) — checking that even
        under that pressure, no reported edit ever names a bare variable subject (`x`) or a
        suggested_change that widens past 1, since the domain was never emitted as a
        slackable row to begin with. The only honest edit loosens the SUM floor itself."""
        cli = mode_cli
        sql = "SELECT id, x FROM (VALUES (1), (2), (3)) t(id) " "DECIDE x(BOOL) SUCH THAT SUM(x) >= 5 MAXIMIZE SUM(x)"
        result = _diagnose(cli, sql)

        _sum_floor(3, 5).judge(oracle_solver, sql, _flat(result))

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_data_rhs_query_mode_virtual_offset(self, mode_cli, oracle_solver):
        """T3 query mode (default): a per-row data RHS (`x >= hi`) has no literal to loosen,
        so the clause reports ONE virtual query offset `x >= hi - delta` (delta = max
        overshoot) tagged edit_source='virtual_offset', not a dead-end conflict. The RHS
        column name `hi` is carried through so the suggestion names it."""
        cli = mode_cli
        sql = "SELECT id, x FROM (VALUES (1,5),(2,5)) t(id, hi) " "DECIDE x(BOOL) SUCH THAT x >= hi MAXIMIZE SUM(x)"
        result = _diagnose(cli, sql)

        rows = _rows(result)
        assert {r["state"] for r in rows} == {"infeasible"}
        floor = _attrs(rows, "clause", "x >= hi")
        assert floor["edit_kind"] == "loosen"
        assert floor["edit_source"] == "virtual_offset"
        assert floor["offset_scope"] == "clause"
        x = Var("x")
        model = AnrModel([{"id": 1, "hi": 5}, {"id": 2, "hi": 5}], [Decision("x", var_type=VarType.BINARY)])
        Elastic(model, [data("x >= hi", lambda s: clause(ge(x, Col("hi") - s)))]).judge(
            oracle_solver, sql, _flat(result)
        )

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_data_rhs_expanded_mode_per_row_profile(self, mode_cli, oracle_solver):
        """T3 expanded mode: the same data RHS stays per-row, so each conflicting row is a
        separate expanded_row profile entry (a debug view of which generated rows are tight),
        not a single virtual offset. Here two rows with distinct caps (5, 7) each surface."""
        cli = mode_cli
        sql = "SELECT id, x FROM (VALUES (1,5),(2,7)) t(id, hi) " "DECIDE x(BOOL) SUCH THAT x >= hi MAXIMIZE SUM(x)"
        result = _diagnose(cli, sql, scope="expanded")

        rows = _rows(result)
        assert {r["state"] for r in rows} == {"infeasible"}
        # Each per-row floor is exposed independently, tagged expanded_row/row.
        sources = {r["value"] for r in rows if r["attribute"] == "edit_source"}
        assert sources == {"expanded_row"}
        scopes = {r["value"] for r in rows if r["attribute"] == "offset_scope"}
        assert scopes == {"row"}
        x = Var("x")
        model = AnrModel([{"id": 1, "hi": 5}, {"id": 2, "hi": 7}], [Decision("x", var_type=VarType.BINARY)])
        knob = data("x >= hi", lambda s: clause(ge(x, Col("hi") - s)), key=PER_ROW)
        Elastic(model, [knob], scope="expanded").judge(oracle_solver, sql, _flat(result))

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_data_rhs_tier_prefers_editable_edit(self, mode_cli, oracle_solver):
        """I2.c: when an editable knob (`x <= 5`) AND a data floor (`x >= lo`) both
        conflict, the data-offset tier is frozen at zero before editable loosening, so the
        solver loosens the editable cap and leaves the data row alone."""
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (VALUES (1,12)) t(id, lo) " "DECIDE x(REAL) SUCH THAT x <= 5 AND x >= lo MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)

        _cap_over_data_floor("x <= 5", 5, 12).judge(oracle_solver, sql, _flat(result))
        assert not [r for r in _rows(result) if r["attribute"] == "conflict"]

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_lexicographic_data_vs_large_editable_slack(self, mode_cli, oracle_solver):
        """T2: a large editable slack still beats a small data virtual offset. The old
        summed ladder could prefer `x >= demand - 1` because 1 * 1e3 < 10000; the
        lexicographic D tier must stay at zero and loosen the source literal instead."""
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (VALUES (1,1)) t(id, demand) "
            "DECIDE x(REAL) SUCH THAT 10000*x <= 0 AND x >= demand MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)

        x = Var("x")
        model = AnrModel([{"id": 1, "demand": 1}], [Decision("x", var_type=VarType.CONTINUOUS)])
        knobs = [
            edit("10000*x <= 0", lambda s: clause(le(10000 * x, 0 + s))),
            data("x >= demand", lambda s: clause(ge(x, Col("demand") - s))),
        ]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result))
        assert _attrs(_rows(result), "clause", "10000*x <= 0")["edit_source"] == "source_literal"

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_foldable_rhs_cap_is_editable(self, mode_cli, oracle_solver):
        """Bug 3: a foldable RHS (`x <= 2 + 3`) is a single scalar shared by every row,
        so it is an editable cap — not per-row data. It is also copied into the rigid
        column box by implied-bound propagation; the elastic engine resets the box to
        the intrinsic domain so the (slackable) row governs. Against a data floor
        (`x >= lo` = 10) the cap loosens 5 → 10, exactly like a literal `x <= 5` would —
        no data conflict summary."""
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (VALUES (1,10)) t(id, lo) "
            "DECIDE x(REAL) SUCH THAT x <= 2 + 3 AND x >= lo MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)

        _cap_over_data_floor("x <= 5", 5, 10).judge(oracle_solver, sql, _flat(result))
        assert not [r for r in _rows(result) if r["attribute"] == "conflict"]

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_uncorrelated_subquery_cap_is_editable(self, mode_cli, oracle_solver):
        """I2 follow-up: an UNCORRELATED scalar subquery RHS (`x <= (SELECT 5)`) flattens
        to a cross-joined column ref, structurally identical to row data — but it is one
        shared editable cap. Planning stamps the flattened value with query-wide
        provenance and canonicalization classifies the complete RHS, so the engine
        loosens it exactly like a literal `x <= 5` would (5 → 10 against the `x >= lo`
        = 10 floor), not as a per-row data conflict."""
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (VALUES (1,10)) t(id, lo) "
            "DECIDE x(REAL) SUCH THAT x <= (SELECT 5) AND x >= lo MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)

        _cap_over_data_floor("x <= 5", 5, 10).judge(oracle_solver, sql, _flat(result))
        assert not [r for r in _rows(result) if r["attribute"] == "conflict"]

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_reversed_uncorrelated_subquery_cap_is_editable(self, mode_cli, oracle_solver):
        """The reversed spelling ``(SELECT 5) >= x`` has the same provenance.

        Canonicalization swaps the complete sides, but provenance is semantic,
        not an "original RHS" bit.  Diagnostics must therefore render the same
        editable ``x <= 5`` clause as the forward spelling, never the flattened
        internal name ``SUBQUERY``.
        """
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (VALUES (1,10)) t(id, lo) "
            "DECIDE x(REAL) SUCH THAT (SELECT 5) >= x AND x >= lo MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)

        _cap_over_data_floor("x <= 5", 5, 10).judge(oracle_solver, sql, _flat(result))
        assert "SUBQUERY" not in result.stdout
        assert not [r for r in _rows(result) if r["attribute"] == "conflict"]

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    @pytest.mark.parametrize(
        "constraint",
        ("x + 2 <= (SELECT 7)", "(SELECT 7) >= x + 2"),
    )
    def test_infeasible_rebuilt_query_wide_subquery_bound_is_editable(self, mode_cli, oracle_solver, constraint):
        """Classification belongs to the complete canonical bound, not one source node.

        Moving the data-only ``2`` across the relation rebuilds the bound as the
        query-wide expression ``(SELECT 7) - 2``. Both orientations must retain one
        editable scalar cap and render only its evaluated SQL-level value.
        """
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (VALUES (1,10)) t(id, lo) "
            f"DECIDE x(REAL) SUCH THAT {constraint} AND x >= lo MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)

        _cap_over_data_floor("x <= 5", 5, 10).judge(oracle_solver, sql, _flat(result))
        assert "SUBQUERY" not in result.stdout
        assert "__query_wide" not in result.stdout

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_multiple_query_wide_subqueries_form_one_shared_bound(self, mode_cli, oracle_solver):
        """Arithmetic composed entirely from query-wide values remains one knob."""
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (VALUES (1,10)) t(id, lo) "
            "DECIDE x(REAL) SUCH THAT x <= (SELECT 2) + (SELECT 3) "
            "AND x >= lo MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)

        _cap_over_data_floor("x <= 5", 5, 10).judge(oracle_solver, sql, _flat(result))
        assert "SUBQUERY" not in result.stdout
        assert "__query_wide" not in result.stdout

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    @pytest.mark.parametrize(
        "constraint",
        ("x <= lo + (SELECT 1)", "lo + (SELECT 1) >= x"),
    )
    def test_mixed_subquery_and_row_data_bound_stays_data_backed(self, mode_cli, oracle_solver, constraint):
        """One query-wide component must not promote a row-varying rebuilt bound.

        The data-backed cap remains non-editable, so diagnosis loosens the explicit
        floor. Internal flattened-subquery names are suppressed instead of appearing
        in a virtual-offset suggestion.
        """
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (VALUES (1,4),(2,7)) t(id, lo) "
            f"DECIDE x(REAL) SUCH THAT {constraint} AND x >= 100 MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)

        _floor_over_data_cap(constraint, [4, 7], Col("lo") + 1).judge(oracle_solver, sql, _flat(result))
        assert "SUBQUERY" not in result.stdout
        assert "__query_wide" not in result.stdout

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_correlated_subquery_cap_stays_per_row(self, mode_cli, oracle_solver):
        """I2 follow-up guard: a CORRELATED scalar subquery RHS (`x <= (SELECT hi)`, hi from
        the outer row) is genuinely per-row data and must NOT be tagged shared. The two
        distinct caps (5, 8) stay independent per-row bounds, so the conflict against the
        `x >= 100` floor loosens that editable floor down to the binding per-row cap (5),
        and no `x <= ...` clause ever becomes an editable scalar."""
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (VALUES (1,5),(2,8)) t(id, hi) "
            "DECIDE x(REAL) SUCH THAT x <= (SELECT hi) AND x >= 100 MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)

        # The data caps take no offset while the editable floor can move (the data tier is spent first).
        _floor_over_data_cap("x <= (SELECT hi)", [5, 8], Col("lo")).judge(oracle_solver, sql, _flat(result))
        assert "SUBQUERY" not in result.stdout
        assert "__row_varying_subquery" not in result.stdout

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_single_absorbed_bound_vs_row(self, mode_cli, oracle_solver):
        """Bug 1: a single folded cap (`x <= 4`) that conflicts with a matrix row
        (`2*x >= 30` → x >= 15) — the column box (implied + folded) no longer pins the
        variable, so the cap loosens. The cap's 11 and the row's 22 cost the same under the
        scale-normalized weights; stage 2 picks the cap, the edit that raises the objective."""
        cli = mode_cli
        sql = "SELECT x FROM (VALUES (1)) t(id) " "DECIDE x(REAL) SUCH THAT x <= 4 AND 2 * x >= 30 MAXIMIZE SUM(x)"
        result = _diagnose(cli, sql)

        x = Var("x")
        model = AnrModel([{"id": 1}], [Decision("x", var_type=VarType.CONTINUOUS)])
        knobs = [
            edit("x <= 4", lambda s: clause(le(x, 4 + s))),
            edit("2 * x >= 30", lambda s: clause(ge(2 * x, 30 - s))),
        ]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result))
        assert [e["subject"] for e in _clause_edits(_rows(result))] == ["x <= 4"], result.stdout

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_avg_reports_raw_slack_and_avg_label(self, mode_cli, oracle_solver):
        """I2.d: an AVG constraint is stored pre-scaled by 1/N, so the engine renders
        the clause as `AVG(x)` (not `0.33*x + ...`) and reports the slack in the user's
        AVG units. A data-offset floor (`x >= lo`) forces AVG(x) up to 10, so the
        edit is `AVG(x) <= 5` → `AVG(x) <= 10` (raw amount 5)."""
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (VALUES (1,10),(2,10),(3,10)) t(id, lo) "
            "DECIDE x(REAL) SUCH THAT AVG(x) <= 5 AND x >= lo MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)

        x = Var("x")
        model = AnrModel([{"id": i, "lo": 10} for i in (1, 2, 3)], [Decision("x", var_type=VarType.CONTINUOUS)])
        knobs = [
            edit("AVG(x) <= 5", lambda s: clause(le(reduce("avg", x), 5 + s), per=GLOBAL)),
            data("x >= lo", lambda s: clause(ge(x, Col("lo") - s))),
        ]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result))

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_data_varying_avg_keeps_avg_label(self, mode_cli, oracle_solver):
        """I2.d regression: a *data-varying* AVG coefficient (`AVG(x * w)`, w a
        column) can't take the clean FormatAvgLhs path, but it must still render as
        `AVG(...)` — not `SUM(...)`. The value is already in AVG units, so a SUM
        label makes the suggested edit a different, wrong constraint.

        w=[10,20,30], x BOOLEAN: max AVG(x*w) is all selected = 20 < 100, so the
        constraint is infeasible.
        """
        cli = mode_cli
        sql = (
            "SELECT id, w, x FROM (VALUES (1,10),(2,20),(3,30)) t(id, w) "
            "DECIDE x(BOOL) SUCH THAT AVG(x * w) >= 100 MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)

        rows = _rows(result)
        # The clause and its suggested edit both name AVG, never SUM.
        assert not any(
            str(r["subject"]).startswith("SUM(") for r in rows
        ), "data-varying AVG was mislabeled as SUM in the diagnosis"
        x = Var("x")
        model = AnrModel([{"id": i, "w": 10 * i} for i in (1, 2, 3)], [Decision("x", var_type=VarType.BINARY)])
        floor = lambda s: clause(ge(reduce("avg", x * Col("w")), 100 - s), per=GLOBAL)
        Elastic(model, [edit("AVG(x * w) >= 100", floor)]).judge(oracle_solver, sql, _flat(result))

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_strict_less_than_requotes_typed_literal(self, mode_cli, oracle_solver):
        """I2.d: `SUM(x) < 10` (integer, single row) is built as `<= 9` (δ baked in). The
        reported edit must re-quote against the user's typed `10` and render `<`, not the
        δ-adjusted `<=`. The single-row aggregate keeps its `SUM(...)` wrapper (Facet B). A
        data-offset floor forces the strict cap to loosen."""
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (VALUES (1,15)) t(id, lo) "
            "DECIDE x(INT) SUCH THAT SUM(x) < 10 AND x >= lo MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)

        x = Var("x")
        model = AnrModel([{"id": 1, "lo": 15}], [Decision("x")])
        knobs = [
            edit("SUM(x) < 10", lambda s: clause(lt(reduce("sum", x), 10 + s), per=GLOBAL)),
            data("x >= lo", lambda s: clause(ge(x, Col("lo") - s))),
        ]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result))

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_strict_greater_than_requotes_typed_literal(self, mode_cli, oracle_solver):
        """I2.d: the `>` mirror of the strict re-quote. `SUM(x) > 10` (single row, built as
        `>= 11`) loosens downward against a data-offset cap. The single-row aggregate keeps
        its `SUM(...)` wrapper (Facet B)."""
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (VALUES (1,3)) t(id, hi) "
            "DECIDE x(INT) SUCH THAT SUM(x) > 10 AND x <= hi MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)

        x = Var("x")
        model = AnrModel([{"id": 1, "hi": 3}], [Decision("x")])
        knobs = [
            edit("SUM(x) > 10", lambda s: clause(gt(reduce("sum", x), 10 - s), per=GLOBAL)),
            data("x <= hi", lambda s: clause(le(x, Col("hi") + s))),
        ]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result))

    @pytest.mark.parametrize("mode_cli", ["decidb_cli_gurobi"], indirect=["mode_cli"])
    def test_infeasible_quadratic_loosens_linear_rhs(self, mode_cli, oracle_solver):
        """I2.d: a quadratic constraint (`POWER(x,2) <= 4`) gets a slack on its linear
        RHS only; loosening it (against a data-offset floor) re-quotes the clause. QCQP is
        Gurobi-only (HiGHS cannot solve it)."""
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (VALUES (1,10)) t(id, lo) "
            "DECIDE x(REAL) SUCH THAT POWER(x,2) <= 4 AND x >= lo MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)

        x = Var("x")
        model = AnrModel([{"id": 1, "lo": 10}], [Decision("x", var_type=VarType.CONTINUOUS)])
        square = Rows(
            lambda column, slack: [
                ("add_quadratic_constraint", {slack(0): -1.0}, {(column("x", 0),) * 2: 1.0}, "<=", 4.0)
            ]
        )
        knobs = [edit("POWER(x,2) <= 4", square), data("x >= lo", lambda s: clause(ge(x, Col("lo") - s)))]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result))
        assert "CAST(lo AS DOUBLE)" not in result.stdout
        assert not [r for r in _flat(result) if r["amount"] not in ("NULL", "") and float(r["amount"]) == 0.0]

    @pytest.mark.parametrize("mode_cli", ["decidb_cli_gurobi"], indirect=["mode_cli"])
    def test_infeasible_quadratic_clause_over_rows_is_one_finding_in_the_query_scope(self, mode_cli, oracle_solver):
        """BUG-10: `power(x - 20, 2) <= 4` makes one quadratic row per kept row, and rows of one clause share a
        slack as linear rows do, so the query scope reports the clause once. The expanded scope still names each row."""
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (VALUES (1), (2)) t(id) "
            "DECIDE x(REAL) SUCH THAT power(x - 20, 2) <= 4 AND x >= 25 MAXIMIZE SUM(x)"
        )
        x = Var("x")
        model = AnrModel([{"id": 1}, {"id": 2}], [Decision("x", var_type=VarType.CONTINUOUS, lb=float("-inf"))])
        square = Rows(
            lambda column, slack: [
                (
                    "add_quadratic_constraint",
                    {column("x", i): -40.0, slack(i): -1.0},
                    {(column("x", i),) * 2: 1.0},
                    "<=",
                    -396.0,
                )
                for i in (0, 1)
            ]
        )
        knobs = [edit("power(x - 20, 2) <= 4", square), edit("x >= 25", lambda s: clause(ge(x, 25 - s)))]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(_diagnose(cli, sql)))

        expanded = [r for r in _flat(_diagnose(cli, sql, scope="expanded")) if r["edit_source"] == "expanded_row"]
        quoted = "power(x - 20, 2) <= 4"
        assert [(r["clause"], r["row"]) for r in expanded] == [(quoted, "1"), (quoted, "2")]

    @pytest.mark.parametrize("mode_cli", ["decidb_cli_gurobi"], indirect=["mode_cli"])
    def test_infeasible_strict_quadratic_requotes_typed_literal(self, mode_cli, oracle_solver):
        """I2.d regression: strict quadratic constraints must carry the user's typed
        literal through the quadratic builder too. `POWER(x,2) < 10` is enforced as
        `<= 9`, but the diagnosis should re-quote the edit against `< 10`,
        not expose the normalized `<= 9` row."""
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (VALUES (1,4)) t(id, lo) "
            "DECIDE x(INT) SUCH THAT POWER(x,2) < 10 AND x >= lo MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)

        # Over an INT x, `< 10` is `<= 9`, and its slack is whole with the square.
        x = Var("x")
        model = AnrModel([{"id": 1, "lo": 4}], [Decision("x")])
        square = Rows(
            lambda column, slack: [
                ("add_quadratic_constraint", {slack(0): -1.0}, {(column("x", 0),) * 2: 1.0}, "<=", 9.0)
            ]
        )
        knobs = [edit("POWER(x,2) < 10", square), data("x >= lo", lambda s: clause(ge(x, Col("lo") - s)))]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result))

    @pytest.mark.parametrize("mode_cli", ["decidb_cli_gurobi"], indirect=["mode_cli"])
    @pytest.mark.parametrize(
        "clause_text, written_op",
        [
            ("SUM(POWER(x - 5, 2)) <= 3", "SUM(POWER(x - 5, 2)) <= 3"),
            ("per (): norm(x - 5, 2) <= 3", "per (): norm(x - 5, 2) <= 3"),
            ("SUM(POWER(x - 5, 2)) < 3", "SUM(POWER(x - 5, 2)) < 3"),
        ],
    )
    def test_infeasible_quadratic_with_constant_echoes_written_bound(
        self, mode_cli, oracle_solver, clause_text, written_op
    ):
        """A quadratic clause whose body has a constant (`(x - 5)^2` expands to `x^2 - 10x + 25`)
        is built with that constant moved into its bound. The echo and the suggested change
        quote the bound the user typed, not the moved one, so pasting the suggestion back
        repairs the query. The `<` case covers the typed literal a strict bound re-quotes. `norm(e, 2)` is
        `SUM(POWER(e, 2))` (guide §6). Beside the editable floor `x >= 12` the least repair depends on whether the
        quadratic row's rms counts its quadratic coefficients, which the docs leave open, so E is not judged."""
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (VALUES (1), (2), (3)) t(id) "
            f"DECIDE x(INT) SUCH THAT x >= 12 AND {clause_text} MINIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)

        x = Var("x")
        model = AnrModel([{"id": i} for i in (1, 2, 3)], [Decision("x", lb=float("-inf"))])
        # Σ (x - 5)² = Σ x² - 10 Σ x + 75; `< 3` over INT x is `<= 2`.
        bound = (3.0 if written_op.endswith("<= 3") else 2.0) - 75.0
        squares = Rows(
            lambda column, slack: [
                (
                    "add_quadratic_constraint",
                    {**{column("x", i): -10.0 for i in range(3)}, slack(0): -1.0},
                    {(column("x", i),) * 2: 1.0 for i in range(3)},
                    "<=",
                    bound,
                )
            ]
        )
        knobs = [edit("x >= 12", lambda s: clause(ge(x, 12 - s))), edit(written_op, squares)]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result), edit_budget=False)

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    @pytest.mark.parametrize(
        "decision, other_clause, op, bad_edit",
        [("INT", "x >= 12 AND ", "<", "above"), ("BOOL", "", ">", "below")],
    )
    def test_infeasible_strict_linear_with_constant_echoes_written_bound(
        self, mode_cli, oracle_solver, decision, other_clause, op, bad_edit
    ):
        """A strict bound over a body with a constant (`SUM(x - 5) < 3`) is built with that constant
        moved into its bound and a step onto the integer lattice. The echo and the suggested change
        quote the typed literal 3, so pasting the suggestion back repairs the query."""
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (VALUES (1), (2), (3)) t(id) "
            f"DECIDE x({decision}) SUCH THAT {other_clause}SUM(x - 5) {op} 3 MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)

        x = Var("x")
        compare = lt if op == "<" else gt
        knobs = [
            edit(
                f"SUM(x - 5) {op} 3",
                lambda s: clause(compare(reduce("sum", x - 5), 3 + s if op == "<" else 3 - s), per=GLOBAL),
            )
        ]
        if decision == "INT":
            model = AnrModel([{"id": i} for i in (1, 2, 3)], [Decision("x", lb=float("-inf"))])
            knobs.append(edit("x >= 12", lambda s: clause(ge(x, 12 - s))))
        else:
            model = AnrModel([{"id": i} for i in (1, 2, 3)], [Decision("x", var_type=VarType.BINARY)])
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result))

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_ne_prefers_loosen_over_drop(self, mode_cli, oracle_solver):
        """I4 prefer-loosen: `<>` is remove-only, and I4 now offers a removal dial for it,
        but dropping is the last resort (the removal tier is minimized first). The conflict
        `x <> 5 AND 5 <= x <= 5` can be fixed either by dropping the `<>` or by loosening an
        editable bound, so the engine loosens the bound and never drops."""
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (VALUES (1)) t(id) "
            "DECIDE x(INT) SUCH THAT x <> 5 AND x >= 5 AND x <= 5 MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)

        x = Var("x")
        model = AnrModel([{"id": 1}], [Decision("x", lb=float("-inf"))])
        knobs = [
            drop("x <> 5", lambda s: clause(ne(x, 5))),
            edit("x >= 5", lambda s: clause(ge(x, 5 - s))),
            edit("x <= 5", lambda s: clause(le(x, 5 + s))),
        ]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result))

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_lexicographic_removal_vs_large_loosen(self, mode_cli, oracle_solver):
        """T2: a huge editable loosening still beats dropping `<>`. The old weighted
        ladder could prefer DROP because 1e6 < 10000000; lexicographic repair keeps the
        removal count at zero whenever a source-literal loosening can restore feasibility."""
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (VALUES (1,5)) t(id, lo) "
            "DECIDE x(INT) SUCH THAT x <> 5 AND x >= lo "
            "AND 10000000*x <= 50000000 MINIMIZE SUM(x)"
        )
        # The repair model keeps the one-decision rows as rows, so its coefficient of 1e7 is a number of the model;
        # the edited query folds that row into a bound on `x`.
        result = _diagnose(cli, sql, expect_number_range=True)

        x = Var("x")
        model = AnrModel([{"id": 1, "lo": 5}], [Decision("x")])
        knobs = [
            drop("x <> 5", lambda s: clause(ne(x, 5))),
            data("x >= lo", lambda s: clause(ge(x, Col("lo") - s))),
            edit("10000000*x <= 50000000", lambda s: clause(le(10000000 * x, 50000000 + s))),
        ]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result))

    @pytest.mark.parametrize(
        "objective, expected_drop",
        [
            ("MINIMIZE SUM(x)", "x <> 0"),
            ("MAXIMIZE SUM(x)", "x <> 1"),
        ],
    )
    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_ne_must_drop_reports_objective_best_drop(
        self, mode_cli, oracle_solver, objective, expected_drop
    ):
        """T4: `x <> 0 AND x <> 1` on a BOOLEAN must drop exactly one `<>`, and stage 2
        chooses the objective-best minimum-cardinality DROP set rather than freezing the
        stage-1 arbitrary choice: `x <> 0` under MINIMIZE (pins x=0), `x <> 1` under
        MAXIMIZE (pins x=1). The reported objective is the enumerated optimum of the fixed query, printed as a
        whole number."""
        cli = mode_cli
        sql = "SELECT x FROM (VALUES (1)) t(id) " f"DECIDE x(BOOL) SUCH THAT x <> 0 AND x <> 1 {objective}"
        result = _diagnose(cli, sql)

        rows = _rows(result)
        assert {r["state"] for r in rows} == {"infeasible"}
        _not_equal_pair_drops(("x",)).judge(oracle_solver, sql, _flat(result))
        drops = [r for r in rows if r["attribute"] == "edit_kind" and r["value"] == "drop"]
        dropped = drops[0]["subject"]
        assert dropped == expected_drop
        reported = _attrs(rows, "model", "NULL")["achievable_objective"]
        expected = _enumerated_optimum(
            {"x": range(2)},
            lambda a: all(a["x"] != v for v in (0, 1) if f"x <> {v}" != dropped),
            lambda a: a["x"],
            objective.startswith("MAXIMIZE"),
        )
        assert reported == f"{expected:g}"

    @pytest.mark.parametrize(
        "objective, expected_drop",
        [
            pytest.param("MINIMIZE SUM(x)", "SUM(x) <> 0", id="MINIMIZE SUM(x)-sum(x) <> 0"),
            pytest.param("MAXIMIZE SUM(x)", "SUM(x) <> 1", id="MAXIMIZE SUM(x)-sum(x) <> 1"),
        ],
    )
    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_aggregate_ne_must_drop_is_named_and_objective_best(
        self, mode_cli, oracle_solver, objective, expected_drop
    ):
        """T4 plus I4 aggregate naming: aggregate `<>` indicators live in the global
        block, so the DROP must stay *named* while stage 2 chooses the objective-best
        minimum-cardinality aggregate DROP set. Objective is the enumerated optimum of the fixed query."""
        cli = mode_cli
        sql = "SELECT x FROM (VALUES (1)) t(id) " f"DECIDE x(BOOL) SUCH THAT SUM(x) <> 0 AND SUM(x) <> 1 {objective}"
        result = _diagnose(cli, sql)

        x = Var("x")
        model = AnrModel([{"id": 1}], [Decision("x", var_type=VarType.BINARY)])
        knobs = [drop(f"SUM(x) <> {v}", lambda s, v=v: clause(ne(reduce("sum", x), v), per=GLOBAL)) for v in (0, 1)]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result))
        rows = _rows(result)
        (dropped,) = [r["subject"] for r in rows if r["attribute"] == "edit_kind" and r["value"] == "drop"]
        assert dropped == expected_drop
        reported = _attrs(rows, "model", "NULL")["achievable_objective"]
        # One row: SUM(x) is x.
        expected = _enumerated_optimum(
            {"x": range(2)},
            lambda a: all(a["x"] != v for v in (0, 1) if f"SUM(x) <> {v}" != dropped),
            lambda a: a["x"],
            objective.startswith("MAXIMIZE"),
        )
        assert reported == f"{expected:g}"

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_objective_indifferent_drop_tie_is_solver_agnostic(self, mode_cli, oracle_solver):
        """T4 tie-break — solver-agnostic determinism when the objective is *indifferent*
        between two equally-minimal DROP sets. The conflict is on `x` (`x <> 0 AND x <> 1`
        on a BOOLEAN), but the objective only involves the free `y`, so stage 2 has no
        objective reason to prefer either `<>` — the achievable objective is 5 whichever is
        dropped. Without a tie-break Gurobi and HiGHS name *different* clauses; the stage-2b
        source-order tie-break makes both drop the earliest-declared `x <> 0`. Asserting the
        SAME clause on both backends is the solver-agnosticism guarantee.

        (Stage 1 has no objective, so its arbitrary pick cannot be forced from SQL; that both
        backends — which seed stage 1 differently — report the same objective-best drop is the
        available evidence that stage 2, not stage 1, selects what is reported.)"""
        cli = mode_cli
        sql = (
            "SELECT x, y FROM (VALUES (1)) t(id) "
            "DECIDE x(BOOL), y(INT) SUCH THAT x <> 0 AND x <> 1 AND y <= 5 "
            "MAXIMIZE SUM(y)"
        )
        result = _diagnose(cli, sql)

        x, y = Var("x"), Var("y")
        model = AnrModel([{"id": 1}], [Decision("x", var_type=VarType.BINARY), Decision("y")])
        knobs = [
            drop("x <> 0", lambda s: clause(ne(x, 0))),
            drop("x <> 1", lambda s: clause(ne(x, 1))),
            edit("y <= 5", lambda s: clause(le(y, 5 + s))),
        ]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result))
        rows = _rows(result)
        drops = [r for r in rows if r["attribute"] == "edit_kind" and r["value"] == "drop"]
        assert drops[0]["subject"] == "x <> 0", rows  # earliest-declared, both backends
        reported = _attrs(rows, "model", "NULL")["achievable_objective"]
        # The fixed query keeps `x <> 1 AND y <= 5`; y is an INT, 0 at least.
        expected = _enumerated_optimum(
            {"x": range(2), "y": range(6)}, lambda a: a["x"] != 1 and a["y"] <= 5, lambda a: a["y"], True
        )
        assert reported == f"{expected:g}"

    @pytest.mark.parametrize(
        "objective, expected_drops",
        [
            ("MINIMIZE SUM(x) + SUM(y)", ["x <> 0", "y <> 0"]),
            ("MAXIMIZE SUM(x) + SUM(y)", ["x <> 1", "y <> 1"]),
        ],
    )
    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_must_drop_multiple_reports_objective_best_set(
        self, mode_cli, oracle_solver, objective, expected_drops
    ):
        """T4 at cardinality > 1 — the objective-best *set*, not just a single drop. Two
        independent BOOLEANs, each with a contradictory `<> 0 AND <> 1`, so the only fix is
        to drop exactly one `<>` per variable (minimum cardinality 2). Stage 2 picks the
        objective-best drop per variable: `<> 0` under MINIMIZE (pins each to 0), `<> 1`
        under MAXIMIZE (pins each to 1). Objective is the enumerated optimum of the fixed query."""
        cli = mode_cli
        sql = (
            "SELECT x, y FROM (VALUES (1)) t(id) "
            "DECIDE x(BOOL), y(BOOL) SUCH THAT "
            f"x <> 0 AND x <> 1 AND y <> 0 AND y <> 1 {objective}"
        )
        result = _diagnose(cli, sql)

        _not_equal_pair_drops(("x", "y")).judge(oracle_solver, sql, _flat(result))
        rows = _rows(result)
        drops = sorted(r["subject"] for r in rows if r["attribute"] == "edit_kind" and r["value"] == "drop")
        assert drops == sorted(expected_drops), rows  # objective-best per var
        reported = _attrs(rows, "model", "NULL")["achievable_objective"]
        expected = _enumerated_optimum(
            {"x": range(2), "y": range(2)},
            lambda a: all(a[n] != v for n in ("x", "y") for v in (0, 1) if f"{n} <> {v}" not in drops),
            lambda a: a["x"] + a["y"],
            objective.startswith("MAXIMIZE"),
        )
        assert reported == f"{expected:g}"

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    @pytest.mark.parametrize("domain", ["(2)", "(2, 3)"])
    @pytest.mark.parametrize("when", ["", "when id = 1: "])
    def test_infeasible_in_formulation_is_one_atomic_drop(self, mode_cli, oracle_solver, domain, when):
        """Singleton, multi-value, negative, and when-scoped IN formulations are
        source-level remove-only groups. Cardinality/linking/folded-floor rows never
        surface separately and always disappear together."""
        cli = mode_cli
        quoted = f"{when}b IN {domain}"
        sql = (
            "SELECT id, b FROM (VALUES (1)) t(id) DECIDE b(BOOL) " f"SUCH THAT SUM(b) >= 0 AND {quoted} MAXIMIZE SUM(b)"
        )
        result = _diagnose(cli, sql)
        assert not _errors(result), result.stderr
        rows = _rows(result)
        b = Var("b")
        model = AnrModel([{"id": 1}], [Decision("b", var_type=VarType.BINARY)])
        values = [int(v) for v in domain.strip("()").split(",")]
        knobs = [
            edit("SUM(b) >= 0", lambda s: clause(ge(reduce("sum", b), 0 - s), per=GLOBAL)),
            drop(quoted, _member("b", values)),
        ]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result))
        # The fixed query keeps `SUM(b) >= 0` over one BOOL b.
        expected = _enumerated_optimum({"b": range(2)}, lambda a: a["b"] >= 0, lambda a: a["b"], True)
        assert float(_attrs(rows, "model", "NULL")["achievable_objective"]) == pytest.approx(expected)

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_negative_in_group_participates_in_atomic_choice(self, mode_cli, oracle_solver):
        """A negative IN formulation (including its folded floor) is one candidate.
        Against a disjoint positive IN, MAXIMIZE selects dropping the negative clause. An `IN` states the decision's
        domain, so `x` is signed here."""
        cli = mode_cli
        negative = "x IN (-2, -3)"
        sql = "SELECT x FROM (VALUES (1)) t(id) DECIDE x(INT) " f"SUCH THAT {negative} AND x IN (1, 2) MAXIMIZE SUM(x)"
        result = _diagnose(cli, sql)
        assert not _errors(result), result.stderr
        model = AnrModel([{"id": 1}], [Decision("x", lb=float("-inf"))])
        knobs = [drop(negative, _member("x", [-2, -3])), drop("x IN (1, 2)", _member("x", [1, 2]))]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result))
        assert _clause_edits(_rows(result)) == [{"subject": negative, "edit_kind": "drop"}], result.stdout

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    @pytest.mark.parametrize(
        "quoted, compare, bound",
        [
            ("norm(b, 0, 10) >= 2", ge, 2),
            ("norm(b, 0) = 2", eq, 2),
            ("norm(b, 0, 10) <= -1", le, -1),
        ],
    )
    def test_infeasible_l0_formulation_is_one_atomic_drop(self, mode_cli, oracle_solver, quoted, compare, bound):
        """Explicit/auto L0 and <=/>=/= outer comparisons drop the source clause,
        never one indicator/link/envelope row and never a LOOSEN amount. A BOOLEAN's nonzero count is its sum."""
        cli = mode_cli
        sql = "SELECT b FROM (VALUES (1)) t(id) DECIDE b(BOOL) " f"SUCH THAT SUM(b) >= 0 AND {quoted} MAXIMIZE SUM(b)"
        result = _diagnose(cli, sql)
        assert not _errors(result), result.stderr
        b = Var("b")
        model = AnrModel([{"id": 1}], [Decision("b", var_type=VarType.BINARY)])
        knobs = [
            edit("SUM(b) >= 0", lambda s: clause(ge(reduce("sum", b), 0 - s), per=GLOBAL)),
            drop(quoted, lambda s: clause(compare(reduce("sum", b), bound), per=GLOBAL)),
        ]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result))

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_objective_l0_is_not_removable(self, mode_cli, oracle_solver):
        """An L0 marker in the objective is not a constraint repair group: the model has none to drop."""
        cli = mode_cli
        sql = (
            "SELECT b FROM (VALUES (1)) t(id) DECIDE b(BOOL) "
            "SUCH THAT b <= 0 AND SUM(b) >= 1 MAXIMIZE norm(b, 0, 10)"
        )
        b = Var("b")
        model = AnrModel([{"id": 1}], [Decision("b", var_type=VarType.BINARY)])
        knobs = [
            edit("b <= 0", lambda s: clause(le(b, 0 + s))),
            edit("SUM(b) >= 1", lambda s: clause(ge(reduce("sum", b), 1 - s), per=GLOBAL)),
        ]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(_diagnose(cli, sql)))

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_l0_removal_survives_composed_minmax_extraction(self, mode_cli, oracle_solver):
        """A comparison containing L0 keeps one DROP identity when composed MIN/MAX
        extraction replaces the source tree with an execution-time auxiliary block. Over one row of BOOLEANs the
        count is `b` and the MAX is `x`."""
        cli = mode_cli
        quoted = "norm(b, 0, 10) + MAX(x) >= 3"
        sql = "SELECT b, x FROM (VALUES (1)) t(id) DECIDE b(BOOL), x(BOOL) " f"SUCH THAT {quoted} MAXIMIZE SUM(x)"
        result = _diagnose(cli, sql)
        assert not _errors(result), result.stderr
        b, x = Var("b"), Var("x")
        model = AnrModel([{"id": 1}], [Decision(n, var_type=VarType.BINARY) for n in ("b", "x")])
        Elastic(model, [drop(quoted, lambda s: clause(ge(b + x, 3)))]).judge(oracle_solver, sql, _flat(result))

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_prepared_l0_bilinear_removal_metadata_survives_replay(self, mode_cli):
        """The serialized BilinearLinkSpec keeps source/removal provenance for the
        execution-time McCormick descendants inside an L0 group."""
        cli = mode_cli
        sql = (
            "SELECT b, x FROM (VALUES (1)) t(id) DECIDE b(BOOL), x(INT) "
            "SUCH THAT x <= 1 AND norm(b * x, 0, 10) >= 2 MAXIMIZE SUM(x)"
        )
        out = cli.execute_script(
            ".mode csv\n" f"PREPARE atomic_drop AS DIAGNOSE {sql};\n" "EXECUTE atomic_drop;\n" "EXECUTE atomic_drop;\n"
        )
        assert not _errors(out), out.stderr
        assert out.stdout.count("remove this clause") == 2, out.stdout

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_removal_bigm_pragma_is_gone(self, mode_cli):
        """Exact grouped omission has no diagnostic Big-M to tune."""
        cli = mode_cli
        out = cli.execute_script("PRAGMA diagnose_decide_removal_bigm=1e7;\nSELECT 1;\n")
        assert_error_text(out.stderr, kind="Catalog Error", at="diagnose_decide_removal_bigm")

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_slack_scope_pragma_validation(self, mode_cli):
        """T3: the slack-scope pragma accepts only query|expanded (case-insensitive,
        normalized to lowercase), and rejects anything else at SET time."""
        cli = mode_cli
        # Valid values normalize to lowercase.
        ok = cli.execute_script(
            ".mode csv\n"
            "PRAGMA diagnose_decide_infeasible_slack_scope='EXPANDED';\n"
            "SELECT current_setting('diagnose_decide_infeasible_slack_scope') AS s;\n"
        )
        assert "expanded" in ok.stdout
        # An unknown value is rejected at SET time.
        bad = cli.execute_script("PRAGMA diagnose_decide_infeasible_slack_scope='bogus';\nSELECT 1;\n")
        assert_error_text(bad.stderr, kind="Invalid Input Error", at="bogus")

    @pytest.mark.parametrize("mode_cli", ["decidb_cli_gurobi"], indirect=["mode_cli"])
    def test_infeasible_mccormick_rows_stay_rigid(self, mode_cli, oracle_solver):
        """I2.e: McCormick bilinear-link rows (STRUCTURAL) are rigid. A bilinear conflict
        (`x*y <= 1 AND x >= 5 AND y >= 5`) is resolved by loosening a user bound; no slack
        attaches to the synthesized link rows, which are no clause of the model. Bilinear is Gurobi-only here."""
        cli = mode_cli
        sql = (
            "SELECT id, x, y FROM (VALUES (1)) t(id) "
            "DECIDE x(REAL), y(REAL) SUCH THAT x * y <= 1 AND x >= 5 AND y >= 5 "
            "MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)

        x, y = Var("x"), Var("y")
        model = AnrModel([{"id": 1}], [Decision(n, var_type=VarType.CONTINUOUS, lb=float("-inf")) for n in ("x", "y")])
        product = Rows(
            lambda column, slack: [
                ("add_quadratic_constraint", {slack(0): -1.0}, {(column("x", 0), column("y", 0)): 1.0}, "<=", 1.0)
            ]
        )
        knobs = [
            edit("x * y <= 1", product),
            edit("x >= 5", lambda s: clause(ge(x, 5 - s))),
            edit("y >= 5", lambda s: clause(ge(y, 5 - s))),
        ]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result))

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_infeasible_without_the_prefix_reports_only_its_state(self, mode_cli):
        """The same infeasible query, unprefixed: the plain state, no clause, no repair,
        and no second solve to find one."""
        cli = mode_cli
        sql = "SELECT x FROM (VALUES (1)) t(id) " "DECIDE x(REAL) SUCH THAT x <= 5 AND 2 * x >= 30 MAXIMIZE SUM(x)"
        result = cli.execute_script(f".mode csv\n{sql};\n")
        err = result.stderr.lower()
        assert re.search(INFEASIBLE, result.stderr)
        assert "x <= 15" not in err
        assert not list(csv.DictReader(io.StringIO(result.stdout)))

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    @pytest.mark.parametrize(
        "conflict",
        [
            # A hard MAX: one class's `x * c` must reach 30, and `x <= c` caps it at 16.
            "x <= c AND max(x * c) >= 30",
            # A hard MIN: one class's `x * c` must fall to 3, and `x >= c` holds it at 4 or more.
            "x >= c AND x <= 9 AND min(x * c) <= 3",
        ],
        ids=["max", "min"],
    )
    def test_hard_min_max_over_a_keyed_decision_repairs(self, mode_cli, oracle_solver, conflict):
        """A hard MIN/MAX over a decision declared `per g:` (one instance per class, its members the class's rows):
        DIAGNOSE reports the least edit."""
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (VALUES (1, 'a', 2), (2, 'a', 2), (3, 'b', 4)) t(id, g, c) "
            f"DECIDE per g: x(INT) SUCH THAT {conflict} MAXIMIZE SUM(x)"
        )
        x = Var("x")
        model = AnrModel(
            [{"id": i, "g": g, "c": c} for i, g, c in ((1, "a", 2), (2, "a", 2), (3, "b", 4))],
            [Decision("x", key=("g",))],
        )
        if conflict.startswith("x <= c"):
            knobs = [
                data("x <= c", lambda s: clause(le(x, Col("c") + s))),
                edit("max(x * c) >= 30", lambda s: clause(ge(reduce("max", x * Col("c")), 30 - s), per=GLOBAL)),
            ]
        else:
            knobs = [
                data("x >= c", lambda s: clause(ge(x, Col("c") - s))),
                edit("x <= 9", lambda s: clause(le(x, 9 + s))),
                edit("min(x * c) <= 3", lambda s: clause(le(reduce("min", x * Col("c")), 3 + s), per=GLOBAL)),
            ]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(_diagnose(cli, sql)))


class TestInfeasibleHeadlineAndRendering:
    """The diagnosis names the relevant clause, and clause labels read in the user's SQL
    terms — an ungrouped SUM folds back to `SUM(...)` (not `x + x + x`), and a `<>` drops
    its implicit CAST/parens."""

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_one_problem_clause_is_named(self, mode_cli, oracle_solver):
        """A loosen fix names exactly the clause it applies to. The written floor 10 replaces the default one (D41),
        so either bound can take the 5; stage 2 picks the cap, the edit that raises the objective."""
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (VALUES (1),(2),(3)) t(id) " "DECIDE x(INT) SUCH THAT x >= 10 AND x <= 5 MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)
        x = Var("x")
        model = AnrModel([{"id": i} for i in (1, 2, 3)], [Decision("x", lb=float("-inf"))])
        knobs = [edit("x >= 10", lambda s: clause(ge(x, 10 - s))), edit("x <= 5", lambda s: clause(le(x, 5 + s)))]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result))
        assert [e["subject"] for e in _clause_edits(_rows(result))] == ["x <= 5"], result.stdout

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_ungrouped_sum_folds_in_clause_and_change(self, mode_cli, oracle_solver):
        """An ungrouped `SUM(x) >= K` renders as `SUM(x)`, in both the finding's clause
        and its suggested change — never the row-expanded `x + x + x`."""
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (VALUES (1),(2),(3)) t(id) " "DECIDE x(BOOL) SUCH THAT SUM(x) >= 999999 MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)
        _sum_floor(3, 999999).judge(oracle_solver, sql, _flat(result))
        assert "x + x" not in result.stdout

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_ungrouped_weighted_sum_folds_with_uniform_coeff(self, mode_cli, oracle_solver):
        """A uniform-valued data coefficient keeps the written `SUM(x * w)` source
        expression (never a raw `x + x` fan-out). The infeasibility is repaired by a
        single objective-preserving edit: loosen the budget so one `x` can be
        chosen. Before the boolean singleton-row-folding fix, `x` was
        wrongly pinned to 0 (the budget `<= -1` folded `x <= -0.2`), which forced a
        degenerate two-clause objective-0 fix; the bound fix now lets stage 2 keep the
        floor and reach objective 1 with one edit, which costs the same as the two-clause fix under the
        scale-normalized weights."""
        cli = mode_cli
        sql = (
            "SELECT id, w, x FROM (VALUES (1,5),(2,5),(3,5)) t(id,w) "
            "DECIDE x(BOOL) SUCH THAT SUM(x) >= 1 AND SUM(x * w) <= -1 MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)
        rows = _rows(result)
        x = Var("x")
        model = AnrModel([{"id": i, "w": 5} for i in (1, 2, 3)], [Decision("x", var_type=VarType.BINARY)])
        written = {
            "SUM(x) >= 1": lambda s: clause(ge(reduce("sum", x), 1 - s), per=GLOBAL),
            "SUM(x * w) <= -1": lambda s: clause(le(reduce("sum", x * Col("w")), -1 + s), per=GLOBAL),
        }
        Elastic(model, [edit(text, state) for text, state in written.items()]).judge(oracle_solver, sql, _flat(result))
        maximize = Objective(ObjSense.MAXIMIZE, reduce("sum", x))
        repaired = model.solve(oracle_solver, _repaired(written, _clause_edits(rows)), maximize)
        _assert_is_optimum(_attrs(rows, "model", "NULL")["achievable_objective"], repaired)
        assert "x + x" not in result.stdout
        # The single objective-preserving fix loosens only the budget clause.
        assert [e["subject"] for e in _clause_edits(rows)] == ["SUM(x * w) <= -1"], rows

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_data_weighted_sum_renders_symbolic_column(self, mode_cli, oracle_solver):
        """A data-VARYING weighted SUM `SUM(x * p)` has no single literal coefficient to
        quote, but the binder carries the coefficient column name `p` through to the
        diagnosis, so the clause renders symbolically as `SUM(x * p)` instead of dumping
        the per-row numeric fan-out (`10*x + 20*x + 30*x`)."""
        cli = mode_cli
        sql = (
            "SELECT id, p, x FROM (VALUES (1,10),(2,20),(3,30)) t(id,p) "
            "DECIDE x(BOOL) SUCH THAT SUM(x) >= 3 AND SUM(x * p) <= 5 MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)
        x = Var("x")
        model = AnrModel([{"id": i, "p": 10 * i} for i in (1, 2, 3)], [Decision("x", var_type=VarType.BINARY)])
        knobs = [
            edit("SUM(x) >= 3", lambda s: clause(ge(reduce("sum", x), 3 - s), per=GLOBAL)),
            edit("SUM(x * p) <= 5", lambda s: clause(le(reduce("sum", x * Col("p")), 5 + s), per=GLOBAL)),
        ]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result))
        # The symbolic column name replaces the raw per-row numeric fan-out.
        assert "10*x" not in result.stdout
        assert "20*x" not in result.stdout

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_ne_drop_label_is_clean(self, mode_cli, oracle_solver):
        """A dropped `<>` reads `x <> 1` — the binder's implicit CAST and the wrapping
        parens are stripped — in the finding's clause, which the judge holds to the clause as written."""
        cli = mode_cli
        sql = "SELECT x FROM (VALUES (1)) t(id) " "DECIDE x(BOOL) SUCH THAT x <> 0 AND x <> 1 MINIMIZE SUM(x)"
        _not_equal_pair_drops(("x",)).judge(oracle_solver, sql, _flat(_diagnose(cli, sql)))

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_three_edits_are_all_reported(self, mode_cli, oracle_solver):
        """Multiple actionable edits point to all problem clauses without implying that
        any one clause alone is sufficient. Each cap ties with its floor (D41 makes the floor editable); stage 2
        picks the caps, which raise the objective."""
        cli = mode_cli
        sql = (
            "SELECT id,x,y,z FROM (VALUES (1)) t(id) "
            "DECIDE x(REAL),y(REAL),z(REAL) "
            "SUCH THAT x<=1 AND x>=5 AND y<=1 AND y>=5 AND z<=1 AND z>=5 MAXIMIZE SUM(x+y+z)"
        )
        result = _diagnose(cli, sql)
        names = ("x", "y", "z")
        model = AnrModel([{"id": 1}], [Decision(n, var_type=VarType.CONTINUOUS, lb=float("-inf")) for n in names])
        knobs = [
            knob
            for n in names
            for knob in (
                edit(f"{n} <= 1", lambda s, n=n: clause(le(Var(n), 1 + s))),
                edit(f"{n} >= 5", lambda s, n=n: clause(ge(Var(n), 5 - s))),
            )
        ]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result))
        # All three problem clauses are named, none implied sufficient on its own.
        assert sorted(e["subject"] for e in _clause_edits(_rows(result))) == ["x <= 1", "y <= 1", "z <= 1"]

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_large_magnitude_suggestion_is_exact(self, mode_cli, oracle_solver):
        """A large integer bound is reported exactly — significant-figure rounding used to
        mangle `x <= 1234567890` into `x <= 1234570001`. The cap ties with the floor; stage 2 picks the cap."""
        cli = mode_cli
        sql = (
            "SELECT id,x FROM (VALUES (1)) t(id) " "DECIDE x(REAL) SUCH THAT x <= 1 AND x >= 1234567890 MAXIMIZE SUM(x)"
        )
        # The bound 1234567890 is under the threshold for a bound; the repair model's own coefficients are not.
        result = _diagnose(cli, sql, expect_number_range=True)
        x = Var("x")
        model = AnrModel([{"id": 1}], [Decision("x", var_type=VarType.CONTINUOUS, lb=float("-inf"))])
        knobs = [
            edit("x <= 1", lambda s: clause(le(x, 1 + s))),
            edit("x >= 1234567890", lambda s: clause(ge(x, 1234567890 - s))),
        ]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result))
        assert [e["subject"] for e in _clause_edits(_rows(result))] == ["x <= 1"], result.stdout

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_repair_amount_is_never_rounded_below_the_gap(self, mode_cli, oracle_solver):
        """A gap of 1000000.34 is not reported as 1000000: the repair at its printed amount must still be feasible.
        An amount in the millions prints whole, so it reads outward."""
        cli = mode_cli
        sql = (
            "SELECT id,x FROM (VALUES (1)) t(id) "
            "DECIDE x(REAL) SUCH THAT x <= 1000000.16 AND SUM(x) >= 2000000.5 MAXIMIZE SUM(x)"
        )
        x = Var("x")
        model = AnrModel([{"id": 1}], [Decision("x", var_type=VarType.CONTINUOUS)])
        knobs = [
            edit("x <= 1000000.16", lambda s: clause(le(x, 1000000.16 + s))),
            edit("SUM(x) >= 2000000.5", lambda s: clause(ge(reduce("sum", x), 2000000.5 - s), per=GLOBAL)),
        ]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(_diagnose(cli, sql)))

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_composed_minmax_clause_is_named(self, mode_cli, oracle_solver):
        """A3 — the composed MIN/MAX outer pin is a constraint over an internal global
        z variable; the z carries its user source text (`MAX(x)`) so the diagnosis
        renders `SUM(x) + MAX(x) <= -1`, never an internal column name like `col3` —
        in both the finding's clause and its suggested change."""
        cli = mode_cli
        sql = (
            "SELECT x FROM (VALUES (1),(2),(3)) t(id) " "DECIDE x(INT) SUCH THAT MAX(x) + SUM(x) <= -1 MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)
        x = Var("x")
        model = AnrModel([{"id": i} for i in (1, 2, 3)], [Decision("x")])
        cap = lambda s: clause(le(reduce("max", x) + reduce("sum", x), -1 + s), per=GLOBAL)
        Elastic(model, [edit("MAX(x) + SUM(x) <= -1", cap)]).judge(oracle_solver, sql, _flat(result))
        # No internal column name anywhere a user reads.
        for text in (result.stdout, result.stderr):
            assert not re.search(r"\bcol\d+\b", text), text

    # `c` differs per row (0 / 100) INSIDE the extremum, so the closing Big-M is the
    # family's Span (110) rather than its BigM (10). That gap is what made the internal
    # row ~11x cheaper to blame than any clause the user wrote; the test above cannot
    # see it, because `MAX(x)` has no data column and there Span == BigM.
    _COMPOSED_DATA_SQL = (
        "SELECT id, x, x * v AS contrib FROM (VALUES (1, 1.0, 0.0), (2, 2.0, 100.0)) t(id, v, c) "
        "DECIDE x(REAL) "
        "SUCH THAT x >= 0 AND x <= 10 AND SUM(x) >= 19 AND MIN(x + c) + SUM(x) <= 22 "
        "MAXIMIZE SUM(x * v)"
    )

    @staticmethod
    def _composed_oracle(minimum, weight):
        """`_COMPOSED_DATA_SQL`, its MIN written as `minimum` (`weight * MIN(x + c)`), for the language oracle: its
        model, its clauses as written, and its objective."""
        x = Var("x")
        model = AnrModel(
            [{"id": 1, "v": 1.0, "c": 0.0}, {"id": 2, "v": 2.0, "c": 100.0}],
            [Decision("x", var_type=VarType.CONTINUOUS, lb=float("-inf"))],
        )
        written = {
            "x >= 0": lambda d: clause(ge(x, 0 - d)),
            "x <= 10": lambda d: clause(le(x, 10 + d)),
            "SUM(x) >= 19": lambda d: clause(ge(reduce("sum", x), 19 - d)),
            f"{minimum} + SUM(x) <= 22": lambda d: clause(
                le(weight * reduce("min", x + Col("c")) + reduce("sum", x), 22 + d)
            ),
        }
        return model, written, Objective(ObjSense.MAXIMIZE, reduce("sum", x * Col("v")))

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_composed_minmax_never_blames_its_own_big_m(self, mode_cli, oracle_solver):
        """A composed MIN/MAX lowers to an envelope, closing rows and an outer row. Only
        the outer row is the user's clause; the closing rows encode `z = MIN(...)`, carry
        the Big-M, and used to be marked loosenable, so the engine blamed one and printed
        `MIN((x + c)) - x - 110*MIN((x + c)) >= -110` — a string appearing nowhere in the
        query, with `edit_source=source_literal` asserting the user had typed it."""
        cli = mode_cli
        sql = self._COMPOSED_DATA_SQL
        result = _diagnose(cli, sql)
        rows = _rows(result)
        # The blamed clause is one the user wrote: the judge holds each finding to a clause of the model.
        model, written, maximize = self._composed_oracle("MIN(x + c)", 1.0)
        Elastic(model, [edit(text, state) for text, state in written.items()]).judge(oracle_solver, sql, _flat(result))

        reported = _attrs(rows, "model", "NULL")["achievable_objective"]
        clauses = _repaired(written, _clause_edits(rows))
        _assert_repair_reaches(
            cli,
            _edited_sql(sql, rows),
            reported,
            model.solve(oracle_solver, clauses, maximize),
            lambda answer: judge_language(model, answer, clauses, maximize),
        )

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_composed_minmax_repair_is_in_the_users_units(self, mode_cli, oracle_solver):
        """The number, not the name. Slack on a closing row is measured in the auxiliary's
        units; the user's bound moves by that slack times the coefficient `z` carries in
        the outer row. With `3*MIN(...)` the two differ by 3 — the engine reported 8 where
        the real repair is 24, and `<= 30` re-solved to infeasible. Blaming the outer row
        instead puts the slack on the user's bound directly, factor 1 by construction.

        The judge holds the amount to the elastic program in the user's units, so an amount in the wrong units fails
        here even when the clause it names is perfectly correct."""
        cli = mode_cli
        sql = (
            "SELECT id, x, x * v AS contrib FROM (VALUES (1, 1.0, 0.0), (2, 2.0, 100.0)) t(id, v, c) "
            "DECIDE x(REAL) "
            "SUCH THAT x >= 0 AND x <= 10 AND SUM(x) >= 19 AND 3*MIN(x + c) + SUM(x) <= 22 "
            "MAXIMIZE SUM(x * v)"
        )
        result = _diagnose(cli, sql)
        rows = _rows(result)
        model, written, maximize = self._composed_oracle("3*MIN(x + c)", 3.0)
        Elastic(model, [edit(text, state) for text, state in written.items()]).judge(oracle_solver, sql, _flat(result))

        reported = _attrs(rows, "model", "NULL")["achievable_objective"]
        clauses = _repaired(written, _clause_edits(rows))
        _assert_repair_reaches(
            cli,
            _edited_sql(sql, rows),
            reported,
            model.solve(oracle_solver, clauses, maximize),
            lambda answer: judge_language(model, answer, clauses, maximize),
        )

    def test_composed_minmax_advice_does_not_depend_on_the_backend(
        self, request, decidb_cli_highs, decidb_cli_gurobi, oracle_solver
    ):
        """Invariant 2 in its observable form. The two backends state MIN/MAX differently
        (native vs lowered), so they hand the elastic engine different row sets; any repair
        choice not fixed by a stated rule falls out differently and a user moving hosts is
        told to edit a different line of their own query."""
        sql = self._COMPOSED_DATA_SQL
        by_backend = {}
        for name, cli in (("highs", decidb_cli_highs), ("gurobi", decidb_cli_gurobi)):
            rows = _rows(_diagnose(cli, sql))
            by_backend[name] = {
                "edits": _clause_edits(rows),
                "achievable_objective": _attrs(rows, "model", "NULL").get("achievable_objective"),
            }
        assert_backends_agree(by_backend, "composed MIN/MAX over a data column")
        model, written, maximize = self._composed_oracle("MIN(x + c)", 1.0)
        repaired = model.solve(oracle_solver, _repaired(written, by_backend["gurobi"]["edits"]), maximize)
        _assert_is_optimum(by_backend["gurobi"]["achievable_objective"], repaired)


class TestEqualityBoundConflict:
    """Two per-row equality bounds on one variable must intersect (and conflict if
    contradictory), never resolve last-writer-wins to a wrong solution."""

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    @pytest.mark.parametrize("pair", ["x = 5 AND x = 10", "x = 10 AND x = 5"])
    def test_contradictory_equalities_are_infeasible(self, mode_cli, oracle_solver, pair):
        """A written `=` fixes the decision, so it replaces the default floor (D41)."""
        cli = mode_cli
        sql = f"SELECT id,x FROM (VALUES (1)) t(id) DECIDE x(REAL) SUCH THAT {pair} MAXIMIZE SUM(x)"
        x = Var("x")
        model = AnrModel([{"id": 1}], [Decision("x", var_type=VarType.CONTINUOUS, lb=float("-inf"))])
        knobs = [edit(f"x = {v}", lambda s, v=v: clause(eq(x, v + s))) for v in (5, 10)]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(_diagnose(cli, sql)))

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    @pytest.mark.parametrize("clause,expected", [("x = 5 AND x = 5", 5.0), ("x = -3", -3.0)])
    def test_consistent_equality_still_solves(self, mode_cli, clause, expected):
        """Regression guard: the intersect must not break a consistent (or explicitly
        negative) equality — both still solve to their value, no false infeasible."""
        cli = mode_cli
        sql = f"SELECT x FROM (VALUES (1)) t(id) DECIDE x(REAL) SUCH THAT {clause} MAXIMIZE SUM(x)"
        out = cli.execute_script(".mode csv\n" + sql + ";\n").stdout
        rows = list(csv.DictReader(io.StringIO(out)))
        assert len(rows) == 1 and float(rows[0]["x"]) == pytest.approx(expected)


class TestDegenerateCoefficientFreeRow:
    """A constraint that keeps no decision term at all (`SUM(0 * x) <= -1`, or
    `x - x <= -1` where the terms cancel) is still a user clause with a bound, so it
    is diagnosed like any other: named, and loosened to the nearest bound 0 can meet.

    Such a row used to be discarded at build time, taking the whole model with it —
    diagnosis then ran against a model that was never populated and aborted fatally.
    The row is now kept coefficient-free, and no backend is asked to load it.
    """

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    @pytest.mark.parametrize(
        "degenerate",
        [
            edit("SUM(0*x) <= -1", lambda s: clause(le(reduce("sum", 0 * Var("x")), -1 + s), per=GLOBAL)),
            edit("x - x <= -1", lambda s: clause(le(Var("x") - Var("x"), -1 + s))),
            edit("0*x >= 1", lambda s: clause(ge(0 * Var("x"), 1 - s))),
        ],
        ids=lambda knob: knob.text,
    )
    def test_degenerate_row_is_named_and_loosened(self, mode_cli, oracle_solver, degenerate):
        """The left side is 0 whatever x does, so the least change moves the bound to 0, the one value that admits
        it."""
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (VALUES (1), (2)) t(id) "
            f"DECIDE x(INT) SUCH THAT x <= 5 AND {degenerate.text} MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)

        assert "INTERNAL Error" not in result.stderr, result.stderr
        model = AnrModel([{"id": 1}, {"id": 2}], [Decision("x")])
        knobs = [edit("x <= 5", lambda s: clause(le(Var("x"), 5 + s))), degenerate]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result))

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_degenerate_row_does_not_mask_a_second_conflict(self, mode_cli, oracle_solver):
        """The degenerate row is repaired independently: a genuine conflict elsewhere
        in the same query is still found and reported alongside it."""
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (VALUES (1), (2)) t(id) "
            "DECIDE x(INT) SUCH THAT x <= 5 AND SUM(x) >= 100 AND SUM(0*x) <= -1 "
            "MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)

        x = Var("x")
        model = AnrModel([{"id": 1}, {"id": 2}], [Decision("x")])
        knobs = [
            edit("x <= 5", lambda s: clause(le(x, 5 + s))),
            edit("SUM(x) >= 100", lambda s: clause(ge(reduce("sum", x), 100 - s), per=GLOBAL)),
            edit("SUM(0*x) <= -1", lambda s: clause(le(reduce("sum", 0 * x), -1 + s), per=GLOBAL)),
        ]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result))


class TestUnreachableBound:
    """A bound no assignment can reach is named, and no edit is offered for it.

    `x >= inf` is infeasible on its own — no other clause is implicated, and no
    finite loosening closes the gap. The elastic engine cannot express that: it
    wires slack into the left side (`Ax - s <= b`), so `b` is never touched. Left
    to the solve it either saturated the slack at the internal 1e30 sentinel and
    handed back the user's own text as the "fix", or returned elastic-infeasible
    and named nothing at all. The verdict is now reached before the elastic model
    exists, so every shape names its clause and reports `unreachable_bound`
    instead of a suggested change.

    No backend reads such a model: it is answered infeasible before any solve
    (SolverModel::ProvesInfeasible), so every case runs on both backends.
    """

    _ROWS = "SELECT id, x FROM (VALUES (1), (2), (3)) t(id) "
    _INF_BACKENDS = ["decidb_cli_gurobi", "decidb_cli_highs"]

    @pytest.mark.parametrize("mode_cli", _INF_BACKENDS, indirect=["mode_cli"])
    @pytest.mark.parametrize(
        "clause,subject,verb",
        [
            # A bare per-row bound: the shape that used to quote 1e+30 back as the amount.
            ("x >= 1e1000::DOUBLE", "x >= inf", "lower"),
            # An aggregate bound: the shape that used to name nothing at all.
            ("SUM(x) >= 1e1000::DOUBLE", "SUM(x) >= inf", "lower"),
            # Hard MIN/MAX, both directions. These rows are stamped USER_MECHANISM (the
            # clause fans into Big-M rows), so they are found by tracing the row to a user
            # clause rather than by asking whether it is elastically editable. A bound at
            # minus infinity is out of reach from below, so it is raised.
            ("MIN(x) <= -1e1000::DOUBLE", "MIN(x) <= -inf", "raise"),
            ("MAX(x) >= 1e1000::DOUBLE", "MAX(x) >= inf", "lower"),
        ],
    )
    def test_unreachable_bound_names_its_clause_and_offers_no_edit(self, mode_cli, clause, subject, verb):
        cli = mode_cli
        sql = self._ROWS + f"DECIDE x(INT) SUCH THAT x >= 0 AND x <= 6 AND {clause} MAXIMIZE SUM(x)"
        result = _diagnose(cli, sql)

        rows = _rows(result)
        assert {r["state"] for r in rows} == {"infeasible"}
        # The clause is named, and named as the user wrote it.
        assert _attrs(rows, "clause", subject) == {"unreachable_bound": "true"}
        # The direction follows the bound: a bound too high is lowered, one too low raised.
        advice = [r["suggested_change"] for r in _flat(result) if r["clause"] == subject]
        assert advice == [f"{verb} this bound — no assignment can reach it"], advice
        # No edit is offered: there is no finite bound to suggest, and the old behavior
        # (suggesting the user's own text back) is what made this misleading.
        assert not [r for r in rows if r["attribute"] in ("edit_kind", "suggested_change", "amount")], rows
        # The generic "a fixed part of the query" fallback is wrong here — the conflict
        # is in a SUCH THAT clause — and must no longer be reached.
        assert not [r for r in rows if r["attribute"] == "elastic_infeasible"], rows

    @pytest.mark.parametrize("mode_cli", _INF_BACKENDS, indirect=["mode_cli"])
    def test_grouped_unreachable_bound_names_the_failing_group(self, mode_cli):
        """A per-group failure has to say WHICH group failed, not just which clause.

        `per g: min(x) by (g) <= max(cap) by (g)` is out of reach in group 0 only (cap -inf) and
        satisfiable in group 1. The clause alone sends the user looking through every
        group. The label was being dropped: a hard MIN/MAX whose bound no row can reach
        is re-emitted as ordinary per-row rows, and that emission site stamped the group
        key but passed an empty group label."""
        cli = mode_cli
        sql = (
            "WITH data AS ("
            "SELECT 0 AS g, -1e1000::DOUBLE AS cap UNION ALL "
            "SELECT 0, -1e1000::DOUBLE UNION ALL "
            "SELECT 1, 3.0 UNION ALL "
            "SELECT 1, 1.0) "
            "SELECT g, x FROM data DECIDE x(INT) "
            "SUCH THAT x >= 0 AND x <= 6 AND per g: min(x) by (g) <= max(cap) by (g) "
            "MAXIMIZE SUM(x)"
        )
        rows = _rows(_diagnose(cli, sql))
        assert {r["state"] for r in rows} == {"infeasible"}
        # The clause reads as the user wrote it, and the group is its own attribute
        # rather than a suffix baked into the clause text.
        assert _attrs(rows, "clause", "per g: min(x) by (g) <= -inf") == {
            "unreachable_bound": "true",
            "group": "g = 0",
        }
        # Group 1 is satisfiable and must not be implicated.
        assert not [r for r in rows if r["value"] == "g = 1" and r["attribute"] == "group"], rows

    @pytest.mark.parametrize("mode_cli", _INF_BACKENDS, indirect=["mode_cli"])
    def test_one_clause_over_many_rows_is_reported_once(self, mode_cli):
        """The clause fans into one model row per relation row, all rendering the same
        text. The user wrote one clause and must read one finding."""
        cli = mode_cli
        sql = self._ROWS + "DECIDE x(INT) SUCH THAT x <= 6 AND x >= 1e1000::DOUBLE MAXIMIZE SUM(x)"
        rows = _rows(_diagnose(cli, sql))
        assert [r["attribute"] for r in rows].count("unreachable_bound") == 1

    @pytest.mark.parametrize("mode_cli", _INF_BACKENDS, indirect=["mode_cli"])
    def test_every_unreachable_clause_is_named(self, mode_cli):
        """Two out-of-reach bounds are two independent findings; reporting only the
        first would send the user back for a second failure after fixing it."""
        cli = mode_cli
        sql = self._ROWS + (
            "DECIDE x(INT) SUCH THAT x <= 6 AND x >= 1e1000::DOUBLE " "AND SUM(x) >= 1e1000::DOUBLE MAXIMIZE SUM(x)"
        )
        rows = _rows(_diagnose(cli, sql))
        named = {r["subject"] for r in rows if r["attribute"] == "unreachable_bound"}
        assert named == {"x >= inf", "SUM(x) >= inf"}

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_a_vacuous_infinity_is_not_a_finding(self, mode_cli):
        """`x <= +inf` points the other way: it constrains nothing and can never be why
        a solve failed. The scan must not confuse "infinite" with "out of reach", or an
        unrelated conflict would be reported against a clause that admits everything."""
        cli = mode_cli
        sql = self._ROWS + (
            "DECIDE x(INT) SUCH THAT x <= 1e1000::DOUBLE AND x >= 0 "
            "AND SUM(x) >= 100 AND SUM(x) <= 5 MAXIMIZE SUM(x)"
        )
        rows = _rows(_diagnose(cli, sql))
        assert not [r for r in rows if r["attribute"] == "unreachable_bound"], rows
        # The real conflict is still diagnosed as an ordinary loosen edit.
        assert [r for r in rows if r["attribute"] == "edit_kind"], rows

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_a_finite_unreachable_bound_still_gets_an_edit(self, mode_cli):
        """Guard on the short-circuit's scope: only an infinite bound skips the elastic
        solve. A bound that is merely far out of reach is still repairable by loosening,
        and must keep its suggested change."""
        cli = mode_cli
        sql = self._ROWS + ("DECIDE x(INT) SUCH THAT x >= 0 AND x <= 6 AND SUM(x) >= 1000000000 " "MAXIMIZE SUM(x)")
        rows = _rows(_diagnose(cli, sql))
        assert not [r for r in rows if r["attribute"] == "unreachable_bound"], rows
        # Which clause the engine picks to loosen is its own policy; what matters here
        # is that a repairable conflict still produces a repair.
        edits = _clause_edits(rows)
        assert edits and all(e["edit_kind"] == "loosen" for e in edits), rows
        assert all(e.get("suggested_change") for e in edits), rows


class TestNativeConstructDiagnosis:
    """Diagnosis over a construct the backend states itself.

    Gurobi can be told `aux = MAX(t1, t2)` or `aux = |t|` directly, so those clauses
    reach the model as a general (or, for `<>`, an indicator) constraint instead of
    Big-M rows. Every one of those queries is diagnosable — the user's own clause
    still has a row — but until this class none of them was covered, and the gap hid
    a real defect.

    **The defect.** The elastic engine folds the rows of one clause into a single
    shared slack, grouping them by `repair_group_id`. Singleton-row bounds (`y <= 2`, which
    is stored as a column box, not a row) are re-emitted as slackable rows at diagnosis
    time under freshly minted ids, and those ids started at the count of linear
    constraint specs. But a GLOBAL constraint is numbered `constraints.size() + its own
    index`, from the same base — so the two ranges overlap. When the count of linear
    specs happened to exceed the ids actually in use the overlap was empty and nothing
    showed; stating a construct natively removes linear specs without removing ids, and
    the first singleton-row bound landed on top of the first global constraint.

    The two then shared one slack, which is a slack spanning two unrelated clauses.
    The engine could satisfy `SUM(y) >= 100` by spending that slack on the bound rows,
    then report the edit against the aggregate: `loosen SUM(y) >= 100 to >= 81.6`, on a
    query where `y <= 2` over four rows caps `SUM(y)` at 8. Applying the suggested edit
    left the query infeasible.

    So these tests are written the way that defect would have been caught: the reported
    edit is applied and the query re-run, and the two arms are compared against each
    other. Neither reads a hand-computed number.
    """

    _ROWS = "SELECT g, x, y FROM (VALUES (0), (0), (1), (1)) t(g) "
    _NATIVE_BACKENDS = ["decidb_cli_gurobi"]

    # Each shape pairs a construct over `x` with a conflict that has nothing to do with
    # it: `y <= 2` over four rows caps `SUM(y)` at 8, so `SUM(y) >= 100` cannot hold and
    # the only repair is loosening the bound. The construct is there to put a general or
    # indicator constraint in the model — it is satisfiable throughout, and a diagnosis
    # that implicates it, or that spends the bound's slack and bills the aggregate, is
    # wrong.
    _SHAPES = [
        ("max", "x(REAL), y(REAL)", "MAX(x) >= 5"),
        ("max_per", "x(REAL), y(REAL)", "per g: max(x) by (g) >= 5"),
        ("min", "x(REAL), y(REAL)", "MIN(x) >= 5"),
        ("abs", "x(REAL), y(REAL)", "ABS(x - 3) >= 2"),
        ("not_equal", "x(INT), y(REAL)", "x <> 3"),
    ]
    #: Each `_SHAPES` construct for the language oracle, as a function of how far it is loosened.
    _CONSTRUCTS = {
        "max": lambda d: clause(ge(reduce("max", Var("x")), 5 - d)),
        "max_per": lambda d: clause(ge(reduce("max", Var("x"), by=("g",)), 5 - d), per=("g",)),
        "min": lambda d: clause(ge(reduce("min", Var("x")), 5 - d)),
        "abs": lambda d: clause(ge(Abs(Var("x") - 3), 2 - d)),
        "not_equal": lambda d: clause(ne(Var("x"), 3)),
    }

    @classmethod
    def _sql(cls, decls, construct, x_bound=""):
        return (
            cls._ROWS + f"DECIDE {decls} SUCH THAT y <= 2{x_bound} AND {construct} " "AND SUM(y) >= 100 MINIMIZE SUM(y)"
        )

    @pytest.mark.parametrize("mode_cli", _NATIVE_BACKENDS, indirect=["mode_cli"])
    @pytest.mark.parametrize("name, decls, construct", _SHAPES, ids=[s[0] for s in _SHAPES])
    def test_repair_over_a_native_construct_actually_repairs(self, mode_cli, oracle_solver, name, decls, construct):
        """The whole promise, on the shape that broke it: apply the reported edit and
        the query must solve. `x` is left unbounded above, which is the class that only
        reaches a model at all because the construct is stated natively — a Big-M
        lowering refuses it for want of a finite bound.
        """
        cli = mode_cli
        sql = self._sql(decls, construct)
        result = _diagnose(cli, sql)
        rows = _rows(result)

        y = Var("y")
        x_type = VarType.INTEGER if "x(INT)" in decls else VarType.CONTINUOUS
        model = AnrModel(
            [{"g": g} for g in (0, 0, 1, 1)],
            [Decision("x", var_type=x_type), Decision("y", var_type=VarType.CONTINUOUS)],
        )
        written = {
            "y <= 2": lambda d: clause(le(y, 2 + d)),
            construct: self._CONSTRUCTS[name],
            "SUM(y) >= 100": lambda d: clause(ge(reduce("sum", y), 100 - d)),
        }
        # Loosening the bound is the least repair; billing the aggregate was the defect.
        knobs = [(drop if text == "x <> 3" else edit)(text, state) for text, state in written.items()]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result))
        clauses = _repaired(written, _clause_edits(rows))
        minimize = Objective(ObjSense.MINIMIZE, reduce("sum", y))
        _assert_repair_reaches(
            cli,
            _edited_sql(sql, rows),
            _attrs(rows, "model", "NULL")["achievable_objective"],
            model.solve(oracle_solver, clauses, minimize),
            lambda answer: judge_language(model, answer, clauses, minimize),
        )

    @pytest.mark.parametrize("mode_cli", _NATIVE_BACKENDS, indirect=["mode_cli"])
    @pytest.mark.parametrize("name, decls, construct", _SHAPES, ids=[s[0] for s in _SHAPES])
    def test_native_and_lowered_report_the_same_repair(self, mode_cli, name, decls, construct):
        """The A/B. Which arm ran is a fact about the host's solver, so it must not
        change a word of what the user is told. `x` is bounded here only so the lowered
        arm has a finite Big-M and both arms exist to compare.
        """
        cli = mode_cli
        sql = self._sql(decls, construct, x_bound=" AND x <= 100")
        script = f".mode csv\nDIAGNOSE {sql};\n"

        def diagnosis(runner):
            proc = runner.execute_script(script)
            return proc.stdout + proc.stderr

        native = diagnosis(cli)
        lowered = diagnosis(cli.under(Mode(native=Native.OFF)))
        assert "infeasible" in native.lower(), native
        assert native == lowered, f"the two arms disagree on {construct!r}:\n{native}\n---\n{lowered}"

    @pytest.mark.parametrize("mode_cli", _NATIVE_BACKENDS, indirect=["mode_cli"])
    def test_a_per_clause_reports_one_edit_not_one_per_group(self, mode_cli, oracle_solver):
        """One line of SQL is one edit, however many groups it covers.

        A natively-stated `per g: max(e) by (g) >= K` emits one bound row per group, and those
        rows are the same user literal — loosening `K` moves every group at once. Left
        unlabelled they did not fold, so this query reported two edits against the same
        clause text, `>= 11` and `>= 13`, with nothing to say which group either
        belonged to. Only the loosest repaired anything: applying `>= 13` left the query
        infeasible, so the diagnosis handed back an edit that made no progress.
        """
        cli = mode_cli
        sql = self._MINMAX_SQL
        result = _diagnose(cli, sql)
        rows = _rows(result)

        model, written, maximize = _per_group_max_oracle("per g: max(x * 0.5 + c) by (g) >= 25", 0.5)
        Elastic(model, [edit(text, state) for text, state in written.items()]).judge(oracle_solver, sql, _flat(result))
        edits = _clause_edits(rows)
        # A shared literal, not a per-row data offset — the user has a number to retype.
        assert [e["edit_source"] for e in edits] == ["source_literal"], rows

        clauses = _repaired(written, edits)
        _assert_repair_reaches(
            cli,
            _edited_sql(sql, rows),
            _attrs(rows, "model", "NULL")["achievable_objective"],
            model.solve(oracle_solver, clauses, maximize),
            lambda answer: judge_language(model, answer, clauses, maximize),
        )

    #: `x` carries a fractional weight inside the MAX on purpose. Both this clause and
    #: the column bound `x <= 9` can repair the query, and with a weight of 1 they cost
    #: the SAME edit (14 either way) — a tie the achievable-objective rule then settles
    #: in favour of the bound, which is correct but tests nothing about MIN/MAX. At 0.5
    #: the column bound has to travel twice as far (37 against the clause's 18.5), so
    #: the clause is the cheapest repair outright and naming it means what it says.
    #: The tie itself is covered by `test_a_tie_goes_to_the_repair_worth_more`.
    _MINMAX_SQL = (
        "SELECT g, x FROM (VALUES (0,1),(0,2),(1,3),(1,4)) t(g,c) "
        "DECIDE x(REAL) SUCH THAT x >= 0 AND x <= 9 AND per g: max(x * 0.5 + c) by (g) >= 25 "
        "MAXIMIZE SUM(x)"
    )

    def test_hard_minmax_names_the_users_clause_on_every_backend(
        self, decidb_cli_gurobi, decidb_cli_highs, oracle_solver
    ):
        """A hard MIN/MAX clause is repaired by loosening the clause, everywhere.

        Gurobi states the MAX itself and keeps a row for it; HiGHS lowers it to a Big-M
        family. Those are different models, and the diagnosis used to follow: Gurobi
        loosened `MAX(x + c) >= 25`, HiGHS loosened the unrelated `x <= 9` because the
        lowered rows were rigid and the column bound was the only knob it had. Both
        repairs worked, but the same SQL got two different answers depending on which
        solver the host happened to have, and only one of them named the line the user
        wrote. The lowered rows now carry the clause too, so all three arms agree.
        """
        script = f".mode csv\nDIAGNOSE {self._MINMAX_SQL};\n"
        arms = {
            "gurobi (native)": decidb_cli_gurobi,
            "gurobi (lowered)": decidb_cli_gurobi.under(Mode(native=Native.OFF)),
            "highs": decidb_cli_highs,
        }
        model, written, _ = _per_group_max_oracle("per g: max(x * 0.5 + c) by (g) >= 25", 0.5)
        program = Elastic(model, [edit(text, state) for text, state in written.items()])
        seen = {}
        for label, runner in arms.items():
            proc = runner.execute_script(script)
            seen[label] = proc.stdout + proc.stderr
            program.judge(oracle_solver, self._MINMAX_SQL, _flat(proc))

        distinct = set(seen.values())
        assert len(distinct) == 1, "the arms disagree:\n" + "\n---\n".join(f"{k}:\n{v}" for k, v in seen.items())

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_a_constant_on_the_left_is_not_subtracted_from_the_quoted_bound(self, mode_cli, oracle_solver):
        """The clause is quoted as written, constant and all.

        `SUM(x + c) >= 100` is emitted as `SUM(x) >= 100 - SUM(c)`, because a constant
        LHS term folds into the RHS. The reported label still renders the LHS the user
        wrote — `SUM(x + c)` — so quoting the folded bound against it produced
        `SUM(x + c) >= 90`, a clause that appears nowhere in the query and whose
        suggested edit could not be pasted back over anything.
        """
        cli = mode_cli
        sql = (
            "SELECT g, x FROM (VALUES (0,1),(0,2),(1,3),(1,4)) t(g,c) "
            "DECIDE x(REAL) SUCH THAT x <= 9 AND SUM(x + c) >= 100 AND SUM(x + c) <= 5 "
            "MAXIMIZE SUM(x)"
        )
        result = _diagnose(cli, sql)
        # Each finding quotes a clause as written, which is what makes the suggestion pasteable.
        x = Var("x")
        model = AnrModel(
            [{"g": g, "c": c} for g, c in ((0, 1), (0, 2), (1, 3), (1, 4))],
            [Decision("x", var_type=VarType.CONTINUOUS)],
        )
        total = reduce("sum", x + Col("c"))
        knobs = [
            edit("x <= 9", lambda s: clause(le(x, 9 + s))),
            edit("SUM(x + c) >= 100", lambda s: clause(ge(total, 100 - s), per=GLOBAL)),
            edit("SUM(x + c) <= 5", lambda s: clause(le(total, 5 + s), per=GLOBAL)),
        ]
        Elastic(model, knobs).judge(oracle_solver, sql, _flat(result))


class TestComposedClauseRepairIdentity:
    """Each clause's rows keep their own repair id.

    The elastic engine gives the rows of one repair id one shared slack. Formulation moves a `<>` out of the
    linear clauses into indicator rows, and those rows stay with their clause's id, so no other clause shares
    their slack. Two repairs of size 6 tie here, loosening `MAX(y) + SUM(z) <= 4` or `SUM(z) >= 10`; the
    tie-break takes the clause emitted first, which is the MAX clause in written order.
    """

    _SQL = (
        "SELECT k, x, y, z FROM (VALUES (1), (2)) t(k) "
        "DECIDE x(INT), y(INT), z(INT) "
        "SUCH THAT x <= 10 AND y <= 10 AND z <= 10 AND x <> 3 AND y <> 3 AND z <> 3 "
        "AND SUM(x) <= 1 AND MAX(y) + SUM(z) <= 4 AND SUM(z) >= 10 MAXIMIZE SUM(x)"
    )

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_the_reported_repair_restores_feasibility(self, mode_cli, oracle_solver):
        cli = mode_cli
        result = _diagnose(cli, self._SQL)
        x, y, z = Var("x"), Var("y"), Var("z")
        model = AnrModel([{"k": 1}, {"k": 2}], [Decision(n) for n in ("x", "y", "z")])
        knobs = [edit(f"{n} <= 10", lambda s, n=n: clause(le(Var(n), 10 + s))) for n in ("x", "y", "z")]
        knobs += [drop(f"{n} <> 3", lambda s, n=n: clause(ne(Var(n), 3))) for n in ("x", "y", "z")]
        knobs += [
            edit("SUM(x) <= 1", lambda s: clause(le(reduce("sum", x), 1 + s), per=GLOBAL)),
            edit("MAX(y) + SUM(z) <= 4", lambda s: clause(le(reduce("max", y) + reduce("sum", z), 4 + s), per=GLOBAL)),
            edit("SUM(z) >= 10", lambda s: clause(ge(reduce("sum", z), 10 - s), per=GLOBAL)),
        ]
        Elastic(model, knobs).judge(oracle_solver, self._SQL, _flat(result))
        assert [e["subject"] for e in _clause_edits(_rows(result))] == ["MAX(y) + SUM(z) <= 4"], result.stdout


class TestRepairsTheModelCanReach:
    """A repair the model cannot represent is a repair the diagnosis cannot offer.

    Every Big-M and every derived column ceiling in the linearizer is sized from the
    decision box as the query states it. That is right for the solve and wrong for the
    diagnosis that follows an infeasible one, because the elastic engine repairs by
    WIDENING a bound — and a ceiling baked in at the old width makes the widened repair
    unrepresentable. The engine then reports whatever else it can still see.

    B3 is the worked example. `ABS(x) >= 5` over `x` in [-1, 1] has two repairs of
    identical size: widen the box to `x <= 5` (worth 30) or weaken the ABS to
    `ABS(x) >= 1` (worth 6). Gurobi states ABS natively and bakes in nothing, so it saw
    both and took the better one; HiGHS lowers ABS to a Big-M envelope sized at 1, so
    the first repair was invisible to it and it reported the second. Same SQL, same
    tie-break rule, advice worth five times as much on one host than the other.

    The rule these tests hold: a clause that demands more of an auxiliary than the box
    can supply sizes that auxiliary itself. It fires only when the demand exceeds the
    box, which is only when the clause cannot be met as written — so no query that
    solves has its Big-M loosened.
    """

    #: B3 verbatim. `contrib` is projected so the achievable objective can be oracled
    #: against a real re-solve of the repaired query rather than a hand-computed number.
    _ABS_SQL = (
        "SELECT id, x * 6 AS contrib FROM (VALUES (1)) t(id) "
        "DECIDE x(REAL) SUCH THAT x >= -1 AND x <= 1 AND ABS(x) >= 5 "
        "MAXIMIZE SUM(x * 6)"
    )

    @staticmethod
    def _abs_oracle():
        """`_ABS_SQL` for the language oracle: its model, its clauses as written, and its objective. `x >= -1` makes
        `x` signed, so the floor is a clause."""
        x = Var("x")
        model = AnrModel([{"id": 1}], [Decision("x", var_type=VarType.CONTINUOUS, lb=float("-inf"))])
        written = {
            "x >= -1": lambda d: clause(ge(x, -1 - d)),
            "x <= 1": lambda d: clause(le(x, 1 + d)),
            "ABS(x) >= 5": lambda d: clause(ge(Abs(x), 5 - d)),
        }
        return model, written, Objective(ObjSense.MAXIMIZE, reduce("sum", x * 6))

    def test_abs_advice_does_not_depend_on_the_backend(self, decidb_cli_gurobi, decidb_cli_highs, oracle_solver):
        """Invariant 2 in its observable form, for ABS — `assert_backends_agree`'s
        intended caller. The lowered arm is exercised on Gurobi too, so the check is of
        the two FORMULATIONS and not of two solvers that happen to differ."""
        by_backend = {}
        arms = {
            "gurobi (native)": decidb_cli_gurobi,
            "gurobi (lowered)": decidb_cli_gurobi.under(Mode(native=Native.OFF)),
            "highs": decidb_cli_highs,
        }
        for label, runner in arms.items():
            rows = _rows(_diagnose(runner, self._ABS_SQL))
            by_backend[label] = {
                "edits": _clause_edits(rows),
                "achievable_objective": _attrs(rows, "model", "NULL").get("achievable_objective"),
            }
        assert_backends_agree(by_backend, "ABS over a boxed decision")
        model, written, maximize = self._abs_oracle()
        native = by_backend["gurobi (native)"]
        _assert_is_optimum(
            native["achievable_objective"], model.solve(oracle_solver, _repaired(written, native["edits"]), maximize)
        )

    #: The five cases of the retained-constants table. Three rows, `x` boxed to [0, 5],
    #: and a clause whose repair needs that box to move. The first two are controls with
    #: no Big-M and no envelope at all; the last three each go through a construct whose
    #: constant is derived from the box — a lowered `<>`, an L0 `norm`, a McCormick
    #: product — and so each is a way for the repair to be capped at the box it was
    #: supposed to widen. `contrib` is projected so the promised payoff can be oracled
    #: against a real re-solve instead of a hand-computed number.
    _WIDENING_CASES = {
        "control, one box width": (
            "SELECT id, x AS contrib FROM (VALUES (1),(2),(3)) t(id) "
            "DECIDE x(INT) SUCH THAT x >= 0 AND x <= 5 AND SUM(x) >= 30 "
            "MAXIMIZE SUM(x)"
        ),
        "control, three box widths": (
            "SELECT id, x AS contrib FROM (VALUES (1),(2),(3)) t(id) "
            "DECIDE x(INT) SUCH THAT x >= 0 AND x <= 5 AND SUM(x) >= 60 "
            "MAXIMIZE SUM(x)"
        ),
        "through a <> disjunction": (
            "SELECT id, x AS contrib FROM (VALUES (1),(2),(3)) t(id) "
            "DECIDE x(INT) SUCH THAT x >= 0 AND x <= 5 AND x <> 3 AND SUM(x) >= 60 "
            "MAXIMIZE SUM(x)"
        ),
        "through an L0 norm": (
            "SELECT id, x AS contrib FROM (VALUES (1),(2),(3)) t(id) "
            "DECIDE x(INT) SUCH THAT x >= 0 AND x <= 5 AND norm(x, 0) <= 2 "
            "AND SUM(x) >= 30 MAXIMIZE SUM(x)"
        ),
        "through a McCormick envelope": (
            "SELECT id, c * b * x AS contrib FROM (VALUES (1,1.0),(2,1.0),(3,1.0)) t(id,c) "
            "DECIDE b(BOOL), x(INT) SUCH THAT x >= 0 AND x <= 5 AND SUM(b * x) >= 30 "
            "MAXIMIZE SUM(c * b * x)"
        ),
    }

    @staticmethod
    def _widening_program(case):
        """`case` as the elastic program: one INT `x` per row, signed because the query writes its floor."""
        x = Var("x")
        decisions = [Decision("x", lb=float("-inf"))]
        knobs = [edit("x >= 0", lambda s: clause(ge(x, 0 - s))), edit("x <= 5", lambda s: clause(le(x, 5 + s)))]
        if case == "through a McCormick envelope":
            decisions.append(Decision("b", var_type=VarType.BINARY))
            products = {(f"b#{i}", f"x#{i}"): 1.0 for i in range(3)}
            statement = lambda column, slack: [("add_quadratic_constraint", {slack(0): 1.0}, products, ">=", 30.0)]
            knobs.append(edit("SUM(b * x) >= 30", Rows(statement)))
        else:
            floor = 60 if case in ("control, three box widths", "through a <> disjunction") else 30
            knobs.append(edit(f"SUM(x) >= {floor}", lambda s: clause(ge(reduce("sum", x), floor - s), per=GLOBAL)))
        if case == "through a <> disjunction":
            knobs.append(drop("x <> 3", lambda s: clause(ne(x, 3))))
        if case == "through an L0 norm":
            # A nonzero `x_i` turns its flag on; at most two flags are on.
            flags = [f"__nonzero_{i}" for i in range(3)]
            statement = (
                lambda column, slack: [("add_variable", f, VarType.BINARY) for f in flags]
                + [("add_indicator_constraint", f, 0, {column("x", i): 1.0}, "=", 0.0) for i, f in enumerate(flags)]
                + [("add_constraint", {f: 1.0 for f in flags}, "<=", 2.0)]
            )
            knobs.append(drop("norm(x, 0) <= 2", Rows(statement)))
        return Elastic(AnrModel([{"id": i} for i in (1, 2, 3)], decisions), knobs)

    #: Each `_WIDENING_CASES` query for gurobipy over its three rows (`x_i` is row i's `x`): the binaries it uses
    #: besides `x` (`b` is the query's BOOL; `below` picks the side of `x <> 3`; `nonzero` is 0 only where `x` is), each
    #: clause as written as a function of how far it is loosened, and the objective. A clause states the rows it adds,
    #: each a recorder method and its arguments.
    _WIDENING_ORACLES = {
        "control, one box width": (
            (),
            {"SUM(x) >= 30": lambda d: [("add_constraint", {f"x_{i}": 1.0 for i in range(3)}, ">=", 30 - d)]},
            "x",
        ),
        "control, three box widths": (
            (),
            {"SUM(x) >= 60": lambda d: [("add_constraint", {f"x_{i}": 1.0 for i in range(3)}, ">=", 60 - d)]},
            "x",
        ),
        "through a <> disjunction": (
            ("below",),
            {
                "x <> 3": lambda d: [
                    ("add_indicator_constraint", f"below_{i}", side, {f"x_{i}": 1.0}, sense, 3 + step)
                    for i in range(3)
                    for side, sense, step in ((1, "<=", -1), (0, ">=", 1))
                ],
                "SUM(x) >= 60": lambda d: [("add_constraint", {f"x_{i}": 1.0 for i in range(3)}, ">=", 60 - d)],
            },
            "x",
        ),
        "through an L0 norm": (
            ("nonzero",),
            {
                "norm(x, 0) <= 2": lambda d: [
                    ("add_indicator_constraint", f"nonzero_{i}", 0, {f"x_{i}": 1.0}, "=", 0.0) for i in range(3)
                ]
                + [("add_constraint", {f"nonzero_{i}": 1.0 for i in range(3)}, "<=", 2 + d)],
                "SUM(x) >= 30": lambda d: [("add_constraint", {f"x_{i}": 1.0 for i in range(3)}, ">=", 30 - d)],
            },
            "x",
        ),
        "through a McCormick envelope": (
            ("b",),
            {
                "SUM(b * x) >= 30": lambda d: [
                    ("add_quadratic_constraint", {}, {(f"b_{i}", f"x_{i}"): 1.0 for i in range(3)}, ">=", 30 - d)
                ]
            },
            "b * x",
        ),
    }

    @classmethod
    def _widening_optimum(cls, solver, case, edits):
        """The optimum of widening `case` with `edits` applied: one INT `x` per row, signed because the query writes its
        floor, inside `x >= 0 AND x <= 5`, which every case writes."""
        binaries, clauses, objective = cls._WIDENING_ORACLES[case]
        written = {
            "x >= 0": lambda d: [("add_constraint", {f"x_{i}": 1.0}, ">=", 0 - d) for i in range(3)],
            "x <= 5": lambda d: [("add_constraint", {f"x_{i}": 1.0}, "<=", 5 + d) for i in range(3)],
            **clauses,
        }
        solver.create_model("widening")
        for i in range(3):
            solver.add_variable(f"x_{i}", VarType.INTEGER, lb=float("-inf"))
            for name in binaries:
                solver.add_variable(f"{name}_{i}", VarType.BINARY)
        for statement in _repaired(written, edits):
            for method, *arguments in statement:
                getattr(solver, method)(*arguments)
        if objective == "x":
            solver.set_objective({f"x_{i}": 1.0 for i in range(3)}, ObjSense.MAXIMIZE)
        else:
            solver.set_quadratic_objective({}, {(f"b_{i}", f"x_{i}"): 1.0 for i in range(3)}, ObjSense.MAXIMIZE)
        result = solver.solve()
        return Solution(result.status, result.objective_value)

    @pytest.mark.parametrize("case", sorted(_WIDENING_CASES))
    def test_widening_advice_does_not_depend_on_the_backend(
        self, request, case, decidb_cli_gurobi, decidb_cli_highs, oracle_solver
    ):
        """The sharpest available oracle for a stale constant: whether the two hosts
        agree. A constant baked at the unrepaired box caps the repair, and the two
        backends do not bake the same ones — Gurobi states `<>` natively and derives no
        Big-M for it, HiGHS lowers it and derives one — so a capped repair shows up as
        the same query being told two different things. Deriving the constants against
        the box the repair actually searches is what makes the two answers one."""
        sql = self._WIDENING_CASES[case]
        arms = {
            "gurobi (native)": decidb_cli_gurobi,
            "gurobi (lowered)": decidb_cli_gurobi.under(Mode(native=Native.OFF)),
            "highs": decidb_cli_highs,
        }
        by_backend = {}
        for label, runner in arms.items():
            rows = _rows(_diagnose(runner, sql))
            by_backend[label] = {
                "edits": _clause_edits(rows),
                "achievable_objective": _attrs(rows, "model", "NULL").get("achievable_objective"),
            }
        assert_backends_agree(by_backend, f"a repair that widens the box — {case}")
        native = by_backend["gurobi (native)"]
        _assert_is_optimum(native["achievable_objective"], self._widening_optimum(oracle_solver, case, native["edits"]))

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    @pytest.mark.parametrize("case", sorted(_WIDENING_CASES))
    def test_the_widened_payoff_survives_a_re_solve(self, case, mode_cli, oracle_solver):
        """The promised payoff has to be one the repaired query actually delivers.

        This is what a stale constant gets wrong quietly: the repair it offers is valid
        (applying it does make the query solve), so only the number is off — the engine
        reports what the capped model could reach rather than what the widened one can.
        The oracle states the query with the reported edit applied; the payoff and the
        edited query's own solve are both its optimum."""
        sql = self._WIDENING_CASES[case]
        cli = mode_cli
        result = _diagnose(cli, sql)
        self._widening_program(case).judge(oracle_solver, sql, _flat(result))
        rows = _rows(result)
        reported = _attrs(rows, "model", "NULL")["achievable_objective"]
        expected = self._widening_optimum(oracle_solver, case, _clause_edits(rows))
        _assert_repair_reaches(cli, _edited_sql(sql, rows), reported, expected, _contrib)

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    @pytest.mark.parametrize("case", sorted(_WIDENING_CASES))
    def test_the_repair_is_not_beaten_by_a_witness(self, case, mode_cli, oracle_solver):
        """A repair capped at the box it was meant to widen is still a VALID repair —
        apply it and the query solves — so nothing about the edited query catches it.
        What catches it is a second least repair, the elastic oracle's own, solved by the
        oracle: stage 2 reports the least repair worth most, so if the witness reaches further, the diagnosis
        left value on the table and reported a payoff smaller than the query can actually deliver.

        This is the only check here that covers the McCormick row. Both backends lower a
        product the same way, so both were wrong by the same amount and agreed with each
        other while doing it."""
        sql = self._WIDENING_CASES[case]
        cli = mode_cli
        edits = self._widening_program(case).optimum(oracle_solver).edits
        witness = self._widening_optimum(oracle_solver, case, edits)
        assert witness.status == SolverStatus.OPTIMAL, f"the witness {edits} does not solve, so it bounds nothing"
        witness_objective = witness.objective

        rows = _rows(_diagnose(cli, sql))
        reported = float(_attrs(rows, "model", "NULL")["achievable_objective"])
        assert reported >= witness_objective - SOLVER * max(1.0, abs(witness_objective)), (
            f"the diagnosis promises {reported}, but the least repair {edits} reaches "
            f"{witness_objective}:\n{sql}\n{rows}"
        )

    #: One large-coefficient row beside a small repairable one. The repair is `x <= 7`,
    #: an edit of 2, while the model's own scale is ~1e8 — so any noise floor taken from
    #: the model rather than from the repair erases it.
    _SMALL_EDIT_SQL = (
        "SELECT id, x AS contrib FROM (VALUES (1,1000000.0),(2,1000000.0),(3,1000000.0)) t(id,big) "
        "DECIDE x(INT) SUCH THAT x >= 0 AND x <= 5 AND SUM(big * x) <= 100000000 "
        "AND SUM(x) >= 20 MAXIMIZE SUM(x)"
    )

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_a_small_edit_survives_beside_a_large_coefficient_row(self, mode_cli, oracle_solver):
        """Widening the box costs conditioning, so the readback has to tell a backend's
        rounding noise from a real edit. It must do that relative to the REPAIR and never
        relative to the model: here the repair is two units and the model's scale is a
        hundred million, and a floor derived from the latter reports "no loosening
        restores feasibility" about a query that is one `x <= 7` away from solving."""
        cli = mode_cli
        result = _diagnose(cli, self._SMALL_EDIT_SQL, expect_number_range=True)
        rows = _rows(result)
        edits = _clause_edits(rows)
        reported = float(_attrs(rows, "model", "NULL")["achievable_objective"])
        x = Var("x")
        model = AnrModel([{"id": i, "big": 1000000.0} for i in (1, 2, 3)], [Decision("x", lb=float("-inf"))])
        written = {
            "x >= 0": lambda d: clause(ge(x, 0 - d)),
            "x <= 5": lambda d: clause(le(x, 5 + d)),
            "SUM(big * x) <= 100000000": lambda d: clause(le(reduce("sum", Col("big") * x), 100000000 + d)),
            "SUM(x) >= 20": lambda d: clause(ge(reduce("sum", x), 20 - d)),
        }
        Elastic(model, [edit(text, state) for text, state in written.items()]).judge(
            oracle_solver, self._SMALL_EDIT_SQL, _flat(result)
        )
        expected = model.solve(oracle_solver, _repaired(written, edits), Objective(ObjSense.MAXIMIZE, reduce("sum", x)))
        fixed_sql = _edited_sql(self._SMALL_EDIT_SQL, rows)
        _assert_repair_reaches(cli, fixed_sql, reported, expected, _contrib, expect_number_range=True)

    #: Two independent conflicts in one query, four orders of magnitude apart. Both halves
    #: have to be reported: applying one without the other leaves the query infeasible.
    _MIXED_SCALE_SQL = (
        "SELECT id, x, y FROM (VALUES (1)) t(id) DECIDE x(REAL), y(REAL) "
        "SUCH THAT x <= 0.001 AND x >= 0.002 AND y <= 1 AND y >= 20000 "
        "MAXIMIZE SUM(x + y)"
    )

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_a_repair_spanning_four_orders_of_magnitude_keeps_both_halves(self, mode_cli, oracle_solver):
        """The noise floor that separates a real edit from a backend's rounding has to be
        absolute. Measured against the largest edit in the same repair, the `x <= 0.001`
        half of this one is five orders of magnitude down and gets read as noise — and the
        `y` edit alone does not restore feasibility, so the user is handed a repair that
        does not work, which the judge's feasibility check catches. Each cap ties with its floor; stage 2 picks
        the caps, which raise the objective."""
        cli = mode_cli
        result = _diagnose(cli, self._MIXED_SCALE_SQL)
        model = AnrModel([{"id": 1}], [Decision(n, var_type=VarType.CONTINUOUS, lb=float("-inf")) for n in ("x", "y")])
        knobs = [
            edit("x <= 0.001", lambda s: clause(le(Var("x"), 0.001 + s))),
            edit("x >= 0.002", lambda s: clause(ge(Var("x"), 0.002 - s))),
            edit("y <= 1", lambda s: clause(le(Var("y"), 1 + s))),
            edit("y >= 20000", lambda s: clause(ge(Var("y"), 20000 - s))),
        ]
        Elastic(model, knobs).judge(oracle_solver, self._MIXED_SCALE_SQL, _flat(result))
        assert sorted(e["subject"] for e in _clause_edits(_rows(result))) == ["x <= 0.001", "y <= 1"]

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_the_reported_repair_is_the_one_worth_more(self, mode_cli, oracle_solver):
        """Of the two equally small repairs, the reported one is the better repair (stage 2) —
        and its stated payoff survives a real re-solve of the edited query."""
        cli = mode_cli
        result = _diagnose(cli, self._ABS_SQL)
        rows = _rows(result)
        model, written, maximize = self._abs_oracle()
        Elastic(model, [edit(text, state) for text, state in written.items()]).judge(
            oracle_solver, self._ABS_SQL, _flat(result)
        )
        edits = _clause_edits(rows)
        assert [e["subject"] for e in edits] == ["x <= 1"], rows

        reported = _attrs(rows, "model", "NULL")["achievable_objective"]
        expected = model.solve(oracle_solver, _repaired(written, edits), maximize)
        _assert_repair_reaches(cli, _edited_sql(self._ABS_SQL, rows), reported, expected, _contrib)

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_the_abs_clause_wins_when_it_is_the_smaller_edit(self, mode_cli, oracle_solver):
        """The rule is not "always prefer the bound".

        Weighting `x` inside the ABS breaks the symmetry that made the two repairs tie:
        reaching 5 through `ABS(x * 0.5)` needs the box to travel to 10 (an edit of 9),
        while the clause itself only has to come down to 0.5 (an edit of 4.5). The
        clause is now the smallest edit, so it is the one reported — no tie-break is
        even consulted."""
        cli = mode_cli
        sql = (
            "SELECT id, x * 6 AS contrib FROM (VALUES (1)) t(id) "
            "DECIDE x(REAL) SUCH THAT x >= -1 AND x <= 1 AND ABS(x * 0.5) >= 5 "
            "MAXIMIZE SUM(x * 6)"
        )
        model, written, _ = self._abs_oracle()
        written["ABS(x * 0.5) >= 5"] = lambda d: clause(ge(Abs(Var("x") * 0.5), 5 - d))
        del written["ABS(x) >= 5"]
        Elastic(model, [edit(text, state) for text, state in written.items()]).judge(
            oracle_solver, sql, _flat(_diagnose(cli, sql))
        )

    def test_a_minmax_tie_goes_to_the_repair_worth_more(self, decidb_cli_gurobi, decidb_cli_highs, oracle_solver):
        """The same blind spot on MIN/MAX, where it never showed as a disagreement.

        `per g: max(x + c) by (g) >= 25` over `x` in [0, 9] boxes the extremum column at the
        family's own reach and sizes the closing Big-M off its span, so widening
        `x <= 9` was unrepresentable on EVERY arm — native included, because the
        extremum column is boxed the same way whichever formulation pins it. All three
        agreed, and all three advised loosening the MAX for a query worth 36 when
        `x <= 23` was the same size of edit and worth 92."""
        sql = (
            "SELECT g, x FROM (VALUES (0,1),(0,2),(1,3),(1,4)) t(g,c) "
            "DECIDE x(REAL) SUCH THAT x >= 0 AND x <= 9 AND per g: max(x + c) by (g) >= 25 "
            "MAXIMIZE SUM(x)"
        )
        # `force` earns its place here: MIN/MAX is native only where the Big-M is
        # underivable, so this clause takes the LOWERING on the default arm and the
        # native path is otherwise never reached. It caps differently — a general
        # constraint states `z = MAX(t..)` as an equality, so the extremum column has to
        # hold whatever the members reach rather than just the bound — and it kept
        # reporting an objective of 89 after the lowered arms already read 92.
        arms = {
            "gurobi (lowered)": decidb_cli_gurobi.under(Mode(native=Native.OFF)),
            "gurobi (native)": decidb_cli_gurobi.under(Mode(native=Native.FORCE)),
            "highs": decidb_cli_highs,
        }
        model, written, maximize = _per_group_max_oracle("per g: max(x + c) by (g) >= 25", 1.0)
        program = Elastic(model, [edit(text, state) for text, state in written.items()])
        for label, runner in arms.items():
            result = _diagnose(runner, sql)
            program.judge(oracle_solver, sql, _flat(result))
            rows = _rows(result)
            edits = _clause_edits(rows)
            # The cap and the clause tie; stage 2 picks the cap, the repair worth more.
            assert [e["subject"] for e in edits] == ["x <= 9"], f"{label}:\n{rows}"

            reported = _attrs(rows, "model", "NULL")["achievable_objective"]
            clauses = _repaired(written, edits)
            _assert_repair_reaches(
                runner,
                _edited_sql(sql, rows),
                reported,
                model.solve(oracle_solver, clauses, maximize),
                lambda answer: judge_language(model, answer, clauses, maximize),
            )


class TestPrintedRepairIsTrue:
    """Every row a repair prints holds as printed: the objective it reports is the objective
    the user wrote, and the edit at its printed amount repairs the model."""

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    @pytest.mark.parametrize(
        "objective, linear, square, constant",
        [
            # Two rows. (x - 5)^2 expands to x^2 - 10x + 25: the builder folds 25 per row out of Q.
            pytest.param("SUM(POWER(x - 5, 2))", -10.0, 1.0, 2 * 25.0, id="square_constant"),
            # A data term inside the reducer: 7 per row, which has no column of its own.
            pytest.param("SUM(x + 7)", 1.0, 0.0, 2 * 7.0, id="row_constant"),
            # A constant beside the reducer, which canonicalization peels off the objective.
            pytest.param("SUM(x) + 3", 1.0, 0.0, 3.0, id="peeled_constant"),
        ],
    )
    def test_achievable_objective_is_the_objective_as_written(
        self, mode_cli, oracle_solver, objective, linear, square, constant
    ):
        """BUG-29: the achievable objective carries the objective's constant, however it was
        written, on both backends. Checked against an independent solve of the repaired
        query, constant included."""
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (VALUES (1), (2)) t(id) DECIDE x(REAL) "
            f"SUCH THAT x BETWEEN 0 AND 10 AND SUM(x) >= 30 MINIMIZE {objective}"
        )
        flat = _flat(_diagnose(cli, sql))
        assert [r["edit_source"] for r in flat] == ["source_literal", "achievable_objective"], flat
        x = Var("x")
        model = AnrModel([{"id": 1}, {"id": 2}], [Decision("x", var_type=VarType.CONTINUOUS, lb=float("-inf"))])
        knobs = [
            edit("x BETWEEN 0 AND 10", lambda s: clause(ge(x, 0 - s)), lambda s: clause(le(x, 10 + s))),
            edit("SUM(x) >= 30", lambda s: clause(ge(reduce("sum", x), 30 - s), per=GLOBAL)),
        ]
        Elastic(model, knobs).judge(oracle_solver, sql, flat)
        widened = re.fullmatch(r"x BETWEEN 0 AND (\S+)", flat[0]["suggested_change"])
        assert widened, flat

        oracle_solver.create_model("repaired_objective_with_constant")
        names = ["x_0", "x_1"]
        for name in names:
            oracle_solver.add_variable(name, VarType.CONTINUOUS, lb=0.0, ub=float(widened.group(1)))
        oracle_solver.add_constraint({name: 1.0 for name in names}, ">=", 30.0)
        oracle_solver.set_quadratic_objective(
            {name: linear for name in names},
            {(name, name): square for name in names if square},
            ObjSense.MINIMIZE,
            constant=constant,
        )
        expected = oracle_solver.solve()
        assert expected.status == SolverStatus.OPTIMAL
        assert float(flat[1]["amount"]) == pytest.approx(expected.objective_value, rel=SOLVER)

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_an_objective_constant_past_a_double_reports_an_infinite_objective(self, mode_cli, oracle_solver):
        """Each `b` is finite and their sum is not. No solve reads the constant (BUG-24), so the
        repair is found as for any other objective, and the objective as written is reported
        as what it is: infinite."""
        cli = mode_cli
        sql = (
            "SELECT id, x FROM (FROM (VALUES (1, 1.0, 1e308::DOUBLE), (2, 2.0, 1e308::DOUBLE)) t(id, a, b) "
            "DECIDE x(REAL) SUCH THAT x <= 5 AND x >= 10 MAXIMIZE SUM(a * x + b + b)) q"
        )
        flat = _flat(_diagnose(cli, sql))
        assert [(r["clause"], r["edit_source"]) for r in flat] == [
            ("x <= 5", "source_literal"),
            ("NULL", "achievable_objective"),
        ], flat
        assert float(flat[1]["amount"]) == float("inf"), flat
        x = Var("x")
        model = AnrModel(
            [{"id": i, "a": a, "b": 1e308} for i, a in ((1, 1.0), (2, 2.0))],
            [Decision("x", var_type=VarType.CONTINUOUS, lb=float("-inf"))],
        )
        knobs = [edit("x <= 5", lambda s: clause(le(x, 5 + s))), edit("x >= 10", lambda s: clause(ge(x, 10 - s)))]
        Elastic(model, knobs).judge(oracle_solver, sql, flat)

    @pytest.mark.smoke
    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_a_repair_whose_objective_is_unbounded_says_so_on_both_backends(self, mode_cli, oracle_solver):
        """BUG-31: once the floor on the BOOL `x` is loosened, the uncapped `y` lets the
        objective grow without limit. HiGHS states its repaired MIP only as
        infeasible-or-unbounded; that status is settled as the query's own solve settles it,
        so both backends report the repair and `unbounded_after_fix`. The loosened floor is
        the least loosening (oracle), and the query with it applied is unbounded (oracle)."""
        cli = mode_cli
        sql = (
            "SELECT id, x, y FROM (VALUES (1), (2), (3)) t(id) DECIDE x(BOOL), y(REAL) "
            "SUCH THAT SUM(x) >= 50 MAXIMIZE SUM(x + y)"
        )
        result = _diagnose(cli, sql)
        flat = _flat(result)
        assert [(r["clause"], r["edit_source"]) for r in flat] == [
            ("SUM(x) >= 50", "source_literal"),
            ("NULL", "unbounded_after_fix"),
        ], flat

        x, y = Var("x"), Var("y")
        model = AnrModel(
            [{"id": i} for i in (1, 2, 3)],
            [Decision("x", var_type=VarType.BINARY), Decision("y", var_type=VarType.CONTINUOUS)],
        )
        written = {"SUM(x) >= 50": lambda s: clause(ge(reduce("sum", x), 50 - s), per=GLOBAL)}
        Elastic(model, [edit(text, state) for text, state in written.items()]).judge(oracle_solver, sql, flat)
        maximize = Objective(ObjSense.MAXIMIZE, reduce("sum", x + y))
        repaired = model.solve(oracle_solver, _repaired(written, _clause_edits(_rows(result))), maximize)
        assert repaired.status in (SolverStatus.UNBOUNDED, SolverStatus.INF_OR_UNBD), repaired

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    @pytest.mark.parametrize(
        "sql, program",
        [
            # 300 rows each short by 4e-7 of the 1.0000004 the floor must fall: rounding the
            # amount to nearest (or to a whole number) misses `SUM(x) <= -300.00012` by 1.2e-4.
            pytest.param(
                "SELECT i, x FROM range(300) r(i) DECIDE x(REAL) "
                "SUCH THAT x BETWEEN 0 AND 10 AND SUM(x) <= -300.00012 MINIMIZE SUM(x)",
                lambda: Elastic(
                    AnrModel(
                        [{"i": i} for i in range(300)], [Decision("x", var_type=VarType.CONTINUOUS, lb=float("-inf"))]
                    ),
                    [
                        edit(
                            "x BETWEEN 0 AND 10",
                            lambda s: clause(ge(Var("x"), 0 - s)),
                            lambda s: clause(le(Var("x"), 10 + s)),
                        ),
                        edit(
                            "SUM(x) <= -300.00012",
                            lambda s: clause(le(reduce("sum", Var("x")), -300.00012 + s), per=GLOBAL),
                        ),
                    ],
                ),
                id="amount_summed_over_rows",
            ),
            # The amount 0.333334 has six figures, the moved bound 100000.333334 twelve:
            # printing the bound to ten would round it to 100000.3333, short of the sum.
            pytest.param(
                "SELECT id, x FROM (VALUES (1), (2), (3)) t(id) DECIDE x(REAL) "
                "SUCH THAT x <= 100000 AND SUM(x) >= 300001 MINIMIZE SUM(x)",
                lambda: Elastic(
                    AnrModel([{"id": i} for i in (1, 2, 3)], [Decision("x", var_type=VarType.CONTINUOUS)]),
                    [
                        edit("x <= 100000", lambda s: clause(le(Var("x"), 100000 + s))),
                        edit("SUM(x) >= 300001", lambda s: clause(ge(reduce("sum", Var("x")), 300001 - s), per=GLOBAL)),
                    ],
                ),
                id="bound_longer_than_amount",
            ),
            # The floor falls 3.33333...: to nearest that is short of a repair. HiGHS also leaves
            # a slack of its own tolerance on the group cap, which the query does not need: the
            # outward amounts with that noise dropped repair the query and print, the cap unedited.
            pytest.param(
                "SELECT p, s, ship FROM (SELECT i // 3 AS p, i % 3 AS s, 1 + (i * 37) % 1000 AS cost, "
                "100 + (i * 13) % 9000 AS avail FROM range(2400) r(i)) DECIDE ship(REAL) "
                "SUCH THAT ship BETWEEN 10 AND avail AND SUM(ship) BY (p) <= 20 MAXIMIZE SUM(cost * ship)",
                lambda: _shipping(3, 10, 20, lambda i: 100 + (i * 13) % 9000, 2400),
                id="noise_beside_an_amount_short_to_nearest",
            ),
        ],
    )
    def test_the_printed_repair_restores_feasibility(self, mode_cli, oracle_solver, sql, program):
        """BUG-32: rounded to nearest, these amounts fall short of a repair, so the solve that
        certifies them finds the query still infeasible and the outward amounts print: at its
        printed amount, the repair restores the model."""
        cli = mode_cli
        program().judge(oracle_solver, sql, _flat(_diagnose(cli, sql)))

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_an_amount_the_query_accepts_prints_to_nearest(self, mode_cli, oracle_solver):
        """A backend can settle its repair on its feasibility tolerance above the amount the
        query needs (HiGHS does here, by about 3e-7); rounded outward that would print a floor
        one tick lower than needed. The nearest amount, certified by one solve, prints instead:
        the oracle's least loosening at the printed precision, and the edit pasted back solves."""
        cli = mode_cli
        rows = [(i // 4, 1 + (i * 37) % 1000, 100 + (i * 13) % 9000) for i in range(2400)]
        sql = (
            "SELECT p, s, ship FROM (SELECT i // 4 AS p, i % 4 AS s, 1 + (i * 37) % 1000 AS cost, "
            "100 + (i * 13) % 9000 AS avail FROM range(2400) r(i)) DECIDE ship(REAL) "
            "SUCH THAT ship BETWEEN 10 AND avail AND SUM(ship) BY (p) <= 20 MAXIMIZE SUM(cost * ship)"
        )
        flat = _flat(_diagnose(cli, sql))
        _shipping(4, 10, 20, lambda i: 100 + (i * 13) % 9000, 2400).judge(oracle_solver, sql, flat)
        edits = [r for r in flat if r["edit_source"] == "source_literal"]

        oracle_solver.create_model("highest_common_floor")
        oracle_solver.add_variable("floor", VarType.CONTINUOUS, lb=0.0, ub=10.0)
        groups = {}
        for i, (group, _cost, avail) in enumerate(rows):
            oracle_solver.add_variable(f"ship_{i}", VarType.CONTINUOUS, lb=0.0, ub=float(avail))
            oracle_solver.add_constraint({f"ship_{i}": 1.0, "floor": -1.0}, ">=", 0.0)
            groups.setdefault(group, []).append(f"ship_{i}")
        for names in groups.values():
            oracle_solver.add_constraint({name: 1.0 for name in names}, "<=", 20.0)
        oracle_solver.set_objective({"floor": 1.0}, ObjSense.MAXIMIZE)
        expected = oracle_solver.solve()
        assert expected.status == SolverStatus.OPTIMAL
        assert float(edits[0]["amount"]) == float(f"{10.0 - expected.objective_value:.6g}"), edits

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_a_needed_amount_below_the_noise_floor_prints(self, mode_cli, oracle_solver):
        """BUG-35: six rows each 5e-6 short of `SUM(x) >= 6.00003`. Read to nearest, an amount at or
        below the backend's noise floor (1e-5) is dropped, which here leaves the query infeasible, so
        the certificate fails and the outward amount prints: the oracle's least loosening, and the
        edit pasted back solves."""
        cli = mode_cli
        sql = "SELECT i, x FROM range(6) r(i) DECIDE x(REAL) SUCH THAT x <= 1 AND SUM(x) >= 6.00003 MAXIMIZE SUM(x)"
        flat = _flat(_diagnose(cli, sql))
        model = AnrModel([{"i": i} for i in range(6)], [Decision("x", var_type=VarType.CONTINUOUS)])
        knobs = [
            edit("x <= 1", lambda s: clause(le(Var("x"), 1 + s))),
            edit("SUM(x) >= 6.00003", lambda s: clause(ge(reduce("sum", Var("x")), 6.00003 - s), per=GLOBAL)),
        ]
        Elastic(model, knobs).judge(oracle_solver, sql, flat)
        edits = [r for r in flat if r["edit_source"] == "source_literal"]

        oracle_solver.create_model("least_loosening_of_a_common_cap")
        oracle_solver.add_variable("loosen", VarType.CONTINUOUS)
        names = [f"x_{i}" for i in range(6)]
        for name in names:
            oracle_solver.add_variable(name, VarType.CONTINUOUS)
            oracle_solver.add_constraint({name: 1.0, "loosen": -1.0}, "<=", 1.0)
        oracle_solver.add_constraint({name: 1.0 for name in names}, ">=", 6.00003)
        oracle_solver.set_objective({"loosen": 1.0}, ObjSense.MINIMIZE)
        expected = oracle_solver.solve()
        assert expected.status == SolverStatus.OPTIMAL
        assert float(edits[0]["amount"]) == float(f"{expected.objective_value:.6g}"), edits

    @pytest.mark.parametrize("mode_cli", _BACKENDS, indirect=["mode_cli"])
    def test_a_large_amount_prints_as_a_whole_number(self, mode_cli, oracle_solver):
        """BUG-36: an amount in the millions is read to a whole number, never to every digit the
        backend returns. The floor falls 3333333.33...: to nearest that is short of a repair, so
        the outward 3333334 prints, the oracle's least whole-number loosening, and the edit pasted
        back solves."""
        cli = mode_cli
        rows = [(i // 3, 100000000 + (i * 13) % 9000) for i in range(240)]
        sql = (
            "SELECT p, s, ship FROM (SELECT i // 3 AS p, i % 3 AS s, "
            "1 + (i * 37) % 1000 AS cost, 100000000 + (i * 13) % 9000 AS avail FROM range(240) r(i)) "
            "DECIDE ship(REAL) SUCH THAT ship BETWEEN 10000000 AND avail AND SUM(ship) BY (p) <= 20000000 "
            "MAXIMIZE SUM(cost * ship)"
        )
        flat = _flat(_diagnose(cli, sql))
        _shipping(3, 10000000, 20000000, lambda i: 100000000 + (i * 13) % 9000, 240).judge(oracle_solver, sql, flat)
        edits = [r for r in flat if r["edit_source"] == "source_literal"]

        oracle_solver.create_model("least_whole_loosening_of_a_common_floor")
        oracle_solver.add_variable("loosen", VarType.INTEGER)
        groups = {}
        for i, (group, avail) in enumerate(rows):
            oracle_solver.add_variable(f"ship_{i}", VarType.CONTINUOUS, ub=float(avail))
            oracle_solver.add_constraint({f"ship_{i}": 1.0, "loosen": 1.0}, ">=", 10000000.0)
            groups.setdefault(group, []).append(f"ship_{i}")
        for names in groups.values():
            oracle_solver.add_constraint({name: 1.0 for name in names}, "<=", 20000000.0)
        oracle_solver.set_objective({"loosen": 1.0}, ObjSense.MINIMIZE)
        expected = oracle_solver.solve()
        assert expected.status == SolverStatus.OPTIMAL
        assert float(edits[0]["amount"]) == round(expected.objective_value), edits
