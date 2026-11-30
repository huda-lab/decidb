# A3 (multilinear optimization over a box) — open work

A3 takes a row's few decisions whose objective multiplies them (`3*x*y - x + 2*y`), each in its own bounds and with no
constraint between them, and checks every corner of the box. The class is in [definition.md](definition.md). How to
work and the checks are in `../../framework/todo.md` § How to work any task.

## Rulings

- **D3 — the product reader (owner, 2026-11-30).** A product of two decisions reaches a rule as one term of degree
  2: a coefficient and two factors, each a linear form. A3 reads it with a reader of its own beside the square and ABS
  readers (`DirectReadProductTerm`, `direct_bound_reader`): a weight times two factors of power 1, each a linear form
  in one decision, the decisions different. `(x+y)*z`, `x*x` and `(x-1)*(x+2)` decline. The quadratic reader
  (`DirectReadQuadraticPart`) does not call it, so no other rule's reading changes. An objective with no product is
  A1's, so A3 requires one.
- **D4 — pairwise products (owner, 2026-11-30).** The binder's shape check refuses a term of degree 3 on every path
  ("a term of degree 3 is not supported"), so `x*y*z` never reaches a rule. A3's two to four decisions are joined by
  products of two, as in `x*y + y*z - z*w`.
- **D5 — a finite constant box (owner, 2026-11-30).** A corner is optimal only in a finite box, and a row-read end can
  be infinite or NULL at run time, where the plan cannot hand the row back to the solver. Each decision needs a finite
  box at plan time (the default lower bound 0 or a constant, a constant upper bound); a bound read from the row may
  only narrow it. An end of `inf` or NULL on a row leaves the constant end; `-inf` empties the box (infeasible, as on
  the solver).
- **D6 — one projection over the corners (owner, 2026-11-30).** Choosing each row's best corner after a cross product
  needs a row identity, and duplicate rows have none. The plan is A1's: one projection computes the value of each of
  the `2^k` corners, and each decision's answer is its end at the first corner of the least value (as a
  minimization). No cross product and no row number.

- **D2 — planned (owner, 2026-11-30).** A pricing query, the fraction `s` of each offer shipped and its markup `m`, in
  `MAXIMIZE SUM(s*m*ps_supplycost*ps_availqty - 0.02*s*ps_availqty*ps_supplycost - 50*m)` with `s` in `[0, 1]` and
  `m` in `[0, 0.3]`, takes Gurobi 4.7 s at 100,000 rows and 37.9 s at 800,000; HiGHS refuses it ("multiplying two
  decisions in the objective"). A3's plan reads four corners per row.

- **D1 — at most four decisions (owner, 2026-11-30).** `k` decisions have `2^k` corners, so each source row becomes
  `2^k` rows. A3 admits up to four (16 rows) and declines more.

## A3-2 — Plain rule: one row's decisions, products in the objective, a box each

- **Problem.** A query whose objective multiplies a row's decisions, with nothing but a box on each, takes the solver
  path, which Gurobi answers slowly (D2) and HiGHS refuses.
- **Change.** Add rule A3 (`a3_multilinear_box_rule.cpp`). It applies with:
  - two to four row-scoped `REAL` decisions (D1), each in a box with finite ends, constant or read from the row;
  - no clause but the boxes;
  - an objective of SUM parts whose terms are a data coefficient times a product of distinct decisions, each to the
    first power, or a term with no decision. A square of a decision, a `when` and a key decline.

  The objective is linear in each decision with the others fixed, so a corner of the box is optimal (`definition.md`
  § Correctness). The plan: each row crossed with the `2^k` corners (`DirectCrossWithNumbers`), each corner's value,
  and per row the corner of the best value (ties in any order, `../../architecture/policy.md`). The product terms
  need a reader of their own: the quadratic reader (`DirectReadQuadraticPart`) takes squares, not products of two
  decisions.
- **Done when.** The three standard test sets of `../../architecture/rules.md` exist for A3 (a `RuleFixture`, the
  oracle file `test_direct_a3_multilinear_box.py`, C++ decline cases and A3's row in `EveryRuleWithItsShapes`). Oracle
  cases cover: the worked example, two, three and four decisions, both senses, ends read from the row, equal corner
  values, a coefficient of 0, and an empty box (infeasible). `./test/decide/run_tests.sh -k "a3 or conformance"` and
  `build/release/test/unittest "[decidb]"` pass.

## A3-3 — Benchmark

- **Problem.** A3's cost against a hand plan and against Gurobi is unmeasured.
- **Change.** Add `a3` to `benchmark/decide/direct_solve/queries/` and `hand/`: the pricing query of D2. Measure it as
  R3 is measured: `run.py --compare --sf 1` and a Gurobi sweep from the smallest size, under a timeout.
- **Needs.** A3-2.
- **Done when.** The figures are in A3's `done.md`.
