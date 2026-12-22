# Stage 06 — Model formulation: open work

Open work in the linearizations this stage emits. Finished work is in [done.md](done.md). How to work and the checks:
[`../../direct_solve/framework/todo.md`](../../direct_solve/framework/todo.md) § How to work any task in these todo
files.

## EXE-3 — Store the model's rows as one matrix

- **Problem.** Each model row is a `ModelConstraint`: two heap vectors and a `ConstraintProvenance` with strings and
  vectors. Q10 at `large` (5,000,000 columns, 6,000,000 rows) spends 0.40 s building them and 0.41 s freeing the model,
  and holds about 340 bytes per row beyond its coefficients (`../../performance/findings.md` § Model construction). A
  clause's rows are one compressed matrix up to `ClauseEmittedRows`, and are then copied out into separate rows.
- **Change.** `SolverModel` and `SolverInput::global_constraints` hold compressed sparse rows: one array each for
  starts, columns, coefficients, senses and bounds. The linearizers append to it. Provenance is one record per clause
  and a group number per row, and a name is read when a message needs it. The backends, the model dump and the
  diagnosis engines read the matrix, and `ModelConstraint` goes with no adapter left behind. If the diagnosis engines
  do not fit one sitting, stop with a plan that splits the task.
- **Done when.** Q10's peak memory and its `model.build` and `solver.cleanup` fall, the goldens are unchanged on both
  backends, and the tests pass: `./test/decide/run_tests.sh -n 2 -k "s06_formulation or s07_solver or diagnose"` and
  `build/release/test/unittest "[decidb]"`.

## EXE-4 — Write a native ABS's rows without one object per row

- **Problem.** The step that emits native ABS constraints costs 0.47 s on Q10, in the span `formulation.abs_refusals`,
  whose name covers the refusals and the emission. `StateAbsNatively` walks each row's box, makes two vectors and a
  `ModelConstraint`, and adds one global column at a time.
- **Change.** Count the columns and rows a link needs, reserve them once, and append the rows to the matrix of EXE-3
  with one reused scratch row, as `EmitExtremumLink` does for a MIN or MAX member. The emission gets a span of its own
  name.
- **Needs.** EXE-3.
- **Done when.** The span falls on Q10 with the same model, and the tests pass:
  `./test/decide/run_tests.sh -n 2 -k "native_constructs or auxiliary_bounds or norm"`.
