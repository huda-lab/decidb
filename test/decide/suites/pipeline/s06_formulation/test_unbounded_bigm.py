"""A Big-M rewrite over an unbounded decision variable is refused, not guessed.

ABS, MIN/MAX and ``<>`` are encoded with an indicator and a constant M that has to
dominate the reachable magnitude of the row. DeciDB derives M from the actual
variable boxes and the evaluated coefficients. When a contributing variable has no
finite bound there is no such constant — and the failure mode of guessing one is the
worst kind: a query with a guessed M that the true range exceeds does not error, it
silently cuts the feasible region and returns a confidently wrong optimum.

DeciDB used to take ``max(M, 1e6)`` in exactly that situation for MIN/MAX and ``<>``,
while the ABS path already refused. The two now agree, on **both** backends: the
alternative — leaving one backend on the 1e6 floor — means the same query answers
correctly on Gurobi and wrongly on HiGHS, with no story for the divergence. There is
no fixed Big-M anywhere in DeciDB any more.

The refusal names the column that has no finite bound and the construct that needs one, and points at
the clause. It fires
only when the bound is genuinely unknowable: a box derived by implied-bound
propagation counts, and so does one derived for an ABS auxiliary, which is why
``MAX(ABS(x - 5)) >= 3`` over a bounded ``x`` still answers.

**It is a property of the LOWERING path, not of the query.** A backend that expresses
the construct natively needs no Big-M and therefore no bound, so it answers — see
``suites/pipeline/s06_formulation/test_native_constructs.py``. The invariant these tests defend is not "every backend
refuses"; it is "no backend answers *wrongly*". Where both must lower, both refuse, and
identically. That is why the cases below pin ``DECIDB_NATIVE_CONSTRUCTS=off``: the
claim is about the encoding, and running them on whatever the host happens to support
would test the host instead.

Covers:
  - test_hard_minmax_over_unbounded_variable_is_refused: the MIN/MAX path
  - test_not_equal_over_unbounded_variable_is_refused: per-row and aggregate ``<>``
  - test_composed_minmax_over_unbounded_variable_is_refused: the auxiliary-family path
  - test_refusal_is_identical_on_both_backends: the divergence this closes
  - test_derived_bound_still_answers: propagation and ABS boxing are real bounds
  - test_abs_auxiliary_box_is_derived: the ABS auxiliary gets a finite column box
"""

import os
import re
import tempfile

import pytest

from suites.language.scope_cases import answer, scope_solver  # noqa: F401 -- fixture
from testkit.harness.output import DeciDBCliError
from testkit.harness.config import Mode, Native
from testkit.judge.alignment import by_data
from testkit.judge.answer import judge_against_oracle, judge_language, judge_rows
from testkit.oracle.language import Abs, AnrModel, Decision, Objective, Var, clause, ge, le, reduce
from testkit.oracle.model import ObjSense, SolverStatus, VarType
from testkit.oracle.tolerance import QUADRATIC
from testkit.judge.errors import UNBOUNDED

# Three rows is enough for every shape here; the point is the model, not the data.
_ROWS = "(VALUES (1),(2),(3)) t(id)"
_IDS = [(1,), (2,), (3,)]


def test_hard_minmax_over_unbounded_variable_is_refused(decidb_cli):
    """``MAX(x) >= 5`` lowered needs an indicator, and an indicator needs a finite M."""
    lowering = decidb_cli.under(Mode(native=Native.OFF))
    lowering.assert_error_at(
        f"""
        SELECT id, x FROM {_ROWS}
        DECIDE x(REAL)
        SUCH THAT MAX(x) >= 5
        MINIMIZE SUM(x)
    """,
        kind="Invalid Input Error",
        at="MAX(x) >= 5",
        word="'x' has no finite bound, which MIN or MAX needs",
    )


@pytest.mark.parametrize("constraint", ["x <> 5", "SUM(x) <> 5"])
def test_not_equal_over_unbounded_variable_is_refused(decidb_cli, constraint):
    """Both ``<>`` spellings are disjunctions, and a disjunction needs a finite M.

    Per-row expands in place; the aggregate form is deferred until the flat columns
    exist. They took the same 1e6 floor and now take the same refusal.
    """
    lowering = decidb_cli.under(Mode(native=Native.OFF))
    lowering.assert_error_at(
        f"""
        SELECT id, x FROM {_ROWS}
        DECIDE x(INT)
        SUCH THAT {constraint}
        MAXIMIZE SUM(x)
    """,
        kind="Invalid Input Error",
        at=constraint,
        word="'x' has no finite bound, which <> needs",
    )


def test_composed_minmax_over_unbounded_variable_is_refused(decidb_cli):
    """A composed reducer pins a global auxiliary, which needs a family-wide M.

    ``x >= -100`` bounds x from below only, which is what keeps implied-bound
    propagation from supplying an upper bound and lets this reach the auxiliary
    Big-M at all.
    """
    lowering = decidb_cli.under(Mode(native=Native.OFF))
    lowering.assert_error_at(
        f"""
        SELECT id, x FROM {_ROWS}
        DECIDE x(REAL)
        SUCH THAT x >= -100 AND SUM(x) + MAX(x) >= -10
        MINIMIZE SUM(x)
    """,
        kind="Invalid Input Error",
        at="SUM(x) + MAX(x) >= -10",
        word="'x' has no finite bound, which MIN or MAX needs",
    )


def test_refusal_is_identical_on_both_backends(decidb_cli_highs, decidb_cli_gurobi):
    """The divergence this closes: where both backends lower, both give one answer.

    Leaving HiGHS on the 1e6 floor would mean this query errors on Gurobi and returns
    a quietly wrong optimum on HiGHS — one right answer and one wrong one, with no
    story for the difference. Both now refuse, in the same words.

    Pinned to the lowering path on purpose. A backend that expresses MIN/MAX natively
    answers this query correctly, so the two backends *do* differ once native paths
    exist — but nobody gets a wrong answer, which is the invariant that matters.
    """
    sql = f"""
        SELECT id, x FROM {_ROWS}
        DECIDE x(REAL)
        SUCH THAT MAX(x) >= 5
        MINIMIZE SUM(x)
    """
    lowering = {"DECIDB_NATIVE_CONSTRUCTS": "off"}
    with pytest.raises(DeciDBCliError) as highs_error:
        decidb_cli_highs.with_env(lowering).execute(sql)
    with pytest.raises(DeciDBCliError) as gurobi_error:
        decidb_cli_gurobi.with_env(lowering).execute(sql)
    assert highs_error.value.message == gurobi_error.value.message
    for cli in (decidb_cli_highs, decidb_cli_gurobi):
        cli.with_env(lowering).assert_error_at(
            sql, kind="Invalid Input Error", at="MAX(x) >= 5", word="no finite bound"
        )


def test_derived_bound_still_answers(decidb_cli, scope_solver):
    """A bound DeciDB can derive is a bound. The refusal must not over-fire.

    Two derivations are exercised. ``SUM(x) <= 10`` with the default ``x >= 0``
    floor gives implied-bound propagation ``x <= 10``. And ``MAX(ABS(x - 5)) >= 3``
    reaches the outer indicator through an ABS auxiliary, whose own column box is
    derived from x's — without that, the outer Big-M would see an unbounded column
    and refuse a query whose bound was there to be computed. Each answer is judged by the
    language oracle.
    """
    lowering = decidb_cli.under(Mode(native=Native.OFF))
    x = Var("x")
    model = AnrModel([{"id": i} for (i,) in _IDS], [Decision("x", var_type=VarType.CONTINUOUS)])
    minimize = Objective(ObjSense.MINIMIZE, reduce("sum", x))
    for written, clauses in (
        ("SUM(x) <= 10 AND MAX(x) >= 5", [clause(le(reduce("sum", x), 10)), clause(ge(reduce("max", x), 5))]),
        (
            "x >= 4 AND x <= 20 AND MAX(ABS(x - 5)) >= 3",
            [clause(ge(x, 4)), clause(le(x, 20)), clause(ge(reduce("max", Abs(x - 5)), 3))],
        ),
    ):
        rows = answer(lowering, f"SELECT id, x FROM {_ROWS} DECIDE x(REAL) SUCH THAT {written} MINIMIZE SUM(x)")
        expected = model.solve(scope_solver, clauses, minimize)
        assert expected.status == SolverStatus.OPTIMAL
        reached = judge_language(model, sorted(rows, key=lambda row: row["id"]), clauses, minimize)
        assert reached == pytest.approx(expected.objective, abs=QUADRATIC)


def test_abs_auxiliary_box_is_derived(decidb_cli):
    """On the lowering path, every column must carry a finite box.

    Read off the model dump rather than the answer, because a too-wide box does not
    change the optimum here — it changes the Big-M every later rewrite derives from
    it, and (before this) whether the query was refused at all. With ``x in [4, 20]``
    the auxiliary ranges over ``|x - 5| in [0, 15]``, so its upper bound is finite and
    the outer hard-MAX gets a real Big-M instead of a refusal.

    Pinned to the lowering path (``DECIDB_NATIVE_CONSTRUCTS=off``) deliberately: that
    is the path where the box is load-bearing. A backend that expresses ABS natively
    adds a free argument column on purpose — it needs no Big-M, which is exactly the
    capability's payoff — so "no unbounded column anywhere" is a claim about lowering,
    not about the model in general. See test_native_abs_needs_no_bound.
    """
    sql = f"""
        SELECT id, x FROM {_ROWS}
        DECIDE x(REAL)
        SUCH THAT x >= 4 AND x <= 20 AND MAX(ABS(x - 5)) >= 3
        MINIMIZE SUM(x)
    """
    with tempfile.TemporaryDirectory() as tmp:
        dump_path = os.path.join(tmp, "model.dump")
        cli = decidb_cli.with_env({"DECIDB_DUMP_MODEL": dump_path, "DECIDB_NATIVE_CONSTRUCTS": "off"})
        cli.execute(sql)
        with open(dump_path) as f:
            dump = f.read()

    assert "num_genconstrs: 0" in dump, f"expected the lowering path:\n{dump}"
    uppers = [float(m) for m in re.findall(r"^col \d+: lb=\S+ ub=(\S+)", dump, re.MULTILINE)]
    assert uppers, f"no columns in dump:\n{dump}"
    assert all(ub < 1e20 for ub in uppers), f"an unbounded column survived; every box should be derived:\n{dump}"


def test_native_path_reports_unbounded_rather_than_the_integer_ceiling(decidb_cli_gurobi):
    """The other half of "no backend answers *wrongly*" — the NATIVE path.

    A backend that expresses ``<>`` itself needs no Big-M and so never meets the
    refusal above. That is correct, and for a bounded query it is strictly better:
    see ``test_native_path_still_answers_a_bounded_query`` below.

    But it left the unbounded query with nothing checking it at all. No solver can
    represent an unbounded integer — both cap the column near 2e9 — so the solve came
    back OPTIMAL with ``x = 2147483647``, a confidently wrong answer to a query with no
    answer. Exactly the failure mode the Big-M refusal exists to prevent, reached by
    the one route that skipped it.

    Pinned to Gurobi, not just to ``NATIVE_CONSTRUCTS=force``: forcing native only asks
    for the native path where the backend HAS one, and HiGHS does not express ``<>``
    itself. Under ``DECIDB_FORCE_SOLVER=highs`` this query still lowers and still meets
    the Big-M refusal above — correct behaviour, and a different test.
    """
    native = decidb_cli_gurobi.under(Mode(native=Native.FORCE))
    sql = f"""
        SELECT id, x FROM {_ROWS}
        DECIDE x(INT)
        SUCH THAT x >= 0 AND SUM(x) <> 500
        MAXIMIZE SUM(x)
    """
    native.assert_error(sql, verdict=UNBOUNDED)
    # The answer is no integer ceiling.
    assert "2147483647" not in native.execute_raw(sql).stderr


def test_native_path_still_answers_a_bounded_query(decidb_cli_gurobi):
    """The ceiling check must not become a second refusal.

    Same open box as above, but MINIMIZE — so nothing pushes ``x`` at the ceiling and
    the optimum is a real 0. A backend that can express ``<>`` natively answers it,
    and that capability is the reason the check keys on the returned VALUE rather
    than on the box being open. Gurobi-pinned for the same reason as above.
    """
    native = decidb_cli_gurobi.under(Mode(native=Native.FORCE))
    rows, cols = native.execute(
        f"""
        SELECT id, x FROM {_ROWS}
        DECIDE x(INT)
        SUCH THAT x >= 0 AND SUM(x) <> 500
        MINIMIZE SUM(x)
    """
    )
    # Every x from 0 to 2 on each row: no larger value can lower the sum.
    judge_rows(
        sorted((dict(zip(cols, row)) for row in rows), key=lambda row: row["id"]),
        {f"x{i}": range(3) for i in range(3)},
        lambda a: sum(a.values()) != 500,
        lambda a: sum(a.values()),
        maximize=False,
    )


def test_a_large_user_written_bound_is_not_mistaken_for_the_ceiling(decidb_cli, oracle_solver):
    """A bound the user wrote is answered against, however large.

    The ceiling check only fires on a column the query left open. One bounded at
    2e9 is a real optimum at 2e9, not a solver artefact.
    """
    rows, cols = decidb_cli.execute(
        f"""
        SELECT id, x FROM {_ROWS}
        DECIDE x(INT)
        SUCH THAT x >= 0 AND x <= 2000000000
        MAXIMIZE SUM(x)
    """
    )
    oracle_solver.create_model("large_user_written_bound")
    for i in range(len(_IDS)):
        oracle_solver.add_variable(f"x_{i}", VarType.INTEGER, lb=0.0, ub=2e9)
    oracle_solver.set_objective({f"x_{i}": 1.0 for i in range(len(_IDS))}, ObjSense.MAXIMIZE)
    result = oracle_solver.solve()
    assert result.status == SolverStatus.OPTIMAL
    judge_against_oracle(rows, cols, result, by_data(_IDS, ["x"]))
