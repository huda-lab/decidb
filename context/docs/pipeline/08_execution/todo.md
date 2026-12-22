# Stage 08 — Execution: open work

Open work in the tree evaluator and the operator around it. Finished work is in [done.md](done.md). How to work and
the checks: [`../../direct_solve/framework/todo.md`](../../direct_solve/framework/todo.md) § How to work any task in
these todo files.

The timings below are from `benchmark/decide/databases/large.db` on Gurobi, one query at a time, through the spans of
[`../../performance/benchmarking/pipeline_profiler.md`](../../performance/benchmarking/pipeline_profiler.md). A speed
task records its before and after in `../../performance/findings.md`, and the model stays the same:
`test/decide/golden/check.sh` passes without regenerating a golden.

## EXE-2 — Group a clause's rows in vectors

- **Problem.** `execution.tree_model` takes 373 ms on Q4, 225 on Q1, 162 on P4 and 161 on Q8, and most of its samples
  on these queries are in `DecideModelEmitter::Groups`. It walks the clause's rows once per question, one row at a
  time: `GroupRowsByShape` calls a `std::function` per row and, under a `per K:`, inserts each row's class into two
  `std::set`s; filters, NULLs and active rows are each a `vector<bool>` over every row.
- **Change.** Hold a clause's kept rows as a selection and its masks as DuckDB `ValidityMask`s, empty while every row is
  valid, and answer the questions of `Groups`, `GroupRowsByShape`, `ReadGroupedTerms` and `ReadInReducer` in as few
  passes as their order allows. Classes are dense slots, so a count of them needs an array and no set. Sample the
  functions first and leave alone those that cost nothing.
- **Done when.** `execution.tree_model` falls on Q1, Q4, Q8 and P4 with the file no longer than it was, and the tests pass:
  `./test/decide/run_tests.sh -n 2 -k "s08_execution or reducers or scopes or variants_null_empty"`.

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
- **Recommendation.** Measure what share of each query's time the windows hold after EXE-2. Build option 2
  only where that share is large, and option 3 not in this release.
- **Change.** The measurement and the owner's ruling, recorded in [`../decisions.md`](../decisions.md). A build
  becomes a task of its own.
- **Needs.** EXE-2.
- **Done when.** The shares are in `../../performance/findings.md` and the ruling is recorded.
