"""The `decide_mip_gap` setting: the relative gap a DECIDE solve may stop at.

The default, 0, proves the optimum. `suites/language/declarations/test_keyed_decisions.py::test_keyed_mixed_when_per`
sets 1e-4 and is oracle-compared on both backends.
"""

from __future__ import annotations

import pytest


@pytest.mark.smoke
def test_negative_mip_gap_rejected(decidb_cli):
    decidb_cli.assert_error_at("SET decide_mip_gap = -1e-4;", kind="Invalid Input Error", word="decide_mip_gap")


def test_default_mip_gap_is_zero(decidb_cli):
    rows, _ = decidb_cli.execute("SELECT current_setting('decide_mip_gap') AS gap;")
    assert rows == [(0.0,)]
