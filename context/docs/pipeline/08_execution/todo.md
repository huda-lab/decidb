# Stage 08 — Execution: open work

Open work in the tree evaluator and the operator around it. Finished work is in [done.md](done.md). How to work and
the checks: [`../../direct_solve/framework/todo.md`](../../direct_solve/framework/todo.md) § How to work any task in
these todo files.

The timings below are from `benchmark/decide/databases/large.db` on Gurobi, one query at a time, through the spans of
[`../../performance/benchmarking/pipeline_profiler.md`](../../performance/benchmarking/pipeline_profiler.md). A speed
task records its before and after in `../../performance/findings.md`, and the model stays the same:
`test/decide/golden/check.sh` passes without regenerating a golden.

## EXE-6 — Decide whether evaluation runs on several threads

- **Decision needed.** Whether to build it, once the single-threaded work is measured.
- **Problem.** `Finalize` runs on one thread. A node's programs run over windows of 2,048 entries that do not depend on
  each other, and clauses are independent once their nodes are computed. Routing the rows on several threads is
  measured in [done.md](done.md) §1a: it saves at most 14% of the time outside the solver, for a merge of several
  hundred lines.
- **Options.**
  1. Stay on one thread. The code stays simple, and errors are raised in one order.
  2. Run the programs' windows through DuckDB's `TaskExecutor`. The first failing window has to be chosen by its place.
  3. Emit clauses side by side too. Each needs a buffer of its own, since they write to one `SolverInput`.
- **Recommendation.** Measure what share of each query's time the windows hold. Build option 2 only where that share
  is large, and option 3 not in this release.
- **Change.** The measurement and the owner's ruling, recorded in [`../decisions.md`](../decisions.md). A build
  becomes a task of its own.
- **Done when.** The shares are in `../../performance/findings.md` and the ruling is recorded.
