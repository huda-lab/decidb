# A4 (bounded-variable least squares) — open work

A4 fits a line `y = intercept + slope * x` to the rows, each parameter within its own bounds. The class is in
[definition.md](definition.md). How to work and the checks are in `../../framework/todo.md` § How to work any task; a new rule follows `../../architecture/rules.md` § Adding a rule.

## Rulings

- **D5 — deferred (owner, 2026-11-30).** Gurobi answers the fit of `ps_availqty` on `ps_supplycost` over 9,600 rows
  in 0.06 s, so a rule gains nothing there, and HiGHS is the fallback solver. Written with a row decision
  `z = ps_availqty - a - b*ps_supplycost` and `SUM(POWER(z, 2))`, so that each square holds one decision, HiGHS
  answers it in 0.19 s with Gurobi's objective to 1e-15: the fit has one optimum, so HiGHS's trouble with
  rank-deficient squares (`../../../pipeline/05_optimizer/done.md`, the model-class gate) does not arise. A HiGHS
  answer, if ever wanted, is that lift in the solver path for squares whose decisions are all query-wide.
- **D1 — to evaluate (owner, 2026-11-30).** Gurobi already answers the shape at once: one fit over 100,000 rows of
  `partsupp` in 0.08 s, and one fit per supplier (1,250 fits) in 0.14 s, since its model folds the rows into a few
  sums. HiGHS refuses it ("squaring an expression of more than one decision is not supported"), so a user without
  Gurobi has no answer today. A4-1 settles whether that gap is worth a rule.
- **D2 — numeric policy, for a build (owner, 2026-11-30).** "Warn and solve", as R3's D1: no certification pass, so
  `definition.md` § Prototype limitations would be dropped; a near-singular system is the number-range warning where
  the plan divides by the determinant.
- **D3 — constant weights only, for a build (agent, 2026-11-30).** A weight read from the data could be negative and
  make the objective non-convex, a sign that changes the kind of problem (`../../architecture/rules.md` § Keep the
  layer lean).
- **D4 — two parameters, for a build (agent, 2026-11-30).** More need a matrix solve, which is not this construction.
