# R2 (discrete separable convex resource allocation) — open work

R2 splits a whole number of units among `INT` decisions that each want to be near their own best value, a convex
penalty per row. The class is in [definition.md](definition.md). How to work and the checks are in
`../../framework/todo.md` § How to work any task; a new rule follows `../../architecture/rules.md` § Adding a rule.

R2 is R3 over the integers. Oriented as a minimization, each item's objective is `K*x^2 + b*x` with `K > 0`, and its
q-th unit costs `K*(2q - 1) + b`, which grows with q. The plan takes R3's continuous price `λ` for a whole-number
target `T` and floors each item's continuous answer there, `FLOOR(CLAMP(c - λ*r, lo, hi))`. With one `K` on every item
the floor takes every unit that costs at most `-λ - K` and no other, and the units still owed, `T` less the floors'
sum, are fewer than the items left with a fraction; each such item's next unit costs less than any item's second
next unit. So each item takes at most one more unit, and the units owed go to the items whose next unit costs least.
A budget that does not bind takes `T` as the sum of the items' own whole-number minima, at price 0, the same path.

## Rulings

- **D1 — the price construction (owner, 2026-11-28).** The catalogue emits one row per legal unit
  (`range(lo + 1, hi + 1)`) and ranks them, which costs the sum of the box widths: a box of `[0, 10^9]` is a billion
  rows. R2 instead finds R3's price, two events per item, with R3's plan (`DirectCrossWithNumbers`, the running sum,
  the group price), floors each item's answer at it, and gives the units still owed to the cheapest next units.
- **D2 — squares only (owner, 2026-11-28).** Squares (`POWER(x - t, 2)`, R3's reading) have marginals in closed form,
  with R3's D4: one constant curvature per decision. `ABS(x - t)` is discrete-convex too, but its marginals are -1 and
  +1, so nearly every unit ties at one price; it is a later task.
- **D3 — a constant coefficient of either sign (owner, 2026-11-28).** `SUM(c*x)` with a nonzero constant `c` is folded
  at plan time: the limits are divided by `c` (a negative `c` swaps them) and each is rounded toward the feasible side,
  so `SUM(2*x) <= 9` is `SUM(x) <= 4`. An equality whose quotient is not a whole number (`SUM(2*x) = 9`) raises
  infeasible, as the solver finds it. A coefficient read from the data is a weighted problem, not R2, and declines.
- **D4 — ties ranked by the window that cuts (owner, 2026-11-28).** Each item has at most one unit owed, so a tie at
  the cut is among items, and which tied items take the units does not change the objective. One window over the
  second read ranks the items by their next unit's cost (ROW_NUMBER), with no extra sort key, and the first `T` less
  the floors' sum take a unit, as S1 ranks its rows; `../../architecture/policy.md` states that a tied query may return
  a different, equally optimal assignment than the solver, and the oracle compares the objective.
- **D5 — open boxes admitted (owner, 2026-11-28).** `INT` defaults to `[0, ∞)`. With `K > 0` every item has a finite
  best count whatever the budget, so no item runs off to infinity; R2 admits infinite ends as R3 does, and
  `definition.md` drops the finite-domain condition.

## R2-1 — Plain rule: one square per row, one query-wide unit budget

- **Problem.** `MINIMIZE SUM(POWER(x - target, 2))` under `SUM(x) = B` over an `INT` decision takes the solver path.
- **Change.** Add rule R2 (`r2_discrete_resource_allocation_rule.cpp`, `MakeR2DiscreteResourceAllocationRule()`). It
  applies to one row-scoped `INT` decision with its per-row box (`DirectReadBounds`), one objective read as R3 reads it (`DirectReadQuadraticPart`, `DirectSquareIsConvex`, `DirectSquareOnSomeRows`), and one
  budget from `DirectReadBudget` with weight 1 on the decision and constant limits in any spelling, query-wide. The
  plan is R3's with each answer floored and the units owed ranked by their next unit's cost (D1, D4).
- **Done when.** The three standard test sets of `rules.md` exist for R2 (fixture, oracle file
  `test_direct_r2_discrete_resource_allocation.py` comparing the objective, C++ decline cases and R2's row in
  `EveryRuleWithItsShapes`), with oracle cases for a budget that does not bind, an equality, ties at the price,
  positive and negative lower ends, an infeasible total, an open box, strict limits, and a whole-number total that
  binds where the continuous one does not, on either side. `run_tests.sh -k "r2 or conformance"` and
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
- **Decision needed — two curvatures in one budget.** The floor at R3's price takes the units that cost at most
  `-λ - K`, a threshold of each item's own `K`. With two curvatures the thresholds differ, and an item may need two
  more units while another gives one back. Three items with `K = 10` and target 1.7 and one with `K = 1` and target 3.2,
  under `SUM(x) = 7`: R3's price gives 1.6, 1.6, 1.6, 2.2, the floor and the cheapest next units give 2, 2, 1, 2
  (objective 8.14), and the optimum is 2, 2, 2, 1 (7.54). The choices: decline decisions of unequal `K`, or search the
  whole-number price itself (a repair not yet designed).
- **Needs.** R2-1.
- **Done when.** Oracle cases for two decisions in one budget, a coefficient that divides the limit and one that does
  not, pass: `run_tests.sh -k "r2 or conformance"`.

## R2-4 — Benchmark

- **Problem.** R2's cost against a hand plan and against Gurobi is unmeasured.
- **Change.** Add `r2` and `r2_groups` to `benchmark/decide/direct_solve/queries/` and `hand/`, and measure them as
  R3's are measured: `run.py --compare --sf 1` and a Gurobi sweep at sf 0.125 to 1.
- **Needs.** R2-2.
- **Done when.** The figures are in R2's `done.md`.
