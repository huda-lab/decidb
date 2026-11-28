# R2 (discrete separable convex resource allocation) — open work

R2 splits a whole number of units among `INT` decisions that each want to be near their own best value, a convex
penalty per row. The class is in [definition.md](definition.md). How to work and the checks are in
`../../framework/todo.md` § How to work any task; a new rule follows `../../architecture/rules.md` § Adding a rule.

R2 is R3 over the integers. Oriented as a minimization, each row's objective is `K*x^2 + b*x` with `K > 0`, and the
q-th unit above the lower end costs `K*(2q - 1) + b + 2*K*lo`, which grows with q. For a price `λ` an item takes every
unit that costs less than `λ`, a count in closed form: `CLAMP(CEIL((λ - b) / (2*K) - 1/2), lo, hi)`. The price runs
the other way from R3's: there a higher price spends less, here a higher price buys more units, so `S(λ)`, the units
taken, is a step function that does not decrease with `λ`. The plan finds the price at which
`S` reaches the limit, gives every item its units below that price, and hands the units still owed to the items whose
next unit costs exactly that price, in a fixed order.

## Decisions to settle before R2-1

- **D1 — construction. Decision needed.** The catalogue emits one row per legal unit (`range(lo + 1, hi + 1)`) and
  ranks them. That costs the sum of the box widths, and a box of `[0, 10^9]` is a billion rows. The price construction
  above costs two events per item, as R3's does, and shares R3's plan (`DirectCrossWithNumbers`, the running sum, the
  group price). (agent, 2026-11-28): recommend the price construction; it is R3's plan with one rounding step and a
  ranked prefix at the price.
- **D2 — which penalties. Decision needed.** Squares (`POWER(x - t, 2)`, R3's reading) have marginals in closed form.
  `ABS(x - t)` is discrete-convex too, with marginals of -1 and +1 and every unit at one price tied. (agent,
  2026-11-28): recommend squares only, with D4 of R3 (one constant curvature per decision); `ABS` is a later task.
- **D3 — the resource. Decision needed.** The definition admits one common positive coefficient after exact scaling
  (`SUM(2*x) <= 9` is `SUM(x) <= 4`). (agent, 2026-11-28): recommend a constant coefficient `c > 0` folded at plan time,
  the limit divided and rounded toward the feasible side, and an equality whose quotient is not a whole number raised
  as infeasible, as the solver finds it. A coefficient read from the data is a weighted problem, not R2, and declines.
- **D4 — ties at the price. Decision needed.** Units that cost exactly the price are interchangeable for the
  objective, so any split is optimal, but the plan must give one answer on every run. (agent, 2026-11-28): recommend
  `ROW_NUMBER()` over the tied units, ordered by the source row's columns, so equal rows are the only ones whose order
  is free, and their answers are then equal as a multiset. The oracle compares the objective only, since amounts are
  not unique.
- **D5 — an open box. Decision needed.** `INT` defaults to `[0, ∞)`. Under `SUM(x) = 5` every item is bounded by the
  budget; under `SUM(x) <= 5` with a minimization that wants more units it is too. (agent, 2026-11-28): recommend
  admitting an infinite end whenever the budget bounds the units on that side, and declining otherwise, as A1 declines
  an unbounded square.

## R2-1 — Plain rule: one square per row, one query-wide unit budget

- **Problem.** `MINIMIZE SUM(POWER(x - target, 2))` under `SUM(x) = B` over an `INT` decision takes the solver path.
- **Change.** Add rule R2 (`r2_discrete_resource_allocation_rule.cpp`, `MakeR2DiscreteResourceAllocationRule()`),
  after D1 to D5 are settled. It applies to one row-scoped `INT` decision with its per-row box (`DirectReadBounds`), one
  objective read as R3 reads it (`DirectReadQuadraticPart`, `DirectSquareIsConvex`, `DirectSquareOnSomeRows`), and one
  budget from `DirectReadBudget` with weight 1 on the decision and constant limits in any spelling, query-wide. The
  plan is R3's with the count rounded and the ranked prefix at the price (D1, D4).
- **Done when.** The three standard test sets of `rules.md` exist for R2 (fixture, oracle file
  `test_direct_r2_discrete_resource_allocation.py` comparing the objective, C++ decline cases and R2's row in
  `EveryRuleWithItsShapes`), with oracle cases for a budget that does not bind, an equality, ties at the price,
  positive and negative lower ends, an infeasible total, and each D5 side. `run_tests.sh -k "r2 or conformance"` and
  `unittest "[decidb]"` pass.

## R2-2 — Groups, `when`, `per` and data limits

- **Problem.** R2-1 reads one query-wide budget.
- **Change.** Admit the budget scopes R3 admits (`by`, `per K:`, `when`) and limits read from the data, through the
  shared scope and budget fragments; the tie order of D4 runs per group.
- **Needs.** R2-1.
- **Done when.** Oracle cases for each scope and a data limit from either side pass:
  `run_tests.sh -k "r2 or conformance"`.

## R2-3 — Several decisions and a common coefficient

- **Problem.** R2-1 reads one decision with weight 1.
- **Change.** Admit several `INT` decisions per row, each an item (`DirectAreRowDecisions`), and the constant common
  coefficient of D3.
- **Needs.** R2-1.
- **Done when.** Oracle cases for two decisions in one budget, a coefficient that divides the limit and one that does
  not, pass: `run_tests.sh -k "r2 or conformance"`.

## R2-4 — Benchmark

- **Problem.** R2's cost against a hand plan and against Gurobi is unmeasured.
- **Change.** Add `r2` and `r2_groups` to `benchmark/decide/direct_solve/queries/` and `hand/`, and measure them as
  R3's are measured: `run.py --compare --sf 1` and a Gurobi sweep at sf 0.125 to 1.
- **Needs.** R2-2.
- **Done when.** The figures are in R2's `done.md`.
