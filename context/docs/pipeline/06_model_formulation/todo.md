# Stage 06 — Model formulation: open work

Open work in the linearizations this stage emits. Finished work is in [done.md](done.md). How to work and the checks:
[`../../direct_solve/framework/todo.md`](../../direct_solve/framework/todo.md) § How to work any task in these todo
files.

## SQUARE-LIFT — HiGHS answers a square of several shared decisions

- **Ruling (owner, 2026-11-30).** The rewrite covers a square whose decisions are all shared by rows, query-wide or
  keyed; a square with a row decision keeps the gate's error. Measured on 100,000 rows of `partsupp`, the rewritten fit
  of `ps_availqty` on `ps_supplycost` runs on HiGHS with Gurobi's error total to the last digit: one query-wide fit in
  13.7 s, one fit per supplier (1,250 fits, `per ps_suppkey`) in 77 s. Gurobi answers both as written in under 0.1 s.
  The rewrite turns HiGHS's refusal into a correct, slow answer.
- **Problem.** On HiGHS, a square of an expression of several decisions raises "squaring an expression of more than
  one decision is not supported" (`singular_quadratic`, `../05_optimizer/done.md` § The model-class gate), so a user
  without Gurobi has no answer for a least-squares fit such as
  `MINIMIZE SUM(POWER(ps_availqty - a - b*ps_supplycost, 2))` with `a` and `b` shared by rows. The same rewrite of a
  square of row decisions, `2*x + y - ps_availqty`, fails on HiGHS: a solve error after 207 s at 9,600 rows, the time
  limit after 348 s at 100,000 (`../../direct_solve/rules/a6_rank_one_least_squares/todo.md` D3). The rewrite keeps
  the flat valley of a rank-deficient square, so it is safe only where the valley does not arise.
- **Change.** Where the backend declares `singular_quadratic` unsupported, rewrite each square whose decisions are all
  shared by rows, before the model-class gate reads the objective, into a square of a new continuous row helper `z`
  with the row `z = expr`. The gate then sees squares of one decision. Gurobi's model is unchanged. The helper is not
  an answer column.
- **Done when.** Under `DECIDB_FORCE_SOLVER=highs`, tests against the oracle show: a query-wide fit and a keyed fit
  answer with the oracle's objective; a fit whose data do not fix the parameters (every cost equal) answers with the
  oracle's objective; a square of row decisions still raises the gate's error. `./test/decide/run_tests.sh -k <the new
  tests>` and `DECIDB_FORCE_SOLVER=highs ./test/decide/run_tests.sh -k <the new tests>` pass.
