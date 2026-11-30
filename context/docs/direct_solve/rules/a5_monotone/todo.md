# A5 (monotone optimization) — open work

A5 puts each decision at the end of its range that both improves the objective and eases every constraint. The class
is in [definition.md](definition.md). How to work and the checks are in `../../framework/todo.md` § How to work any task.

## Rulings

- **D1 — deferred (owner, 2026-11-30).** Both solvers settle a monotone problem at once: on `partsupp`,
  `SUM(x) >= 100 MAXIMIZE SUM(x)` over `INT` decisions in `[0, 10]` takes Gurobi 0.08 s at 9,600 rows, and
  `SUM(ps_supplycost * x) >= 100 MAXIMIZE SUM(ps_availqty * x)` takes HiGHS 0.14 s at 100,000. Its reach also depends on sign facts most tables do not declare (D2).
- **D2 — signs from CHECK constraints and unsigned types (owner, 2026-11-30).** For the build: every direction proof
  needs each coefficient's sign before the query runs, since a direct plan cannot hand a query back to the solver
  (`../../architecture/rules.md` § Keep the layer lean). A constant's sign is known; a column's is known when its table
  declares `CHECK (col >= 0)` (or `<= 0`) or its type is unsigned (`UTINYINT` to `UBIGINT`), read by
  `DirectSourceFacts` beside `not_null`. Any other column declines.
