# A6 (rank-one bounded least squares) — open work

A6 takes `REAL` decisions that matter only through one weighted sum inside a square, picks the reachable sum nearest the
target and spreads it over the decisions. The class is in [definition.md](definition.md). How to work and the checks are in `../../framework/todo.md` § How to work any task.

## Rulings

- **D1 — deferred (owner, 2026-11-30).** The shape, one squared residual with no other term or constraint, is rare,
  and the solver path solves its small per-row problems quickly.
- **D2 — conventions for the build (agent, 2026-11-30).** A decision with a zero coefficient takes the point of its box
  nearest 0, as A1 does. A weight read from the data declines: a negative one makes the square concave, a sign that
  changes the kind of problem. Coefficients of either sign change values in the same pass and are admitted.
