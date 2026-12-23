"""What the data left of a clause, said where the user can read it (owner, 2026-11-04).

An instance with no value -- a NULL it reads, a position a frame does not find, a reducer over
no row -- is skipped (deck pp. 50, 56). EXPLAIN ANALYZE counts the instances a clause skipped
under the clause, and a clause left with none, which constrains nothing, is a warning on stderr;
so is an objective that is 0 whatever the decisions. EXPLAIN ANALYZE also says which helpers
stage 06 wrote where they are read (D89). A plain EXPLAIN runs nothing, so it says none of it.
The solver path alone reports these, so their queries run on it. The instances skipped because
data they read is NULL, and not by the query's own design, are one more warning, which both paths
print with one count (D96).

Cites: D90, D96.
"""

import re

import pytest

from testkit.harness.ledger import missing_data
from testkit.harness.output import assert_no_internal_leak
from suites.language.scope_cases import table

EDGE = ("id", "product", "period", "v", "w")
#: Products A (three periods), B (two) and C (one): `previous` misses at each timeline's start.
EDGE_ROWS = (
    (1, "A", 1, 4, 2),
    (2, "A", 2, 6, 1),
    (3, "A", 3, 1, 3),
    (4, "B", 1, 7, 2),
    (5, "B", 2, 3, 1),
    (6, "C", 1, 5, 2),
)
TL = "over (t.period within t.product)"
SOLVER_PATH = "SET decide_direct_solve='off'; "


def _query(clause_sql, objective="MAXIMIZE sum(x)"):
    return f"SELECT id, x {table('t', EDGE, EDGE_ROWS)} DECIDE x(INT) SUCH THAT x <= 9 AND {clause_sql} {objective}"


def _run(cli, sql):
    result = cli.execute_raw(SOLVER_PATH + sql)
    assert_no_internal_leak(result, sql)
    assert result.returncode == 0, result.stderr
    return result


def _profile(cli, sql):
    """EXPLAIN ANALYZE's DECIDE box, its wrapped lines joined and its spaces dropped."""
    out = _run(cli, "EXPLAIN ANALYZE " + sql).stdout
    return "".join(line.strip().strip("│").strip() for line in out.splitlines()).replace(" ", "")


def _plain(cli, sql):
    """EXPLAIN's DECIDE box, joined as `_profile` joins EXPLAIN ANALYZE's."""
    out = _run(cli, "EXPLAIN " + sql).stdout
    return "".join(line.strip().strip("│").strip() for line in out.splitlines()).replace(" ", "")


@pytest.mark.parametrize(
    "clause_sql, warning",
    [
        # Every timeline is shorter than five periods: no row finds its position.
        pytest.param(
            f"x <= at(5 previous: x) {TL}",
            f"'x <= at(5 previous: x) {TL}' constrains nothing: each of its 6 instances has no value, "
            "so each is skipped.",
            id="per-row",
        ),
        pytest.param(
            f"per t.product: sum(at(5 previous: x) {TL}) by (t.product) <= 3",
            f"'per t.product: sum(at(5 previous: x) {TL}) by (t.product) <= 3' constrains nothing: each of its 3 "
            "instances has no value, so each is skipped.",
            id="per-group",
        ),
        # A composed MIN/MAX clause is one instance; its MAX reads no row.
        pytest.param(
            "sum(x) + max(when t.v > 100: x) <= 30",
            "'sum(x) + max(when t.v > 100: x) <= 30' constrains nothing: its one instance has no value, so it is "
            "skipped.",
            id="composed",
        ),
    ],
)
def test_a_clause_left_with_no_instance_warns(decidb_cli, clause_sql, warning):
    """The query is answered as written -- the clause skips every instance -- and stderr
    says the clause constrains nothing, once."""
    result = _run(decidb_cli, _query(clause_sql))
    warnings, rest = decidb_cli.warnings(result.stderr)
    assert warnings == [warning] and not rest.strip(), result.stderr


@pytest.mark.smoke
def test_a_clause_that_skips_some_instances_counts_them(decidb_cli):
    """A, B and C each start with a period that has no previous one: 3 of 6 instances are
    skipped, which EXPLAIN ANALYZE says under the clause. The clause still constrains,
    so there is no warning."""
    sql = _query(f"x <= at(previous: t.v) {TL}")
    assert not _run(decidb_cli, sql).stderr.strip()
    assert "↳3of6instanceshavenovalueandareskipped" in _profile(decidb_cli, sql)
    assert "skipped" not in _plain(decidb_cli, sql)


@pytest.mark.parametrize(
    "clause_sql",
    [
        pytest.param("when t.v > 100: x <= 3", id="per-row"),
        pytest.param("when t.v > 100: sum(x) by (t.product) <= 3", id="per-group"),
        pytest.param("when t.v > 100: sum(x) + max(x) <= 30", id="composed"),
    ],
)
def test_a_when_that_keeps_no_row_is_no_warning(decidb_cli, clause_sql):
    """A clause whose `when` keeps no row holds no instance to skip: the user's own filter,
    not a loss of data."""
    sql = _query(clause_sql)
    assert not _run(decidb_cli, sql).stderr.strip()
    assert "skipped" not in _profile(decidb_cli, sql)


def test_a_per_key_null_on_every_row_is_no_warning(decidb_cli):
    """A row whose `per` key is NULL is in no class (D5): with every key NULL the clause holds
    no instance to skip."""
    rows = ((1, None, 4), (2, None, 6))
    sql = f"""SELECT id, x {table('t', ('id', 'k', 'v'), rows)} DECIDE x(INT)
        SUCH THAT x <= t.v AND per t.k: sum(x) <= 3 MAXIMIZE sum(x)"""
    assert not _run(decidb_cli, sql).stderr.strip()


# `per t.k: sum(x) by (t.g) >= t.cap`: one class (k = 1), whose rows' `by` key g is NULL where it reaches no group. The
# class holds one instance, which has no value (guide §7.4), as one whose bound is NULL does.
@pytest.mark.parametrize(
    "rows",
    [
        # The class's only row has a NULL g: no group, and a NULL k row beside it reads group 'a' for no class.
        pytest.param(((1, None, 1, 5), (2, "a", None, None)), id="class-reaches-no-group"),
        # The class reads group 'a' too, so its instance is that group's and the NULL-g row adds none.
        pytest.param(((1, "a", 1, None), (2, None, 1, 5)), id="class-reaches-a-group"),
    ],
)
def test_a_class_whose_by_key_is_null_holds_one_instance_with_no_value(decidb_cli, rows):
    sql = f"""SELECT id, x {table('t', ('id', 'g', 'k', 'cap'), rows)} DECIDE x(INT)
        SUCH THAT x <= 100 AND per t.k: sum(x) by (t.g) >= t.cap MINIMIZE sum(x) ORDER BY id"""
    result = _run(decidb_cli, sql)
    warnings, rest = decidb_cli.warnings(result.stderr)
    clause = "'per t.k: sum(x) by (t.g) >= t.cap'"
    assert (
        warnings
        == [
            f"{clause} constrains nothing: its one instance has no value, so it is skipped.",
            f"{missing_data(1)}1 in {clause}.",
        ]
        and not rest.strip()
    ), result.stderr
    assert "↳itsoneinstancehasnovalueandisskipped,1formissingdata" in _profile(decidb_cli, sql)


def test_a_folded_bound_counts_its_skipped_instances_as_any_clause_does(decidb_cli):
    """`c <= 5` is folded into the box and never reaches the row evaluation, `c + d <= 5` is not: where a row has no
    class of the `per` key, both read no value there, so both say the same under the clause and in the warning. A
    decision with a class at every row has nothing to say."""
    rows = ((1, "a", 1.0), (2, "b", 2.0), (3, None, 3.0))

    def sql(decisions, clause, rows):
        return (
            f"SELECT id {table('t', ('id', 'k', 'v'), rows)} DECIDE per t.k: {decisions} "
            f"SUCH THAT {clause} MINIMIZE sum(power(c - t.v, 2))"
        )

    skipped = re.compile(r"↳\d+of\d+instanceshavenovalueandareskipped,\d+formissingdata")

    def line(query, missing):
        assert not decidb_cli.settle_warnings(_run(decidb_cli, query).stderr, missing).strip()
        return skipped.findall(_profile(decidb_cli, query))

    folded = line(sql("c(REAL)", "c <= 5", rows), [missing_data(1)])
    assert folded and folded == line(sql("c(REAL), d(REAL)", "c + d <= 5", rows), [missing_data(1)])
    assert not line(sql("c(REAL)", "c <= 5", rows[:2]), [])


BETWEEN_ROWS = ((1, None, 1.0), (2, None, 2.0))


def _between_query(clause_sql):
    return (
        f"SELECT id {table('t', ('id', 'k', 'v'), BETWEEN_ROWS)} DECIDE per t.k: c(REAL), per t.k: d(REAL) "
        f"SUCH THAT {clause_sql} MINIMIZE sum(power(c - t.v, 2) + power(d - t.v, 2))"
    )


@pytest.mark.parametrize("mode", ["off", "auto"])
@pytest.mark.parametrize(
    "clause_sql, written",
    [
        # A bound on one decision is folded into the box, a bound on two is a row: both are two comparisons by stage 05.
        pytest.param("c BETWEEN 0 AND 10", ["'c BETWEEN 0 AND 10'"], id="one-decision"),
        pytest.param("c + d BETWEEN 0 AND 10", ["'c + d BETWEEN 0 AND 10'"], id="two-decisions"),
        # Two clauses written apart, each a BETWEEN, are two clauses: WrittenClauseId keeps them apart.
        pytest.param(
            "c BETWEEN 0 AND 10 AND d BETWEEN 0 AND 10",
            ["'c BETWEEN 0 AND 10'", "'d BETWEEN 0 AND 10'"],
            id="two-clauses",
        ),
        # The two bounds of a range written apart are two clauses, as the user wrote them.
        pytest.param("c >= 0 AND c <= 10", ["'c >= 0'", "'c <= 10'"], id="bounds-written-apart"),
    ],
)
def test_a_between_that_constrains_nothing_warns_once(decidb_cli, mode, clause_sql, written):
    """With no row in a class, a BETWEEN holds no instance: it warns once, and EXPLAIN ANALYZE says so once under it,
    whatever the mode. The report is one entry per clause the user wrote, not one per comparison."""
    sql = f"SET decide_direct_solve='{mode}'; " + _between_query(clause_sql)
    result = decidb_cli.execute_raw(sql)
    assert result.returncode == 0, result.stderr
    warnings, _ = decidb_cli.warnings(result.stderr)
    nothing = [w for w in warnings if "constrains nothing" in w]
    assert [w.split(" constrains nothing")[0] for w in nothing] == written, result.stderr
    out = decidb_cli.execute_raw(f"SET decide_direct_solve='{mode}'; EXPLAIN ANALYZE " + _between_query(clause_sql))
    assert out.returncode == 0, out.stderr
    profile = "".join(line.strip().strip("│").strip() for line in out.stdout.splitlines()).replace(" ", "")
    assert profile.count("↳itsoneinstancehasnovalueandisskipped") == len(written), profile


MISSING = ("id", "g", "h", "v", "w")
#: `v` is NULL on rows 2, 5 and 6, on every row of group b; `w` on rows 3 and 6; row 7 has no `g`.
MISSING_ROWS = (
    (1, "a", 1, 3, 1),
    (2, "a", 1, None, 2),
    (3, "a", 2, 4, None),
    (4, "c", 2, 5, 3),
    (5, "b", 1, None, 1),
    (6, "b", 1, None, None),
    (7, None, 1, 2, 2),
)

#: (constraint, how many of its instances lack data, the rule a direct plan answers it by or None)
MISSING_CASES = [
    pytest.param("x <= 5", 0, "A1", id="no-data-no-warning"),
    pytest.param("x <= t.id", 0, "A1", id="data-with-no-null"),
    pytest.param("x <= t.v", 3, "A1", id="a-null-bound"),
    pytest.param("t.w * x <= 9", 2, "A1", id="a-null-coefficient"),
    pytest.param("when t.id > 2: x <= t.v", 2, "A1", id="only-the-rows-its-when-keeps"),
    pytest.param("when t.v > 3: x <= t.w", 1, "A1", id="a-null-condition-keeps-no-row"),
    # A BETWEEN is one clause: rows 2, 3, 5 and 6 lack one end or both, and row 6 counts once.
    pytest.param("x BETWEEN t.w - 9 AND t.v", 4, "A1", id="a-between-counts-an-instance-once"),
    pytest.param("sum(x) by (t.g) <= max(t.v) by (t.g)", 1, None, id="a-group-with-no-limit"),
    # Group a holds a value beside a NULL, so it keeps its limit; the row with no `g` is in no group to skip.
    pytest.param("sum(x) by (t.g) <= t.v", 1, None, id="a-group-keeps-the-limit-it-has"),
    pytest.param("sum(t.v * x) by (t.g) <= 9", 1, None, id="a-group-whose-every-term-is-null"),
    pytest.param("sum(x) <= max(t.v)", 0, None, id="a-reducer-passes-over-a-null"),
    # The user's own `when` leaves these reducers empty: no data is missing.
    pytest.param("sum(when t.w > 100: x) by (t.g) <= 1", 0, None, id="a-when-that-keeps-no-row"),
    pytest.param("x <= max(when t.w > 100: t.v)", 0, None, id="a-bound-whose-when-keeps-no-row"),
    # Group c's `when` keeps no row; group b's keeps row 5, whose `v` is NULL.
    pytest.param("sum(when t.w < 3: t.v * x) by (t.g) <= 9", 1, None, id="one-group-of-each"),
    # Every `k` of a group is NULL: the reducer reads no class there.
    pytest.param("sum(per t.v: x) by (t.g) <= 9", 1, None, id="a-reducer-whose-per-key-is-null"),
    # Not by design either: a product and a helper read what their parts read.
    pytest.param("x + abs(x - t.v) <= 9", 3, None, id="under-an-abs"),
    pytest.param("x + max(when t.w > 100: x) by (t.g) <= 9", 1, None, id="a-helper-beside-a-row-in-no-group"),
]


@pytest.mark.usefixtures("unforced_solver")  # a forced backend turns direct solve off
@pytest.mark.parametrize("mode", ["off", "auto"])
@pytest.mark.parametrize("clause_sql, missing, rule", MISSING_CASES)
def test_the_instances_that_lack_data_are_counted(decidb_cli, mode, clause_sql, missing, rule):
    """The warning counts the instances whose own data is NULL, in the clause as written, and is not there when none
    is: the same on the path a query is answered by (`rule` pins that the direct one is reached)."""
    query = f"""SELECT id, x {table('t', MISSING, MISSING_ROWS)} DECIDE x(INT)
        SUCH THAT x <= 9 AND {clause_sql} MAXIMIZE sum(x)"""
    if mode == "auto" and rule:
        plan = decidb_cli.execute_raw("SET decide_direct_solve='require'; EXPLAIN " + query)
        assert rule in plan.stdout, plan.stdout + plan.stderr
    result = decidb_cli.execute_raw(f"SET decide_direct_solve='{mode}'; " + query)
    assert result.returncode == 0, result.stderr
    warnings, rest = decidb_cli.warnings(result.stderr)
    lacking = [w for w in warnings if "constrains nothing" not in w]
    assert lacking == ([f"{missing_data(missing)}{missing} in '{clause_sql}'."] if missing else []), result.stderr
    assert not rest.strip()


@pytest.mark.usefixtures("unforced_solver")  # a forced backend turns direct solve off
@pytest.mark.parametrize("mode", ["off", "require"])
@pytest.mark.parametrize(
    "clause_sql, missing",
    [
        pytest.param("sum(x) by (t.g) <= max(t.v) by (t.g)", 1, id="a-group-whose-every-limit-is-null"),
        pytest.param("sum(x) by (t.g) BETWEEN 0 AND max(t.v) by (t.g)", 1, id="a-between"),
        # Row 7 is a class of `id` in no group of `g`, and in no class of `g` at all.
        pytest.param("per t.id: sum(x) by (t.g) <= 1", 1, id="a-class-in-no-group"),
        pytest.param("per t.g: sum(x) by (t.g) <= 1", 0, id="a-row-in-no-class"),
        pytest.param("sum(x) by (t.g) <= max(when t.w > 2: t.v) by (t.g)", 0, id="a-limit-whose-when-keeps-no-row"),
        pytest.param("sum(when t.w > 2: x) by (t.g) <= max(t.v) by (t.g)", 0, id="a-sum-whose-when-keeps-no-row"),
        pytest.param("when t.id < 5: sum(x) by (t.g) <= max(t.v) by (t.g)", 0, id="a-group-the-clause-leaves-out"),
        pytest.param("sum(x) <= max(when t.v IS NULL: t.v)", 1, id="a-when-that-keeps-only-nulls"),
        # The inner reducer has no value where its `when` keeps no row, nor has the outer one, by design in both.
        pytest.param("sum(x) by (t.g) <= max(max(when t.w > 100: t.v) by (t.h)) by (t.g)", 0, id="under-a-reducer"),
        pytest.param("sum(x) by (t.g) <= max(when t.id = 5: max(t.v) by (t.g)) by (t.g)", 1, id="a-null-under-one"),
    ],
)
def test_the_groups_that_lack_data_are_counted(decidb_cli, mode, clause_sql, missing):
    """A constraint over reducers has one instance per group, and a direct rule counts them as the solver path does."""
    result = decidb_cli.execute_raw(f"""SET decide_direct_solve='{mode}';
        SELECT id, x {table('t', MISSING, MISSING_ROWS)} DECIDE x(BOOL) SUCH THAT {clause_sql} MAXIMIZE sum(x)""")
    assert result.returncode == 0, result.stderr
    warnings, _ = decidb_cli.warnings(result.stderr)
    lacking = [w for w in warnings if "constrains nothing" not in w]
    assert lacking == ([f"{missing_data(missing)}{missing} in '{clause_sql}'."] if missing else []), result.stderr


@pytest.mark.usefixtures("unforced_solver")  # a forced backend turns direct solve off
@pytest.mark.parametrize("mode", ["off", "require"])
@pytest.mark.parametrize(
    "rule, clause_sql, rest, objective",
    [
        pytest.param("S3", "sum(t.h * x) by (t.g) <= max(t.v) by (t.g)", "", "sum(x)", id="s3"),
        pytest.param(
            "S4",
            "sum(t.h * x) by (t.g) <= max(t.v) by (t.g)",
            "sum(x) by (t.g) = 1 AND ",
            "max(t.id * x)",
            id="s4",
        ),
    ],
)
def test_the_knapsack_rules_count_a_group_with_no_limit(decidb_cli, mode, rule, clause_sql, rest, objective):
    """Group b's limit is NULL on both its rows, whichever budget rule answers. O1 and O2 take only columns that are NOT
    NULL, so neither has an instance to count."""
    query = f"""SELECT id, x {table('t', MISSING, MISSING_ROWS)} DECIDE x(BOOL)
        SUCH THAT {rest}{clause_sql} MAXIMIZE {objective}"""
    plan = decidb_cli.execute_raw("SET decide_direct_solve='require'; EXPLAIN (FORMAT JSON) " + query)
    assert f'"{rule}_' in plan.stdout, plan.stdout + plan.stderr
    result = decidb_cli.execute_raw(f"SET decide_direct_solve='{mode}'; " + query)
    warnings, rest_of = decidb_cli.warnings(result.stderr)
    assert warnings == [f"{missing_data(1)}1 in '{clause_sql}'."] and not rest_of.strip(), result.stderr


@pytest.mark.usefixtures("unforced_solver")  # a forced backend turns direct solve off
@pytest.mark.parametrize("mode", ["off", "require"])
def test_one_warning_names_every_clause_that_lacks_data(decidb_cli, mode):
    """However many clauses skip an instance, the query prints one line: the total, then each clause's own count, in
    the order written, and no clause that skips none."""
    result = decidb_cli.execute_raw(f"""SET decide_direct_solve='{mode}';
        SELECT id, x {table('t', MISSING, MISSING_ROWS)} DECIDE x(INT)
        SUCH THAT x <= 9 AND t.w * x <= 8 AND x <= t.id AND x <= t.v MAXIMIZE sum(x)""")
    warnings, rest = decidb_cli.warnings(result.stderr)
    assert warnings == [f"{missing_data(5)}2 in 't.w * x <= 8', 3 in 'x <= t.v'."] and not rest.strip(), result.stderr


#: Row 1 and 2 agree on `lo` and `hi`, 3 differs in `hi`; 4 has no `k`.
SHARED_ROWS = ((1, "a", None, 5), (2, "a", None, 5), (3, "a", None, 6), (4, None, 1, 7))


@pytest.mark.usefixtures("unforced_solver")  # a forced backend turns direct solve off
@pytest.mark.parametrize("mode", ["off", "require"])
@pytest.mark.parametrize(
    "decide, clause_sql, missing",
    [
        # One value of the decision on every row, one bound: one instance, whatever number of rows repeats it.
        pytest.param("per (): x(REAL)", "x >= t.lo", 1, id="query-wide"),
        # The two ends of a BETWEEN tell its instances apart together: (NULL, 5) and (NULL, 6).
        pytest.param("per (): x(REAL)", "x BETWEEN t.lo AND t.hi", 2, id="both-ends-of-a-between"),
        # The row with no `k` has no decision, an instance of its own beside the one of the three NULL bounds.
        pytest.param("per t.k: x(REAL)", "x >= t.lo", 2, id="keyed"),
    ],
)
def test_rows_that_repeat_one_constraint_are_one_instance(decidb_cli, mode, decide, clause_sql, missing):
    result = decidb_cli.execute_raw(f"""SET decide_direct_solve='{mode}';
        SELECT id, x {table('t', ("id", "k", "lo", "hi"), SHARED_ROWS)} DECIDE {decide}
        SUCH THAT x >= 0 AND x <= 9 AND {clause_sql} MINIMIZE sum(power(x - t.id, 2))""")
    assert result.returncode == 0, result.stderr
    warnings, _ = decidb_cli.warnings(result.stderr)
    ours = [w.split("(NULL): ")[1] for w in warnings if "missing (NULL)" in w]
    assert len(ours) == 1 and f"{missing} in '{clause_sql}'" in ours[0], result.stderr


#: `v` and `g` hold no NULL and the table says so; `k` is NULL on row 2 and on all of group 3; `n` on all of group 2.
#: `f` holds on no row of group 3.
DECLARED = """CREATE OR REPLACE TEMP TABLE declared(
        id INT NOT NULL, g INT NOT NULL, k INT, v DOUBLE NOT NULL, n DOUBLE, f BOOL NOT NULL);
    INSERT INTO declared VALUES (1, 1, 1, 2, 1, true), (2, 1, NULL, 3, NULL, false), (3, 2, 2, 1, NULL, true),
        (4, 2, 2, 4, NULL, false), (5, 3, NULL, 2, 2, false), (6, 3, NULL, 2, 2, false);"""


@pytest.mark.usefixtures("unforced_solver")  # a forced backend turns direct solve off
@pytest.mark.parametrize(
    "decide, clause_sql, reads, missing",
    [
        # A reducer over data has a value wherever its group holds one: no read, and nothing to count.
        pytest.param("x REAL", "x <= sum(t.v)", False, {}, id="whole-query"),
        pytest.param("x REAL", "x <= 0.5 * count(*) by (t.g)", False, {}, id="by-a-key-with-no-null"),
        pytest.param("x REAL", "x <= max(sum(t.v) by (t.g))", False, {}, id="over-a-reducer-with-a-value"),
        pytest.param("x REAL", "when t.f: x <= max(t.v) by (t.g)", False, {}, id="under-the-clause's-when"),
        # Each of these may have none, by one cause.
        pytest.param("x REAL", "x <= max(t.n) by (t.g)", True, {0: 2}, id="its-values-are-null"),
        pytest.param("x REAL", "x <= sum(t.v) by (t.k)", True, {0: 3}, id="its-key-is-null"),
        pytest.param("x REAL", "x <= max(max(t.n) by (t.g)) by (t.g)", True, {0: 2}, id="over-a-reducer-with-none"),
        pytest.param("x REAL", "x <= max(when t.f: t.v) by (t.g)", True, {}, id="its-own-when-keeps-no-row"),
        pytest.param("per t.g: x REAL", "x <= sum(per t.k: t.g) by (t.g)", True, {0: 1}, id="its-classes-are-null"),
        # One reducer, whose `when` is the first clause's own and not the second's: group 3 has no value by design.
        pytest.param(
            "x REAL",
            "when t.f: x <= max(t.v) by (t.g) AND x <= max(when t.f: t.v) by (t.g)",
            True,
            {},
            id="one-reducer-of-two-clauses",
        ),
    ],
)
def test_a_limit_is_read_for_missing_data_only_where_it_may_have_none(decidb_cli, decide, clause_sql, reads, missing):
    """A direct plan reads the source once more to count (`__internal_decide_warn_skipped`) only where a limit may have
    no value, and counts what the solver path counts."""
    query = f"""SELECT id, x FROM declared t DECIDE {decide}
        SUCH THAT x >= 0 AND x <= 9 AND {clause_sql} MINIMIZE sum(power(x - t.v, 2))"""
    plan = decidb_cli.execute_raw(f"{DECLARED} SET decide_direct_solve='require'; EXPLAIN (FORMAT JSON) {query}")
    assert "Direct solve rule" in plan.stdout, plan.stdout + plan.stderr
    assert ("__internal_decide_warn_skipped" in plan.stdout) == reads, plan.stdout
    clauses = clause_sql.split(" AND ")
    total = sum(missing.values())
    counted = ", ".join(f"{count} in '{clauses[at]}'" for at, count in missing.items())
    for mode in ("off", "require"):
        result = decidb_cli.execute_raw(f"{DECLARED} SET decide_direct_solve='{mode}'; {query}")
        warnings, rest = decidb_cli.warnings(result.stderr)
        assert warnings == ([f"{missing_data(total)}{counted}."] if total else []), (mode, result.stderr)
        assert not rest.strip(), (mode, result.stderr)


@pytest.mark.parametrize(
    "clause_sql, missing",
    [
        pytest.param(f"x <= at(previous: t.v) {TL}", 0, id="past-the-start"),
        pytest.param("x <= at(first: t.v) over (t.period within t.w)", 1, id="in-no-timeline"),
        pytest.param("per t.product: x <= at(first: t.v) over (t.period within t.w)", 1, id="in-no-timeline-under-per"),
        pytest.param(f"x <= at(t.w previous else 0: t.v) {TL}", 1, id="a-null-offset"),
        pytest.param(f"x <= sum(from next to previous: t.v) {TL}", 0, id="a-reversed-window"),
        pytest.param(f"abs(x - at(previous: x) {TL}) <= 3", 0, id="past-the-start-under-an-abs"),
    ],
)
def test_a_frame_that_finds_no_row_lacks_no_data(decidb_cli, clause_sql, missing):
    """A timeline ends where the user's data does, so a position past its end is no NULL; a NULL `within` key or offset
    is one. Frames are the solver path's alone."""
    rows = ((1, "A", 1, 4, 1), (2, "A", 2, 6, 1), (3, "B", 1, 7, None))
    result = _run(
        decidb_cli,
        f"SELECT id, x {table('t', EDGE, rows)} DECIDE x(INT) SUCH THAT x <= 9 AND {clause_sql} MAXIMIZE sum(x)",
    )
    lacking = [w for w in decidb_cli.warnings(result.stderr)[0] if "constrains nothing" not in w]
    assert lacking == ([f"{missing_data(missing)}{missing} in '{clause_sql}'."] if missing else []), result.stderr


def test_an_objective_that_is_zero_warns(decidb_cli):
    """Every term of the objective has no value, so it is 0 whatever the decisions: any
    feasible answer is optimal, which stderr and EXPLAIN ANALYZE say."""
    sql = _query("x >= 1", objective=f"MAXIMIZE sum(at(5 previous: x) {TL})")
    result = _run(decidb_cli, sql)
    warnings, rest = decidb_cli.warnings(result.stderr)
    assert (
        warnings
        == [
            "the objective is 0 whatever the decisions: each of its terms has no value or a zero factor on every row, so "
            "any feasible answer is optimal."
        ]
        and not rest.strip()
    ), result.stderr
    assert "↳is0whateverthedecisions" in _profile(decidb_cli, sql)


@pytest.mark.parametrize(
    "mode_cli, decide, objective_sql",
    [
        # Each reads its decisions through one part of the model alone.
        pytest.param("decidb_cli", "x(REAL)", "MINIMIZE sum(power(x, 2))", id="a-square"),
        pytest.param("decidb_cli", "x(INT)", "MINIMIZE max(x)", id="an-extremum-column"),
        pytest.param("decidb_cli_gurobi", "x(INT), y(INT)", "MAXIMIZE sum(x * y)", id="a-product"),
    ],
    indirect=["mode_cli"],
)
def test_an_objective_that_reads_a_column_is_no_warning(mode_cli, decide, objective_sql):
    """A square, an extremum's column or a product of decisions is no zero objective."""
    cli = mode_cli
    sql = f"""SELECT id, x {table('t', EDGE, EDGE_ROWS)} DECIDE {decide}
        SUCH THAT x <= 9 AND x >= 1 {"AND y <= 3" if "y" in decide else ""} {objective_sql}"""
    assert not _run(cli, sql).stderr.strip()


def test_a_query_with_no_objective_is_no_warning(decidb_cli):
    """With no objective there is none to be 0."""
    sql = f"SELECT id, x {table('t', EDGE, EDGE_ROWS)} DECIDE x(INT) SUCH THAT x <= 9 AND x >= 1"
    assert not _run(decidb_cli, sql).stderr.strip()


@pytest.mark.parametrize(
    "clause_sql, line, planned",
    [
        # Each window read by its anchor alone: written into its row.
        pytest.param(
            f"x >= sum(from 2 previous to previous else 0: x) {TL} - t.w",
            f"↳sum(from2previoustopreviouselse0:x){TL}iswrittenwhereitisread,withnohelperdecision",
            True,
            id="whole",
        ),
        # A reducer a MIN or MAX reads as a member: written into its row of the link.
        pytest.param(
            "max(sum(t.w * x) by (t.product)) <= 9",
            "↳sum(t.w*x)by(t.product)iswrittenwhereitisread,withnohelperdecision",
            True,
            id="a-reducer",
        ),
        # C's window is C alone: that group of one member is its member; the others keep their columns.
        pytest.param(
            f"x >= max(from previous to next: x) {TL} - 1",
            f"↳max(frompreviousto next:x){TL}:eachgroupofonememberiswrittenwhereitisread,withnohelperdecision",
            False,
            id="groups-of-one-member",
        ),
    ],
)
def test_a_helper_written_where_it_is_read_says_so(decidb_cli, clause_sql, line, planned):
    """A SUM or AVG the plan writes where it is read says so in EXPLAIN. Which groups of a MIN
    or MAX hold one member is the data's, so only EXPLAIN ANALYZE says that under the clause."""
    sql = _query(clause_sql)
    assert line.replace(" ", "") in _profile(decidb_cli, sql)
    assert ("writtenwhere" in _plain(decidb_cli, sql)) == planned
