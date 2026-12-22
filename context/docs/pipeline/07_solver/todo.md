# Stage 07 — Solver: open work

Open work in the backends and their limits. Finished work is in [done.md](done.md).

How to work and the checks: [`../../direct_solve/framework/todo.md`](../../direct_solve/framework/todo.md) § How to work
any task in these todo files.

## EXE-7 — Hand the rows to the solver in one call

- **Decision needed.** Whether to do it. `../../performance/findings.md` § Backend loading proposes no change here: one
  call saves at most 0.66 s on Q10, whose solve takes 72 s.
- **Problem.** Gurobi gets one `GRBaddconstr` per row, and HiGHS packs the same rows into a second compressed matrix
  before `passModel`. With the model's rows in one matrix, both steps repeat what the model already holds.
- **Options.**
  1. Pass the matrix through `GRBaddconstrs`, and copy it as it is for HiGHS. The per-row loop and the packing go.
  2. Leave both loaders as they are, reading rows out of the matrix.
- **Recommendation.** Option 1, if the loaders get shorter. The case is less code; the time is a side effect.
- **Change.** `GurobiSession::Load` and the HiGHS loader, and the paragraph of `findings.md`.
- **Done when.** Both loaders are shorter, the goldens are unchanged on both backends, and the tests pass:
  `./test/decide/run_tests.sh -n 2 -k s07_solver`.
