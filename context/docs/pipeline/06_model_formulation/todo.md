# Stage 06 — Model formulation: open work

Open work in the linearizations this stage emits. Finished work is in [done.md](done.md). How to work and the checks:
[`../../direct_solve/framework/todo.md`](../../direct_solve/framework/todo.md) § How to work any task in these todo
files.

## SQUARE-LIFT — HiGHS answers a square of several query-wide decisions

- **Decision needed.** Which squares of several decisions the solver path rewrites into a square of one.
- **Problem.** On HiGHS, a square of an expression of several decisions raises "squaring an expression of more than
  one decision is not supported" (`singular_quadratic`, `../05_optimizer/done.md` § The model-class gate), so a user
  without Gurobi has no answer for a least-squares fit such as
  `MINIMIZE SUM(POWER(ps_availqty - a - b*ps_supplycost, 2))` with `a` and `b` query-wide. Written by hand with a row
  decision `z = ps_availqty - a - b*ps_supplycost` and `SUM(POWER(z, 2))`, HiGHS answers that fit in 0.19 s at 9,600
  rows with Gurobi's objective to 1e-15 (`../../direct_solve/rules/a4_bounded_least_squares/todo.md` D5). The same
  rewrite of a square of row decisions, `2*x + y - ps_availqty`, fails on HiGHS: a solve error after 207 s at 9,600
  rows, the time limit after 348 s at 100,000 (`../../direct_solve/rules/a6_rank_one_least_squares/todo.md` D3). The
  rewrite keeps the flat valley of a rank-deficient square, so it is safe only where the valley does not arise.
- **Options.**
  1. Rewrite a square whose decisions are all query-wide. One structural test on the square, no case list; a square
     with a row or keyed decision keeps the gate's error. A fit whose data do not fix the parameters (every cost
     equal) still has a valley, and must be shown to answer.
  2. Option 1, and keyed decisions too (one fit per supplier). Wider, but HiGHS's answer on many small fits in one
     model is unmeasured.
  3. Rewrite every square of several decisions. Shapes like A6's then go from a clear error to a solve error or a time
     limit after minutes, which is worse than today.
- **Recommendation.** Option 1, widened to keyed decisions (option 2) only if HiGHS answers the per-supplier fit as
  well.
- **Change.** Where the backend declares `singular_quadratic` unsupported, rewrite each square in scope, before the
  model-class gate reads the objective, into a square of a new continuous row helper `z` with the row `z = expr`. The
  gate then sees squares of one decision. Gurobi's model is unchanged. The helper is not an answer column.
- **Done when.** Under `DECIDB_FORCE_SOLVER=highs`, tests against the oracle show: the query-wide fit answers with the
  oracle's objective; a fit whose data do not fix the parameters answers with the oracle's objective; a square of row
  decisions still raises the gate's error. `./test/decide/run_tests.sh -k <the new tests>` and
  `DECIDB_FORCE_SOLVER=highs ./test/decide/run_tests.sh -k <the new tests>` pass.
