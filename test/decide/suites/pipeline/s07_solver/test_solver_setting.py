"""``decide_solver``: which solver answers a query under each value, and whether a rule may answer it instead.

A profiled run (``DECIDB_PROFILE``) names the backend that loaded a model in a span of its own (``gurobi.load``,
``highs.load``), and ``EXPLAIN`` names the rule that answered. The values the setting takes and refuses are in
``suites/messages/test_settings.py``.

Cites: guide §10, guide §11.
"""

from __future__ import annotations

import re

import pytest

from suites.direct.oracle_common import without_gurobi
from testkit.harness.config import DirectSolve, Mode
from testkit.judge.errors import assert_error_text

pytestmark = pytest.mark.usefixtures("unforced_solver")

_SOURCE = "FROM (VALUES (1, 4), (2, 9), (3, 5)) t(id, v)"

#: A limit on how many rows may be chosen, which a rule answers.
_RULE = f"SELECT id, x {_SOURCE} DECIDE x(BOOL) SUCH THAT sum(x) <= 1 MAXIMIZE sum(v * x)"
#: Two limits, which no rule answers.
_NO_RULE = f"SELECT id, x {_SOURCE} DECIDE x(BOOL) SUCH THAT sum(x) <= 1 AND sum(v * x) <= 8 MAXIMIZE sum(v * x)"


def _loaded(stderr: str) -> set[str]:
    """The backends that loaded a model in a profiled run."""
    return set(re.findall(r'"name":"(gurobi|highs)\.load"', stderr))


@pytest.mark.parametrize(
    ("setting", "sql", "loaded"),
    [
        ("auto", _RULE, set()),
        ("auto", _NO_RULE, {"gurobi"}),
        ("gurobi", _RULE, {"gurobi"}),
        ("gurobi", _NO_RULE, {"gurobi"}),
        ("highs", _RULE, {"highs"}),
        ("highs", _NO_RULE, {"highs"}),
    ],
    ids=["auto-rule", "auto-no-rule", "gurobi-rule", "gurobi-no-rule", "highs-rule", "highs-no-rule"],
)
def test_the_setting_names_what_answers(decidb_cli, decidb_cli_gurobi, setting, sql, loaded):
    """``auto`` lets a rule answer and otherwise takes Gurobi, which this installation has (``decidb_cli_gurobi`` skips
    without it); a named solver answers every query, one a rule could answer included. The rules stay on whatever the
    run's switch says: they are half of what ``auto`` means."""
    cli = decidb_cli.under(Mode(direct=DirectSolve.AUTO))
    result = cli.with_env({"DECIDB_PROFILE": "1"}).execute_raw(f"SET decide_solver='{setting}'; {sql}")
    assert _loaded(result.stderr) == loaded, result.stderr
    plan = cli.execute_raw(f"SET decide_solver='{setting}'; EXPLAIN {sql}").stdout
    assert ("Direct solve rule" in plan) is (not loaded), plan


def test_a_solver_is_chosen_query_by_query(decidb_cli, decidb_cli_gurobi):
    """The setting holds for the queries after it, in one session, and ``RESET`` returns to ``auto``."""
    profiled = decidb_cli.with_env({"DECIDB_PROFILE": "1"})
    script = f"SET decide_solver='highs'; {_NO_RULE}; RESET decide_solver; {_NO_RULE};"
    loads = re.findall(r'"name":"(gurobi|highs)\.load"', profiled.execute_script(script).stderr)
    assert list(dict.fromkeys(loads)) == ["highs", "gurobi"]


def test_a_solver_the_installation_lacks_is_refused_when_it_is_set(decidb_exe_path, tmp_path):
    """Without a Gurobi licence ``SET`` refuses the name, and ``auto`` answers on HiGHS."""
    run = without_gurobi(decidb_exe_path, tmp_path)
    assert_error_text(
        run("SET decide_solver='gurobi'").stderr,
        kind="Invalid Input Error",
        at="gurobi",
        word="decide_solver 'gurobi' is not available on this installation",
    )
    answered = run(_NO_RULE)
    assert (answered.returncode, sorted(answered.stdout.split())) == (
        0,
        ["1|0", "2|0", "3|1"],
    ), answered.stderr
