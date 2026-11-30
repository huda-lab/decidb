# A4 (bounded-variable least squares) — open work

A4 fits a line `y = intercept + slope * x` to the rows, each parameter within its own bounds. The class is in
[definition.md](definition.md). How to work and the checks are in `../../framework/todo.md` § How to work any task; a new rule follows `../../architecture/rules.md` § Adding a rule.

## Rulings

- **D5 — deferred (owner, 2026-11-30).** Not built, for two reasons:
  1. Gurobi answers the class at once (D1: one fit over 100,000 rows in 0.08 s, 1,250 fits in 0.14 s), so a rule
     gains little on the solver performance is measured against.
  2. HiGHS's missing answer has a general fix in the solver path, which a rule would duplicate. Written with a row
     decision `z = ps_availqty - a - b*ps_supplycost` and `SUM(POWER(z, 2))`, so that each square holds one decision,
     the fit runs on HiGHS in 0.19 s at 9,600 rows with Gurobi's objective to 1e-15. That rewrite, done by the solver
     path, is `../../../pipeline/06_model_formulation/todo.md` § SQUARE-LIFT; it answers this class and any other
     square of several decisions shared by rows.

  Reopen if SQUARE-LIFT is not done and users without Gurobi need these fits.
- **D1 — the gain (owner, 2026-11-30).** Gurobi already answers the shape at once: one fit over 100,000 rows of
  `partsupp` in 0.08 s, and one fit per supplier (1,250 fits) in 0.14 s, since its model folds the rows into a few
  sums. HiGHS refuses it ("squaring an expression of more than one decision is not supported"), so a user without
  Gurobi has no answer today. D5 settles whether that gap is worth a rule.
- **D2 — numeric policy, for a build (owner, 2026-11-30).** "Warn and solve", as R3's D1: no certification pass, so
  `definition.md` § Prototype limitations would be dropped; a near-singular system is the number-range warning where
  the plan divides by the determinant.
- **D3 — constant weights only, for a build (agent, 2026-11-30).** A weight read from the data could be negative and
  make the objective non-convex, a sign that changes the kind of problem (`../../architecture/rules.md` § Keep the
  layer lean).
- **D4 — two parameters, for a build (agent, 2026-11-30).** More need a matrix solve, which is not this construction.
