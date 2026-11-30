"""Canonical fixed-point coverage through emitted solver models.

The public SQL surface cannot invoke ``Canon`` twice directly.  The observable
fixed-point contract is that a spelling requiring canonicalization and the
already-canonical spelling it maps to emit byte-identical solver-neutral
models.  This is stronger than comparing optimal values: different rows and
bounds can share an optimum.

The pairs cover side swaps, exact casts, query-wide provenance, reducer scales,
and `when`/`per` wrappers.
"""

import pytest
from testkit.harness.config import DirectSolve, Mode


@pytest.fixture
def decidb_cli(decidb_cli):
    # These tests inspect the solver's model, which direct solve does not build, so they run on the solver path.
    return decidb_cli.under(Mode(direct=DirectSolve.OFF))


_PAIRS = [
    pytest.param(
        """
            SELECT id, x FROM (VALUES (1), (2)) t(id)
            DECIDE x(INT) SUCH THAT 5 >= x MAXIMIZE SUM(x)
        """,
        """
            SELECT id, x FROM (VALUES (1), (2)) t(id)
            DECIDE x(INT) SUCH THAT x <= 5 MAXIMIZE SUM(x)
        """,
        id="side_swap",
    ),
    pytest.param(
        """
            SELECT id, x FROM (VALUES (1), (2)) t(id)
            DECIDE x(INT) SUCH THAT (SELECT 7) >= x + 2 MAXIMIZE SUM(x)
        """,
        """
            SELECT id, x FROM (VALUES (1), (2)) t(id)
            DECIDE x(INT) SUCH THAT x <= (SELECT 7) - 2 MAXIMIZE SUM(x)
        """,
        id="query_wide_bound_rebuild",
    ),
    pytest.param(
        """
            SELECT id, d, lim, x
            FROM (VALUES (1, 2.25::DECIMAL(6,2), 3.25::DECIMAL(8,2))) t(id,d,lim)
            DECIDE x(INT) SUCH THAT x <= 3 AND x + d <= lim MAXIMIZE SUM(x)
        """,
        """
            SELECT id, d, lim, x
            FROM (VALUES (1, 2.25::DECIMAL(6,2), 3.25::DECIMAL(8,2))) t(id,d,lim)
            DECIDE x(INT) SUCH THAT x <= 3 AND x <= lim - d MAXIMIZE SUM(x)
        """,
        id="exact_decimal_cast",
    ),
    pytest.param(
        """
            SELECT id, x FROM (VALUES (1), (2)) t(id)
            DECIDE x(INT) SUCH THAT x <= 9 AND SUM(x) * 2 <= 6 MAXIMIZE SUM(x)
        """,
        """
            SELECT id, x FROM (VALUES (1), (2)) t(id)
            DECIDE x(INT) SUCH THAT x <= 9 AND 2 * SUM(x) <= 6 MAXIMIZE SUM(x)
        """,
        id="reducer_scale",
    ),
    pytest.param(
        """
            SELECT id, x FROM (VALUES (1), (2)) t(id)
            DECIDE x(INT) SUCH THAT x <= 9 AND 2 * (SUM(x) - 1) <= 4 MAXIMIZE SUM(x)
        """,
        """
            SELECT id, x FROM (VALUES (1), (2)) t(id)
            DECIDE x(INT) SUCH THAT x <= 9 AND 2 * SUM(x) <= 6 MAXIMIZE SUM(x)
        """,
        id="factor_over_a_sum",
    ),
    pytest.param(
        """
            SELECT id, x FROM (VALUES (1), (2)) t(id)
            DECIDE x(INT) SUCH THAT x <= 9 AND (SUM(x) + 1) / 2 <= 3 MAXIMIZE SUM(x)
        """,
        """
            SELECT id, x FROM (VALUES (1), (2)) t(id)
            DECIDE x(INT) SUCH THAT x <= 9 AND SUM(x) / 2 <= 2.5 MAXIMIZE SUM(x)
        """,
        id="divisor_over_a_sum",
    ),
    pytest.param(
        """
            SELECT id, grp, active, x
            FROM (VALUES (1,'a',true),(2,'a',false),(3,'b',true),(4,'b',true))
                 t(id,grp,active)
            DECIDE x(INT)
            SUCH THAT when active per grp: 3 >= SUM(x) by (grp) AND x <= 2
            MAXIMIZE SUM(x)
        """,
        """
            SELECT id, grp, active, x
            FROM (VALUES (1,'a',true),(2,'a',false),(3,'b',true),(4,'b',true))
                 t(id,grp,active)
            DECIDE x(INT)
            SUCH THAT when active per grp: SUM(x) by (grp) <= 3 AND x <= 2
            MAXIMIZE SUM(x)
        """,
        id="when_per_wrapper",
    ),
]


@pytest.mark.parametrize(("written", "canonical"), _PAIRS)
def test_canonical_spelling_is_model_fixed_point(decidb_cli, tmp_path, written, canonical):
    written_dump = decidb_cli.dump_model(written, tmp_path / "written.dump")
    canonical_dump = decidb_cli.dump_model(canonical, tmp_path / "canonical.dump")
    assert written_dump == canonical_dump
