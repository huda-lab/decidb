# A4 (bounded-variable least squares) — open work

A4 fits a line `y = intercept + slope * x` to the rows, each parameter within its own bounds. The class is in
[definition.md](definition.md). How to work and the checks are in `../../framework/todo.md` § How to work any task; a
new rule follows `../../architecture/rules.md` § Adding a rule.

The two parameters are query-wide decisions (`per (): intercept(REAL), per (): slope(REAL)`), or keyed ones for one fit
per key. The objective is a convex quadratic in the two parameters whose coefficients are five sums over the rows, so
the plan is one aggregate and a fixed set of candidates: the free fit, the best point on each of the four edges, and
the four corners. The solver path reads every row into its model.

## Rulings

- **D1 — planned (owner, 2026-11-30).** A bounded line fit is a query analysts write, and the plan replaces a model
  built from every row with one aggregate pass.
- **D2 — numeric policy (owner, 2026-11-30).** A4 follows the framework's "warn and solve" policy, as R3's D1 does: no
  certification pass, so `definition.md` § Prototype limitations is dropped. A near-singular system (all `x` nearly
  equal) is the framework's number-range warning where the plan divides by the determinant, not a separate
  classification; the edge and corner candidates still cover the flat direction.
- **D3 — constant weights only (agent, 2026-11-30).** A weight read from the data could be negative, which makes the
  objective non-convex and the candidate set incomplete: a sign that changes the kind of problem declines at plan time
  (`../../architecture/rules.md` § Keep the layer lean). A4 admits no weight or one positive constant weight.
- **D4 — two parameters (agent, 2026-11-30).** Exactly the intercept and the slope. More parameters need a matrix solve
  with candidates on every face of a box, which is not this construction.

## A4-1 — Plain rule: one bounded fit

- **Problem.** `MINIMIZE SUM(POWER(y - (a + b * x), 2))` with `a` and `b` query-wide `REAL` decisions in bounds takes
  the solver path.
- **Change.** Add rule A4 (`a4_bounded_least_squares_rule.cpp`). It applies to exactly two `per ()` `REAL` decisions,
  each with constant finite bounds and no other constraint, and an objective that reads as `k * SUM((y - a - b*x)^2)`
  with `k` a positive constant and `x`, `y` row values in any spelling the quadratic reader takes. The plan: one
  aggregate of `n`, `Σx`, `Σy`, `Σxx`, `Σxy`; the nine candidates of `definition.md` § Relational construction, each
  clamped or built from the bounds; the objective of each from the same sums; the least one, cross-joined to every row.
  A row with a NULL `x` or `y` drops out of the sum, as on the solver path. Correct `definition.md` to match: catalogue
  status Exact (D2), D3 and D4 under § Eligibility conditions.
- **Done when.** The three standard test sets of `rules.md` exist for A4. Oracle cases cover: an interior fit, an
  optimum on each edge, at a corner, all `x` equal, one row, an empty source, a constant weight, and inconsistent bounds
  (infeasible). `./test/decide/run_tests.sh -k "a4 or conformance"` and `build/release/test/unittest "[decidb]"` pass.

## A4-2 — One fit per key

- **Problem.** Keyed parameters (`per k: a(REAL), per k: b(REAL)`), one fit per group, take the solver path.
- **Change.** The aggregate and the candidates group by the key, and the winner joins back on it, as A2 joins its
  keyed answer.
- **Needs.** A4-1.
- **Done when.** Oracle cases with several keys and a NULL key pass; `./test/decide/run_tests.sh -k a4` passes.

## A4-3 — Benchmark

- **Problem.** A4's cost against a hand plan and against Gurobi is unmeasured.
- **Change.** Add `a4` and `a4_keyed` to `benchmark/decide/direct_solve/queries/` and `hand/` (for example price
  against quantity on `lineitem`, keyed by part), and measure them as R3 is measured.
- **Needs.** A4-2.
- **Done when.** The figures are in A4's `done.md`.
