# Stage 08 — Execution: open work

Open work in the tree evaluator and the operator around it. Finished work is in [done.md](done.md). How to work and
the checks: [`../../direct_solve/framework/todo.md`](../../direct_solve/framework/todo.md) § How to work any task in
these todo files.

The timings below are from `benchmark/decide/databases/large.db` on Gurobi, one query at a time, through the spans of
[`../../performance/benchmarking/pipeline_profiler.md`](../../performance/benchmarking/pipeline_profiler.md). A speed
task records its before and after in `../../performance/findings.md`, and the model stays the same:
`test/decide/golden/check.sh` passes without regenerating a golden.

## EXE-1 — Number variants with the hash table

- **Problem.** `SELECT l_orderkey, x FROM lineitem DECIDE per l_orderkey: x(INT) SUCH THAT x <= l_quantity MAXIMIZE
  sum(x)` takes 3.5 s over 1,000,000 rows, 3.1 s of it in `execution.tree_model`. About 80% of the samples of
  `Finalize` are in `DecideModelEmitter::Variants`, which builds a `vector<Value>` per entry (`Identity`) and numbers
  them in a `std::map` that compares boxed values. `x(BOOL)` with `per l_orderkey: x <= l_quantity` takes 4.5 s there
  and 1.8 GB. None of the 15 profiler queries reaches this path.
- **Change.** Number the variants and their classes with `DecideKeyMap`, a vector at a time, from the entry columns the
  container holds. The class and signature columns are read in place, and a frame's keys are ids. No `Value` is made per
  entry; one is made for a variant only when a message names it. The numbers stay as they are: by value, or by first
  row where a field reads a decision's instance or a frame's keys. A P query of this shape joins
  `benchmark/decide/queries/`.
- **Done when.** The query above spends under 0.5 s in `execution.tree_model`, `Variants` holds no `std::map`, and the
  tests pass: `./test/decide/run_tests.sh -n 2 -k "s08_execution or scopes or variants_null_empty or frames"`.

## EXE-2 — Group a clause's rows in vectors

- **Problem.** `execution.tree_model` takes 373 ms on Q4, 225 on Q1, 162 on P4 and 161 on Q8, and most of its samples
  on these queries are in `DecideModelEmitter::Groups`. It walks the clause's rows once per question, one row at a
  time: `GroupRowsByShape` calls a `std::function` per row and, under a `per K:`, inserts each row's class into two
  `std::set`s; filters, NULLs and active rows are each a `vector<bool>` over every row.
- **Change.** Hold a clause's kept rows as a selection and its masks as DuckDB `ValidityMask`s, empty while every row is
  valid, and answer the questions of `Groups`, `GroupRowsByShape`, `ReadGroupedTerms` and `ReadInReducer` in as few
  passes as their order allows. Classes are dense slots, so a count of them needs an array and no set. Sample the
  functions first and leave alone those that cost nothing.
- **Needs.** EXE-1, which edits the same file.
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
- **Recommendation.** Measure what share of each query's time the windows hold after EXE-1 and EXE-2. Build option 2
  only where that share is large, and option 3 not in this release.
- **Change.** The measurement and the owner's ruling, recorded in [`../decisions.md`](../decisions.md). A build
  becomes a task of its own.
- **Needs.** EXE-1 and EXE-2.
- **Done when.** The shares are in `../../performance/findings.md` and the ruling is recorded.
