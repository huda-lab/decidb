# Stage 06 — Model formulation: open work

Open work in the linearizations this stage emits. Finished work is in [done.md](done.md). How to work and the checks:
[`../../direct_solve/framework/todo.md`](../../direct_solve/framework/todo.md) § How to work any task in these todo
files.

## EXE-4 — Write a native ABS's rows without one object per row

- **Problem.** The step that emits native ABS constraints costs 0.47 s on Q10, in the span `formulation.abs_refusals`,
  whose name covers the refusals and the emission. `StateAbsNatively` walks each row's box, makes two vectors, and adds
  one global column at a time.
- **Change.** Count the columns and rows a link needs, reserve them once, and append the rows to the model's matrix
  with one reused scratch row, as `EmitExtremumLink` does for a MIN or MAX member. The emission gets a span of its own
  name.
- **Done when.** The span falls on Q10 with the same model, and the tests pass:
  `./test/decide/run_tests.sh -n 2 -k "native_constructs or auxiliary_bounds or norm"`.
