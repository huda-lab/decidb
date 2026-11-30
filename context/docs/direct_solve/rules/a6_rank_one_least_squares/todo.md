# A6 (rank-one bounded least squares) — open work

A6 takes `REAL` decisions that matter only through one weighted sum inside a square, picks the reachable sum nearest the
target and spreads it over the decisions. The class is in [definition.md](definition.md). How to work and the checks are in `../../framework/todo.md` § How to work any task; a new rule follows `../../architecture/rules.md` § Adding a rule.

## Rulings

- **D1 — to evaluate (owner, 2026-11-30).** On `partsupp`, `MINIMIZE SUM(POWER(2*x + y - ps_availqty, 2))` with two
  row decisions in bounds takes Gurobi 0.41 s at 9,600 rows and 0.78 s at 100,000. HiGHS refuses it ("squaring an
  expression of more than one decision is not supported"). The gain on Gurobi is a ratio on a time under a second;
  the gain on HiGHS is an answer where there is an error. A6-1 settles it.
- **D3 — deferred (owner, 2026-11-30).** The class needs every decision of a row to matter only through one weighted
  sum, with no constraint beyond the box, which few queries have, and Gurobi answers it in 0.61 s at 100,000 rows.
  The solver path has no HiGHS answer for it: written with a row decision `z = 2*x + y - ps_availqty` and
  `SUM(POWER(z, 2))`, it fails on HiGHS (a solve error after 207 s at 9,600 rows, the time limit after 348 s at
  100,000), since each row's optimum is a segment, the flat valley HiGHS stops in. Gurobi takes 0.15 s on that form.
- **D2 — conventions for a build (agent, 2026-11-30).** A decision with a zero coefficient takes the point of its box
  nearest 0, as A1 does. A weight read from the data declines: a negative one makes the square concave, a sign that
  changes the kind of problem. Coefficients of either sign change values in the same pass and are admitted.
