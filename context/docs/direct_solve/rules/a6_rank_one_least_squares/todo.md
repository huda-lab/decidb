# A6 (rank-one bounded least squares) — open work

A6 takes `REAL` decisions that matter only through one weighted sum inside a square, picks the reachable sum nearest the
target and spreads it over the decisions. The class is in [definition.md](definition.md). How to work and the checks are in `../../framework/todo.md` § How to work any task; a new rule follows `../../architecture/rules.md` § Adding a rule.

## Rulings

- **D1 — the gain (owner, 2026-11-30).** On `partsupp`, `MINIMIZE SUM(POWER(2*x + y - ps_availqty, 2))` with two
  row decisions in bounds takes Gurobi 0.41 s at 9,600 rows and 0.78 s at 100,000. HiGHS refuses it ("squaring an
  expression of more than one decision is not supported"). The gain on Gurobi is a ratio on a time under a second;
  the gain on HiGHS is an answer where there is an error. D3 settles it.
- **D3 — deferred (owner, 2026-11-30).** Not built, for two reasons:
  1. Gurobi answers the class in under a second at 100,000 rows (D1), so a rule gains little on the solver
     performance is measured against.
  2. The class is narrow: every decision of a row must matter only through one weighted sum, with no constraint
     beyond its box, which few queries have.

  HiGHS has no answer for the class, and only a rule would give one. The solver path's rewrite of a square into a
  helper decision (`../../../pipeline/06_model_formulation/todo.md` § SQUARE-LIFT) leaves it out: written with a row
  decision `z = 2*x + y - ps_availqty` and `SUM(POWER(z, 2))`, it fails on HiGHS (a solve error after 207 s at 9,600
  rows, the time limit after 348 s at 100,000), since each row's optimum is a segment, the flat valley HiGHS stops in.
  Reopen if users without Gurobi write this shape.
- **D2 — conventions for a build (agent, 2026-11-30).** A decision with a zero coefficient takes the point of its box
  nearest 0, as A1 does. A weight read from the data declines: a negative one makes the square concave, a sign that
  changes the kind of problem. Coefficients of either sign change values in the same pass and are admitted.
