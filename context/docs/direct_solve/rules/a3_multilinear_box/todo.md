# A3 (multilinear optimization over a box) — open work

A3 takes a row's few decisions whose objective multiplies them (`3*x*y - x + 2*y`), each in its own bounds and with no
constraint between them, and checks every corner of the box. The class is in [definition.md](definition.md). How to
work and the checks are in `../../framework/todo.md` § How to work any task.

## Rulings

- **D1 — at most four decisions (owner, 2026-11-30).** `k` decisions have `2^k` corners, so each source row becomes
  `2^k` rows. A3 admits up to four (16 rows) and declines more.

## A3-1 — Decide whether to build A3

- **Decision needed.** Whether A3 is planned or deferred.
- **Problem.** On `partsupp`, `MAXIMIZE SUM(3*x*y*ps_supplycost - x*ps_availqty/10 + 2*y)` with two row decisions in
  `[0, 1]` takes Gurobi 0.26 s at 9,600 rows and 0.44 s at 100,000, and 0.10 s at 100,000 with `INT` decisions in
  `[0, 5]`. HiGHS refuses a product of two `REAL` decisions (`../../../language/guide.md`, bilinear terms). The shape,
  products of decisions with no budget or other coupling, is rare in the queries users write.
- **Options.**
  1. Plan it: a reader for product terms (the quadratic reader takes squares, not products of two decisions), the
     corner plan over `DirectCrossWithNumbers`, the standard tests and a benchmark.
  2. Defer it.
- **Recommendation.** Look for a realistic query first, and time it on HiGHS with `REAL` decisions: plan A3 if such a
  query exists and HiGHS refuses it; otherwise defer.
- **Done when.** This task is replaced by A3's build tasks, or by a deferral ruling.
