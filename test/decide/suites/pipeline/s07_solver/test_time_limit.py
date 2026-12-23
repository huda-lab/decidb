"""``decide_time_limit``: a solve that reaches it stops with the time limit error, on both backends, and a query that
finishes sooner is untouched. A small limit on a hard MIQP reaches Gurobi's ``GRB_TIME_LIMIT`` branch; the HiGHS cases
each stand in one of its loops that a patch of ours made read the clock. ``suites/messages/test_settings.py`` checks the
setting's default and the values it refuses.
"""

from __future__ import annotations

import re

import pytest

from testkit.harness.config import TIME_LIMIT_ENV, scaled

pytestmark = pytest.mark.timing


# Symmetric MIQP: ~105 INTEGER vars (all interchangeable), equality
# SUM = 30, quadratic objective. The optimal-set cardinality is roughly
# C(105, 30) ~ 10^25 — Gurobi cannot prune the symmetric tree within
# a small time budget on any reasonable hardware, guaranteeing status
# 9 (TIME_LIMIT) when the limit is short.
_PATHOLOGICAL_MIQP_SQL = """
    SELECT l_orderkey, l_linenumber, qty
    FROM lineitem
    WHERE l_orderkey < 100
    DECIDE qty(INT)
    SUCH THAT qty <= 10 AND SUM(qty) = 30
    MINIMIZE SUM(POWER(qty - 2, 2))
"""

# Cheap query that any sane solver finishes in well under a second.
# Used to verify the limit leaves normal workloads alone.
_FAST_QUERY_SQL = """
    SELECT s_suppkey, x FROM supplier
    DECIDE x(BOOL)
    SUCH THAT SUM(x) = 5
    MAXIMIZE SUM(x * s_acctbal)
    LIMIT 10
"""


# Each row's ``IN`` domain is a clique of binaries that all sit in the objective, so HiGHS's MIP setup
# (``HighsCliqueTable::cliquePartition``) spends about a minute querying every pair of the 270,000 binaries.
_CLIQUE_PARTITION_SQL = """
    SELECT i, x
    FROM (SELECT i, (i * 7919) % 1000 + 1 AS w, (i * 104729) % 97 + 1 AS c FROM range(90000) t(i))
    DECIDE x(INT)
    SUCH THAT x IN (0, 1, 3)
        AND SUM(x * c) <= 1000000
    MAXIMIZE SUM(x * w)
"""


# A path of 30,000 y's (y_i + y_(i+1) <= 1), each with its own x <= y. Its two ends differ from the rest, so the
# first partition refinement of HiGHS's symmetry detection (``initializeDetection``, on the main thread before the
# root LP) walks in from both ends, one cell at a time: about 17 s on its own.
_SYMMETRY_PATH_SQL = """
    SELECT count(*) AS n FROM (
        SELECT i, x, y FROM (SELECT i, i // 2 AS ga, (i + 1) // 2 AS gb FROM range(30000) t(i))
        DECIDE x(BOOL), y(REAL)
        SUCH THAT y <= 1 AND x <= y AND per ga: sum(y) by (ga) <= 1 AND per gb: sum(y) by (gb) <= 1
        MAXIMIZE sum(x) + sum(y))
"""

# 100,000 interchangeable (x, y) pairs. HiGHS solves the MIP at its root in under a second, while the symmetry
# search on its worker thread fixes one pair per node and takes about 9 s.
_SYMMETRY_PAIRS_SQL = """
    SELECT count(*) AS n FROM (
        SELECT i, x, y FROM range(100000) t(i)
        DECIDE x(BOOL), y(REAL)
        SUCH THAT y <= x AND y <= 0.5 AND SUM(y) >= 25000
        MINIMIZE SUM(x))
"""

# Benchmark Q3's shape at 30,000 rows: ``SUM(ABS(adj)) <= cap`` is a row over all the rows' columns, and the L0 norm
# adds one binary per row. HiGHS's dominated-columns presolve (``HPresolve::dominatedColumns``) scans that row for
# each column and makes no reduction, so it runs about 25 s.
_DOMINATED_COLUMNS_SQL = """
    SELECT count(*) AS n FROM (
        SELECT i, adj FROM (SELECT i, (i * 7919) % 50 + 1 AS q FROM range(30000) t(i))
        DECIDE adj(REAL)
        SUCH THAT adj BETWEEN -20 AND 20 AND SUM(ABS(adj)) <= 225000 AND norm(adj, 'inf') <= 15
        MINIMIZE SUM(ABS(adj - 0.01 * q)) + 0.5 * norm(adj, 1) + 0.3 * norm(adj, 0, 40))
"""

# Two rows over 50,000 binaries x and 50,000 general integers z. Presolve's probing extracts variable bounds from each
# row (``HighsCliqueTable::extractCliques``) by pairing every binary with every integer of the row: about 30 s.
_CLIQUE_EXTRACTION_SQL = """
    SELECT count(*) AS n FROM (
        SELECT i, x, z FROM (
            SELECT i, (i * 7919) % 1000 + 1 AS a, (i * 104729) % 997 + 1 AS b, (i * 31337) % 991 + 1 AS c,
                   (i * 65537) % 983 + 1 AS d
            FROM range(50000) t(i))
        DECIDE x(BOOL), z(INT)
        SUCH THAT z <= 3 AND SUM(a * x + b * z) <= 5000000 AND SUM(c * x + d * z) <= 5000000
        MAXIMIZE SUM((a + c) * x + (b + d) * z))
"""

# One row over 120,000 integers whose coefficients are distinct and lie in [120000, 240000), so no two have an integral
# ratio. Presolve's parallel-columns pass (``HPresolve::detectParallelRowsAndCols``) puts every column of the row in
# one hash bucket and compares each pair, merging none: about 25 s.
_PARALLEL_COLUMNS_SQL = """
    SELECT count(*) AS n FROM (
        SELECT i, x FROM (SELECT i, 120000 + i AS a, (i * 7919) % 1000 + 1 AS w FROM range(120000) t(i))
        DECIDE x(INT)
        SUCH THAT x <= 3 AND SUM(a * x) <= 1000000000
        MAXIMIZE SUM(w * x))
"""

# 110,000 inequalities a * x + b * z <= 1000, each over its own two integers. A row whose columns appear in no other
# row hashes like every such row, so the same pass's parallel-rows loop puts them all in one bucket and compares each
# pair, reducing none (two inequalities with two singletons each): about 23 s.
_PARALLEL_ROWS_SQL = """
    SELECT count(*) AS n FROM (
        SELECT i, x, z FROM (SELECT i, (i * 7919) % 1000 + 1 AS a, (i * 104729) % 997 + 1 AS b FROM range(110000) t(i))
        DECIDE x(INT), z(INT)
        SUCH THAT a * x + b * z <= 1000
        MAXIMIZE SUM(x + z))
"""


def _limited(cli, seconds):
    """``cli`` under ``decide_time_limit`` = ``seconds``, scaled."""
    return cli.with_env({TIME_LIMIT_ENV: str(scaled(seconds))})


def _run_decidb(cli, sql, *, time_limit=None, subprocess_timeout=30):
    """Run ``sql`` on ``cli`` under ``decide_time_limit`` = ``time_limit`` seconds, scaled, or its default."""
    if time_limit is not None:
        cli = _limited(cli, time_limit)
    return cli.execute_raw(sql, timeout=subprocess_timeout)


class TestTimeLimit:
    def test_a_short_limit_surfaces_the_time_limit_error(self, decidb_cli_gurobi):
        """The limit reaches Gurobi, and its GRB_TIME_LIMIT branch gives the documented message."""
        result = _run_decidb(
            decidb_cli_gurobi,
            _PATHOLOGICAL_MIQP_SQL,
            time_limit=1,
            subprocess_timeout=15,
        )
        combined = result.stderr + result.stdout
        assert re.search(r"Invalid Input Error: the DECIDE query reached the time limit", combined), (
            f"Expected the time limit error but got:\n"
            f"  stdout: {result.stdout[:400]}\n"
            f"  stderr: {result.stderr[:400]}"
        )

    def test_default_does_not_break_normal_queries(self, decidb_cli_gurobi):
        """Under the default limit a cheap query completes."""
        result = _run_decidb(
            decidb_cli_gurobi,
            _FAST_QUERY_SQL,
            time_limit=None,
            subprocess_timeout=10,
        )
        combined = result.stderr + result.stdout
        assert not re.search(r"Invalid Input Error: the DECIDE query reached the time limit", combined), (
            f"Cheap query unexpectedly hit a time limit:\n"
            f"  stdout: {result.stdout[:400]}\n"
            f"  stderr: {result.stderr[:400]}"
        )
        # Some output (a result row or solver-license preamble) must be
        # present — empty stdout would indicate the query never ran.
        assert result.stdout.strip(), f"No stdout from cheap query; stderr was:\n{result.stderr[:400]}"

    def test_highs_limit_bounds_clique_partition(self, decidb_cli_highs):
        """HiGHS stops its objective clique partition at decide_time_limit.

        Each row's ``IN`` domain is a clique of binaries that all sit in the objective, so HiGHS's MIP setup
        (``HighsCliqueTable::cliquePartition``) queries every pair of the 270,000 binaries before it checks its
        clock again. Without the time-limit check in that loop (third_party patch SOL-1) this solve runs past
        30 s; with it, HiGHS returns TIME_LIMIT about 1 s in and the subprocess timeout is never reached.
        """
        result = _run_decidb(decidb_cli_highs, _CLIQUE_PARTITION_SQL, time_limit=1, subprocess_timeout=15)
        combined = result.stderr + result.stdout
        assert re.search(r"Invalid Input Error: the DECIDE query reached the time limit", combined), (
            f"Expected the time limit error but got:\n"
            f"  stdout: {result.stdout[:400]}\n"
            f"  stderr: {result.stderr[:400]}"
        )

    def test_highs_interrupt_reaches_clique_partition(self, decidb_cli_highs):
        """Ctrl-C stops HiGHS inside its objective clique partition, not after it.

        The SOL-1 check in that loop asks HiGHS's MIP limits, which include the interrupt callback, so a Ctrl-C ~3 s
        in stops the solve at once. A clock-only check there would sit out the whole loop (about a minute) under the
        60 s limit, and the subprocess timeout would kill it.
        """
        cli = _limited(decidb_cli_highs, 60)
        result, latency = cli.execute_interrupted(_CLIQUE_PARTITION_SQL, after=scaled(3.0), timeout=15)
        assert "stopped at your request" in result.stderr.lower(), result.stderr[:800]
        assert latency < scaled(10.0), f"interrupt took {latency:.2f}s — expected a stop inside the clique partition"

    def test_highs_limit_bounds_symmetry_detection(self, decidb_cli_highs):
        """HiGHS stops its symmetry detection at decide_time_limit.

        The detection's first refinement runs on the main thread, outside HiGHS's limit checks, for about 17 s.
        Third_party patch BUG-3 checks the clock inside it, so the solve ends with the time-limit error about 1.5 s
        in; without it the subprocess timeout kills the solve.
        """
        result = _run_decidb(decidb_cli_highs, _SYMMETRY_PATH_SQL, time_limit=1.5, subprocess_timeout=5)
        combined = result.stderr + result.stdout
        assert re.search(r"Invalid Input Error: the DECIDE query reached the time limit", combined), (
            f"Expected the time limit error but got:\n"
            f"  stdout: {result.stdout[:400]}\n"
            f"  stderr: {result.stderr[:400]}"
        )

    def test_highs_limit_bounds_dominated_columns(self, decidb_cli_highs):
        """HiGHS stops its dominated-columns presolve at decide_time_limit.

        Presolve checks the clock once per 1,024 reductions, and this pass makes none for about 25 s. The vendored
        patch (BUG-23) checks it once per 1,024 columns, so the solve ends with the time-limit error about 1 s in;
        without it the subprocess timeout kills the solve.
        """
        result = _run_decidb(decidb_cli_highs, _DOMINATED_COLUMNS_SQL, time_limit=1, subprocess_timeout=5)
        combined = result.stderr + result.stdout
        assert re.search(r"Invalid Input Error: the DECIDE query reached the time limit", combined), (
            f"Expected the time limit error but got:\n"
            f"  stdout: {result.stdout[:400]}\n"
            f"  stderr: {result.stderr[:400]}"
        )

    def test_highs_limit_bounds_clique_extraction(self, decidb_cli_highs):
        """HiGHS stops presolve's variable-bound extraction at decide_time_limit.

        Probing pairs every binary of a row with every integer of it, about 30 s here with no clock check. The
        vendored patch (BUG-25) checks the MIP limits once per 2^20 pairs, so the solve ends with the time-limit error
        about 1 s in; without it the subprocess timeout kills the solve.
        """
        result = _run_decidb(decidb_cli_highs, _CLIQUE_EXTRACTION_SQL, time_limit=1, subprocess_timeout=5)
        combined = result.stderr + result.stdout
        assert re.search(r"Invalid Input Error: the DECIDE query reached the time limit", combined), (
            f"Expected the time limit error but got:\n"
            f"  stdout: {result.stdout[:400]}\n"
            f"  stderr: {result.stderr[:400]}"
        )

    def test_highs_limit_bounds_parallel_columns(self, decidb_cli_highs):
        """HiGHS stops presolve's parallel-columns, dual-fixing and stuffing passes at decide_time_limit.

        Presolve checks the clock once per 1,024 reductions, and on this row of 120,000 integer columns three passes
        make none: parallel columns compares every pair (about 25 s), dual fixing and singleton column stuffing scan
        the row once per column (205 s). The vendored patches (BUG-28, BUG-34) check it once per 2^20 compared pairs
        or scanned entries, so the solve ends with the time-limit error about 1 s in; without them the subprocess
        timeout kills the solve.
        """
        result = _run_decidb(decidb_cli_highs, _PARALLEL_COLUMNS_SQL, time_limit=1, subprocess_timeout=5)
        combined = result.stderr + result.stdout
        assert re.search(r"Invalid Input Error: the DECIDE query reached the time limit", combined), (
            f"Expected the time limit error but got:\n"
            f"  stdout: {result.stdout[:400]}\n"
            f"  stderr: {result.stderr[:400]}"
        )

    def test_highs_limit_bounds_parallel_rows(self, decidb_cli_highs):
        """HiGHS stops presolve's parallel-rows pass at decide_time_limit.

        The pass compares every pair of the 110,000 rows and makes no reduction, about 23 s. The vendored patch
        (BUG-28) checks the clock in that loop once per 2^20 compared pairs, so the solve ends with the time-limit
        error about 1 s in; without it the subprocess timeout kills the solve.
        """
        result = _run_decidb(decidb_cli_highs, _PARALLEL_ROWS_SQL, time_limit=1, subprocess_timeout=5)
        combined = result.stderr + result.stdout
        assert re.search(r"Invalid Input Error: the DECIDE query reached the time limit", combined), (
            f"Expected the time limit error but got:\n"
            f"  stdout: {result.stdout[:400]}\n"
            f"  stderr: {result.stderr[:400]}"
        )

    def test_highs_interrupt_reaches_symmetry_detection(self, decidb_cli_highs):
        """Ctrl-C stops HiGHS inside its symmetry detection, not after it.

        The BUG-3 check inside the detection's first refinement asks the interrupt callback too, so a Ctrl-C ~3 s in
        stops the detection at once. HiGHS then solves the root LP to the optimum before its next limit check, so the
        answer comes back rather than the stop message. A clock-only check there would sit out the refinement
        (about 17 s) under the 60 s limit.
        """
        cli = _limited(decidb_cli_highs, 60)
        result, latency = cli.execute_interrupted(_SYMMETRY_PATH_SQL, after=scaled(3.0), timeout=15)
        assert (
            re.search(r"\b30000\b", result.stdout) or "stopped at your request" in result.stderr.lower()
        ), f"  stdout: {result.stdout[:400]}\n  stderr: {result.stderr[:400]}"
        assert latency < scaled(10.0), f"interrupt took {latency:.2f}s — expected a stop inside the symmetry detection"

    def test_highs_solved_mip_does_not_wait_for_symmetry_search(self, decidb_cli_highs):
        """A MIP HiGHS solves at its root returns without waiting for its symmetry search.

        HiGHS cancels the search once the root solves the MIP; BUG-3 checks for that cancellation at every search
        node, not only at the search's leaves, so the whole solve spends about 1.6 s of CPU (3.8 s with 24 copies on 11
        cores, from HiGHS's workers spinning while they wait). Without it the search's thread runs to its end, and the
        solve spends about 22 s. The bound is on CPU time, which other work on the machine stretches far less than it
        stretches wall time (14 s with those 24 copies).
        """
        cli = _limited(decidb_cli_highs, 30)
        result, cpu = cli.execute_counting_cpu(_SYMMETRY_PAIRS_SQL, timeout=60)
        assert re.search(r"\b100000\b", result.stdout), (
            f"Expected the row count 100000 but got:\n"
            f"  stdout: {result.stdout[:400]}\n"
            f"  stderr: {result.stderr[:400]}"
        )
        assert cpu < scaled(10.0), f"the solve spent {cpu:.2f} s of CPU: it waited for the symmetry search"

    def test_sub_second_value_kills_pathological_query(self, decidb_cli_gurobi):
        """A limit below a second is a limit, not 0 and not minutes: the MIQP cannot complete within 0.5 s."""
        result = _run_decidb(
            decidb_cli_gurobi,
            _PATHOLOGICAL_MIQP_SQL,
            time_limit=0.5,
            subprocess_timeout=10,
        )
        combined = result.stderr + result.stdout
        assert re.search(r"Invalid Input Error: the DECIDE query reached the time limit", combined), (
            f"decide_time_limit = 0.5 did not fire on pathological MIQP:\n"
            f"  stdout: {result.stdout[:400]}\n"
            f"  stderr: {result.stderr[:400]}"
        )
