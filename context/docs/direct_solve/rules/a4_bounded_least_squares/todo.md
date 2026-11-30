# A4 (bounded-variable least squares) — open work

A4 fits a line `y = intercept + slope * x` to the rows, each parameter within its own bounds. The class is in
[definition.md](definition.md). How to work and the checks are in `../../framework/todo.md` § How to work any task; a new rule follows `../../architecture/rules.md` § Adding a rule.

## Rulings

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

## A4-1 — Decide whether to build A4

- **Decision needed.** Whether A4 is planned or deferred.
- **Problem.** On Gurobi the rule gains nothing (D1); on HiGHS it turns an error into an answer.
- **Options.**
  1. Plan it: lift HiGHS's refusal through the rule for the line-fit shape alone (one aggregate, nine candidates).
  2. Defer it, and leave the HiGHS gap to the solver path (a general fix there covers every square of several
     decisions, not only this one).
- **Recommendation.** Check first whether the HiGHS path can take a square of several decisions in general; if it can
  at small cost, defer A4, since that fix covers more queries.
- **Done when.** This task is replaced by A4's build tasks, or by a deferral ruling.
