"""O2 (Monge transportation), checked three ways: the independent oracle, the solver path, the direct path.

Every case is one DECIDE query over a cross product of two temporary tables, sources `s(sid, spos, supply)` and
destinations `d(did, dpos, demand)`, whose positions and masses are declared NOT NULL (the rule reads no other): one
REAL flow per pair, `per s` shipping each source's supply and `per d` receiving each destination's demand. The oracle
builds its own model from the raw rows: one continuous variable of at least 0 for each pair row, one equality for each
distinct source row and each distinct destination row (a class is a whole row, or the columns a column key names). DeciDB runs the query with
`decide_direct_solve='off'` (the solver) and `'require'` (direct solve; a query the rule does not apply to fails). The
case passes when all three agree: both runs return flows that meet every class's mass and reach the oracle's objective
(the flows may differ on ties), or all three say infeasible.

Note: `oracle_solver` keys each result by the model the test builds (`testkit/oracle/cache.py`), so a change to a case
or to the model builder solves it again, and moving or renaming a test keeps its entries.
"""

from collections import Counter

import pytest

from testkit.judge.alignment import Placed, mapped
from testkit.judge.answer import judge_against_oracle
from testkit.oracle.tolerance import FLOAT, SOLVER
from testkit.oracle.model import ObjSense, VarType

from suites.direct.oracle_common import agree_with_oracle, outcome, run, same_error_on_both_paths, sql_literal
from testkit.judge.errors import INFEASIBLE

pytestmark = pytest.mark.usefixtures("unforced_solver")

NAN = float("nan")
INF = float("inf")
TOLERANCE = SOLVER

PER_SIDE = "per s: SUM(flow) by (s) = s.supply AND per d: SUM(flow) by (d) = d.demand"
ABS = "ABS(s.spos - d.dpos)"
SQUARED = "POWER(s.spos - d.dpos, 2)"

# The worked example of definition.md: S1 at 1 ships 3, S2 at 5 ships 2; D1 at 2 takes 1, D2 at 4 takes 4.
SOURCES = [(1, 1.0, 3.0), (2, 5.0, 2.0)]
DESTINATIONS = [(1, 2.0, 1.0), (2, 4.0, 4.0)]


def _case(objective, cost, sources=SOURCES, destinations=DESTINATIONS, **extra):
    """`cost(a, b)` is the written coefficient of a pair at source position `a` and destination position `b`."""
    return dict(objective=objective, cost=cost, sources=sources, destinations=destinations, **extra)


def _abs(a, b):
    return abs(a - b)


def _squared(a, b):
    return (a - b) ** 2


ORACLE_CASES = {
    "worked_example": _case(f"MINIMIZE SUM({ABS} * flow)", _abs),
    "worked_example_squared": _case(f"MINIMIZE SUM({SQUARED} * flow)", _squared),
    "scaled_and_swapped": _case("MINIMIZE 2.5 * SUM(ABS(d.dpos - s.spos) * flow)", lambda a, b: 2.5 * abs(a - b)),
    "maximized_negated_distance": _case(
        f"MAXIMIZE SUM(-{SQUARED} * flow)", lambda a, b: -((a - b) ** 2), sense="MAXIMIZE"
    ),
    # Three sources against two destinations: only the total mass must balance, and a source's mass splits.
    "unequal_sizes": _case(
        f"MINIMIZE SUM({SQUARED} * flow)",
        _squared,
        sources=[(1, 7.0, 1.0), (2, 1.0, 2.5), (3, 3.0, 3.5)],
        destinations=[(1, 6.0, 4.0), (2, 2.0, 3.0)],
    ),
    # A class of mass 0 ships nothing.
    "zero_mass": _case(
        f"MINIMIZE SUM({ABS} * flow)",
        _abs,
        sources=[(1, 1.0, 3.0), (2, 3.0, 0.0), (3, 5.0, 2.0)],
    ),
    # Different classes at one position: their order on the mass line is arbitrary, the cost is not.
    "equal_positions": _case(
        f"MINIMIZE SUM({SQUARED} * flow)",
        _squared,
        sources=[(1, 2.0, 1.5), (2, 2.0, 2.5), (3, 6.0, 1.0)],
        destinations=[(1, 2.0, 2.0), (2, 4.0, 1.0), (3, 4.0, 2.0)],
    ),
    # Unit masses: the transport is O1's matching, by equal ranks.
    "unit_masses": _case(
        f"MINIMIZE SUM({ABS} * flow)",
        _abs,
        sources=[(1, 10.0, 1.0), (2, 1.0, 1.0), (3, 4.0, 1.0)],
        destinations=[(7, 6.0, 1.0), (8, 11.0, 1.0), (9, 2.0, 1.0)],
    ),
    # Identical rows are one class, which ships its mass once.
    "duplicate_rows": _case(
        f"MINIMIZE SUM({ABS} * flow)",
        _abs,
        sources=[(1, 1.0, 3.0), (1, 1.0, 3.0), (2, 5.0, 2.0)],
    ),
    # Masses of an exact type, read as the solver reads them.
    "integer_masses": _case(
        f"MINIMIZE SUM({ABS} * flow)",
        _abs,
        sources=[(1, 1.0, 3), (2, 5.0, 2)],
        destinations=[(1, 2.0, 1), (2, 4.0, 4)],
        mass_type="INTEGER",
    ),
    # 0.1 + 0.2 of supply is not 0.3 of demand in a DOUBLE, but within the tolerance it is.
    "totals_equal_within_the_tolerance": _case(
        f"MINIMIZE SUM({ABS} * flow)",
        _abs,
        sources=[(1, 1.0, 0.1), (2, 5.0, 0.2)],
        destinations=[(1, 2.0, 0.3)],
    ),
    # A mass negative within the tolerance answers, as a mass of 0. The solver ships it as a negative flow, so the
    # costs differ by the mass times a distance, which stays inside the tolerance here.
    "tiny_negative_mass": _case(
        f"MINIMIZE SUM({ABS} * flow)",
        _abs,
        sources=[(1, 1.0, -1e-7), (2, 5.0, 5.0)],
    ),
    # A column key that holds the mass column keeps the mass a column of the source: rows 1 and 2 are one class of
    # (position, supply), which ships 2 once.
    "column_key_holding_the_mass": _case(
        f"MINIMIZE SUM({ABS} * flow)",
        _abs,
        sources=[(1, 1.0, 2.0), (2, 1.0, 2.0), (3, 5.0, 3.0), (4, 2.0, 1.0)],
        destinations=[(1, 0.0, 2.0), (2, 6.0, 4.0)],
        per_side="per s.spos, s.supply: SUM(flow) by (s.spos, s.supply) = s.supply "
        "AND per d: SUM(flow) by (d) = d.demand",
        source_class=(1, 2),
    ),
    # Infeasible: totals 5 and 6, and a mass of -1 though the totals balance.
    "totals_differ": _case(f"MINIMIZE SUM({ABS} * flow)", _abs, destinations=[(1, 2.0, 1.0), (2, 4.0, 5.0)]),
    "negative_mass": _case(
        f"MINIMIZE SUM({ABS} * flow)",
        _abs,
        sources=[(1, 1.0, -1.0), (2, 5.0, 6.0)],
    ),
}


def _tables(case):
    """The statements that create the two sides as temporary tables, positions and masses declared NOT NULL."""
    mass_type = case.get("mass_type", "DOUBLE")
    statements = []
    for side, alias, mass in (("sources", "s", "supply"), ("destinations", "d", "demand")):
        statements.append(
            f"CREATE OR REPLACE TEMP TABLE {alias}({alias}id INTEGER, {alias}pos DOUBLE NOT NULL, "
            f"{mass} {mass_type} NOT NULL);"
        )
        if case[side]:
            types = ("INTEGER", "DOUBLE", mass_type)
            values = ", ".join(
                "(" + ", ".join(sql_literal(v, t) for v, t in zip(row, types)) + ")" for row in case[side]
            )
            statements.append(f"INSERT INTO {alias} VALUES {values};")
    return " ".join(statements)


def _sql(case, wrap="plain"):
    decide = f"FROM s CROSS JOIN d DECIDE flow(REAL) SUCH THAT {case.get('per_side', PER_SIDE)} {case['objective']}"
    select = "SELECT sid, spos, supply, did, dpos, demand, flow"
    setup = _tables(case)
    if wrap == "plain":
        return f"{setup} {select} FROM ({decide}) q"
    if wrap in ("limit_one", "count"):
        reads = "*" if wrap == "limit_one" else "COUNT(*)"
        return f"{setup} SELECT {reads} FROM ({decide}) q {'LIMIT 1' if wrap == 'limit_one' else ''}"
    if wrap == "parent_join":
        return f"{setup} {select} FROM ({decide}) q JOIN (VALUES (1), (2), (3)) k(sid) USING (sid)"
    raise ValueError(wrap)


def _source_class(case, row):
    """The class of a source row: the whole row under `per s`, or the columns a column key names."""
    return tuple(row[k] for k in case.get("source_class", range(3)))


def _oracle_model(oracle_solver, case):
    """One continuous variable of at least 0 for each pair row, one equality for each source class and each distinct
    destination row."""
    sources, destinations = case["sources"], case["destinations"]
    oracle_solver.create_model("direct_o2_monge_transportation")
    pairs = {(i, j): f"flow_{i}_{j}" for i in range(len(sources)) for j in range(len(destinations))}
    for name in pairs.values():
        oracle_solver.add_variable(name, VarType.CONTINUOUS, lb=0.0)
    for distinct in {_source_class(case, row): row[2] for row in sources}.items():
        oracle_solver.add_constraint(
            {n: 1.0 for (i, _), n in pairs.items() if _source_class(case, sources[i]) == distinct[0]},
            "=",
            float(distinct[1]),
        )
    for distinct in set(destinations):
        oracle_solver.add_constraint(
            {n: 1.0 for (_, j), n in pairs.items() if destinations[j] == distinct}, "=", float(distinct[2])
        )
    sense = ObjSense.MAXIMIZE if case.get("sense") == "MAXIMIZE" else ObjSense.MINIMIZE
    oracle_solver.set_objective(
        {name: float(case["cost"](sources[i][1], destinations[j][1])) for (i, j), name in pairs.items()}, sense
    )
    return oracle_solver.solve()


def _check_flows(case, oracle, rows, columns, mode):
    """The rows are the whole pair set, and the oracle judges their flows."""
    sources, destinations = case["sources"], case["destinations"]
    assert columns == ["sid", "spos", "supply", "did", "dpos", "demand", "flow"], mode
    assert Counter(tuple(row[:6]) for row in rows) == Counter(s + d for s in sources for d in destinations), mode
    assert all(type(row[6]) is float for row in rows), mode
    # Each row on the variable of its pair; equal pairs share their variables in any order.
    variables = {}
    for i, s in enumerate(sources):
        for j, d in enumerate(destinations):
            variables.setdefault(s + d, []).append(f"flow_{i}_{j}")

    def place(answer):
        free = {pair: list(names) for pair, names in variables.items()}
        for row in range(len(answer.rows)):
            pool = free.get(tuple(answer.cell(row, column) for column in columns[:6]))
            yield Placed(variable=pool.pop() if pool else None, value=answer.cell(row, "flow"), row=row, column="flow")

    owned = {name for names in variables.values() for name in names}
    judge_against_oracle(
        rows,
        columns,
        oracle,
        mapped(place, owned.__contains__, decisions=["flow"]),
        tolerance=max(TOLERANCE, FLOAT * abs(oracle.objective_value)),
    )


def _agree(decidb_cli, oracle_solver, name, wrap="plain"):
    case = ORACLE_CASES[name]
    oracle = _oracle_model(oracle_solver, case)
    agree_with_oracle(
        decidb_cli,
        _sql(case, wrap=wrap),
        oracle,
        lambda rows, columns, mode: _check_flows(case, oracle, rows, columns, mode),
    )


@pytest.mark.parametrize("name", sorted(ORACLE_CASES))
def test_o2_monge_oracle_solver_and_direct_agree(decidb_cli, oracle_solver, name):
    _agree(decidb_cli, oracle_solver, name)


def test_o2_monge_agrees_inside_a_parent_join(decidb_cli, oracle_solver):
    case = dict(ORACLE_CASES["unequal_sizes"])
    oracle = _oracle_model(oracle_solver, case)
    sql = _sql(case, wrap="parent_join")
    for mode in ("off", "require"):
        # The parent keeps every pair of every source, so the answer is the whole pair set.
        rows, columns = run(decidb_cli, sql, mode)
        _check_flows(case, oracle, rows, columns, mode)


@pytest.mark.parametrize("empty", ["sources", "destinations"])
def test_o2_monge_an_empty_side_gives_an_empty_result(decidb_cli, empty):
    # The other side's mass has nowhere to go, but the cross product has no pair rows and the solver answers it.
    sql = _sql(_case(f"MINIMIZE SUM({ABS} * flow)", _abs, **{empty: []}))
    for mode in ("off", "require"):
        assert run(decidb_cli, sql, mode)[0] == [], mode


@pytest.mark.parametrize("side", ["sources", "destinations"])
def test_o2_monge_a_nan_mass_against_an_empty_side_raises_nothing(decidb_cli, side):
    # The NaN check of a mass is made on the pairs, as the solver makes it: with no pair there is nothing to check.
    rows = [(1, 1.0, NAN), (2, 5.0, 2.0)]
    other = "destinations" if side == "sources" else "sources"
    sql = _sql(_case(f"MINIMIZE SUM({ABS} * flow)", _abs, **{side: rows, other: []}))
    for mode in ("off", "require"):
        assert run(decidb_cli, sql, mode)[0] == [], mode


# Inputs with no oracle model: both paths raise the same error, a verdict or a (kind, place).
ERROR_CASES = {
    "nan_supply": (
        _case(f"MINIMIZE SUM({ABS} * flow)", _abs, sources=[(1, 1.0, NAN), (2, 5.0, 2.0)]),
        ("Invalid Input Error", "= s.supply"),
    ),
    "nan_demand": (
        _case(f"MINIMIZE SUM({ABS} * flow)", _abs, destinations=[(1, 2.0, 1.0), (2, 4.0, NAN)]),
        ("Invalid Input Error", "= d.demand"),
    ),
    "infinite_supply": (
        _case(f"MINIMIZE SUM({ABS} * flow)", _abs, sources=[(1, 1.0, INF), (2, 5.0, 2.0)]),
        INFEASIBLE,
    ),
    "nan_position": (
        _case(f"MINIMIZE SUM({ABS} * flow)", _abs, sources=[(1, NAN, 3.0), (2, 5.0, 2.0)]),
        ("Invalid Input Error", ABS),
    ),
}


@pytest.mark.parametrize("name", sorted(ERROR_CASES))
def test_o2_monge_error_cases_fail_on_both_paths(decidb_cli, name):
    case, expected = ERROR_CASES[name]
    same_error_on_both_paths(decidb_cli, _sql(case), expected)


def test_o2_monge_a_total_past_a_double_raises_on_both_paths(decidb_cli):
    # Each mass is a DOUBLE, but two of them add up past one. The direct plan computes the total and raises that it is
    # too large; the solver fails on the model. Which error each raises need not match.
    big = [(1, 1.0, 1e308), (2, 5.0, 1e308)]
    sql = _sql(_case(f"MINIMIZE SUM({ABS} * flow)", _abs, sources=big, destinations=[(1, 2.0, 1e308), (2, 4.0, 1e308)]))
    decidb_cli.assert_error_at(
        f"SET decide_direct_solve='require'; {sql}",
        kind="Invalid Input Error",
        at="per s: SUM(flow) by (s) = s.supply",
        word="the constraint computes a number too large for a DOUBLE",
    )
    decidb_cli.assert_error_at(
        f"SET decide_direct_solve='off'; {sql}",
        kind="Invalid Input Error",
        word="the DECIDE query could not be solved",
        expect_number_range=True,
    )


@pytest.mark.parametrize("wrap", ["limit_one", "count"])
def test_o2_monge_a_nan_mass_on_the_last_row_raises_whatever_the_parent_reads(decidb_cli, wrap):
    # 71 x 71 pairs, and the last source inserted is the only NaN mass. A parent that reads one row or a count still
    # raises, on `off` and on `require`: the rule checks every pair before it releases one.
    sources = [(i, float(i), 1.0) for i in range(70)] + [(70, 70.0, NAN)]
    destinations = [(i, float(i), 1.0) for i in range(71)]
    sql = _sql(_case(f"MINIMIZE SUM({ABS} * flow)", _abs, sources=sources, destinations=destinations), wrap)
    for mode in ("off", "require"):
        decidb_cli.assert_error_at(
            f"SET decide_direct_solve='{mode}'; {sql}", kind="Invalid Input Error", at="s.supply", word="is NaN"
        )


def test_o2_monge_double_masses_are_checked_on_the_pairs_not_on_a_copy_of_them(decidb_cli):
    # A DOUBLE mass has a NaN check (LogicalDecide::value_checks). The rule makes it on the pairs it already checks
    # (DirectApplicabilityCondition::checks_on_pairs), so the rule driver's branch that skips its own row checks for
    # it keeps the cross product a recomputed source: the plan holds no copy of the pairs, or of either side.
    sql = _sql(ORACLE_CASES["worked_example"])
    explain = sql.replace("SELECT sid", "EXPLAIN SELECT sid", 1)
    plan = decidb_cli.execute_raw(f"SET decide_direct_solve='require'; {explain}").stdout
    assert "O2_MONGE_TRANSPORTATION" in plan
    assert plan.count("direct_source") == 0


# A key that is a column of its table is read by the bound-side rewrite as each class's tightest mass, from a table of
# its own, so the mass is no column of the source and O2 declines: the solver answers.
def test_o2_monge_a_column_key_keeps_the_solver(decidb_cli, oracle_solver):
    case = ORACLE_CASES["worked_example"]
    oracle = _oracle_model(oracle_solver, case)
    sql = (
        "CREATE OR REPLACE TEMP TABLE s(sid INTEGER PRIMARY KEY, spos DOUBLE NOT NULL, supply DOUBLE NOT NULL); "
        "CREATE OR REPLACE TEMP TABLE d(did INTEGER PRIMARY KEY, dpos DOUBLE NOT NULL, demand DOUBLE NOT NULL); "
        "INSERT INTO s VALUES (1, 1.0, 3.0), (2, 5.0, 2.0); INSERT INTO d VALUES (1, 2.0, 1.0), (2, 4.0, 4.0); "
        "SELECT sid, spos, supply, did, dpos, demand, flow FROM (FROM s CROSS JOIN d DECIDE flow(REAL) SUCH THAT "
        "per s.sid: SUM(flow) by (s.sid) = s.supply AND per d: SUM(flow) by (d) = d.demand "
        f"MINIMIZE SUM({ABS} * flow)) q"
    )
    agree_with_oracle(
        decidb_cli,
        sql,
        oracle,
        lambda rows, columns, mode: _check_flows(case, oracle, rows, columns, mode),
        modes=("off",),
    )
    assert outcome(decidb_cli, sql, "require") == ("error", "direct_not_applied")
    assert outcome(decidb_cli, sql, "auto") == outcome(decidb_cli, sql, "off")
