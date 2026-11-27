# R3 (continuous quadratic knapsack) — what works today

Code: `src/optimizer/decide/direct/r3_quadratic_knapsack_rule.cpp`. Class definition: [definition.md](definition.md).
The budget comes from `DirectReadBudget` (`direct_plan_fragments.cpp`), as R1's does.

## What it admits

One `REAL` decision on each row, with:

- **A box.** Per-row bounds from `DirectReadBounds`: constants or values of the row, of either sign or infinite, the
  default `[0, ∞)` included, and bounds under a `when`.
- **One budget.** `L <= SUM(a*x) <= U` in any spelling (`<=`, `>=`, `=`, `BETWEEN`, clauses written apart), the only
  aggregate clauses. The weight `a` is a constant or read from the row, of any sign (D2): `a*x(λ)` never increases with
  the price, since its slope is `-a²/(2K)`. A NULL weight counts as 0. The limits are constants or read from the data,
  where the tightest value of a group applies. The budget may be per `by` group, `per K:` and under a `when`.
- **One objective.** `SUM` parts of linear terms in `x`, per-row constants and exactly one square `k*(w*x + t)^2`,
  convex once the part's sign and factor are applied, with `k` and `w` constants (D4): one curvature
  `K = k*w²` on every row. `SUM(POWER(x - target, 2))` is the common form.
- **A square on every row (D3).** No `when` on the square's part or on the objective, and no value its part reads may
  be NULL: a constant, or a column a directly scanned table declares NOT NULL (the clause reader drops the NULL test of
  such a column, framework `done.md` § NULL values). Over a VALUES list, a CTE or a join, which declare nothing, the
  square is admitted when it reads no column: `SUM(POWER(x, 2)) - SUM(2*t*x)` is the same problem.

## What it does not admit (falls back to the solver)

Two decisions, an `INT` or `BOOL` decision, a decision of the whole query, no budget, a budget with a square, two
budgets with different weights or scopes, a limit fixed only within the query, a linear objective (R1's), two squares,
a square under a `when` or over a value that may be NULL, a factor or slope read from the row, and a square that is not
convex in the minimization. A row without the square has no curvature: its spend jumps at one price, and the rows tied
there share what is left of the budget, which is R1's construction, not this one. The C++ decline cases
(`test_decidb_direct_decline.cpp`, `R3DeclineShapes`) name each.

## The answer

Each row orients as minimize `K*x^2 + b*x`. For a budget price `λ` its answer is `x(λ) = CLAMP(c - λ*r, lo, hi)`, with
`c = -b/(2K)` its own minimum and `r = a/(2K)`. The spend `S(λ) = SUM(a*x(λ))` is continuous, never increases, and is
affine between breakpoints, the prices at which a row reaches a finite end of its box. If `S(0)` is inside `[L, U]` the
price is 0 and every row takes its own clamped minimum. Otherwise the limit `S(0)` breaks is the target `T`, and the
price is where `S` meets it. The objective is strictly convex, so the amounts are unique and equal the solver's.

**Like the solver.** An empty box, limits that cross, and limits the group cannot reach (`U` below its least spend or
`L` above its most) raise infeasible. A NaN target or weight, an infinite linear coefficient, and a NaN bound or limit
raise the solver's messages at the value. A value past the range of a DOUBLE raises at its clause. A row outside every
budget (a `when`, a NULL key) takes its own clamped minimum. An empty source returns no rows, whatever the budget says.
`K > 0` on every row, so no query is unbounded.

**Numbers (D1).** There is no certification pass. The rule divides by `2K` and by the slope of the piece that holds `T`;
where a nonzero quotient falls below the normal range of a DOUBLE it warns with the framework's one number-range
warning (`DirectWarnIf`), and solves.

## How it works

Group-then-join over two reads of the source (`DirectJoinClassAnswers`), as N1 builds it. The first read gives one row
per budget group:

1. Each row reads its scope, its bounds, `K`, `b`, `a` and its data limits, then its box, `c` and `r`, with its checks.
2. Each row becomes two events, one per breakpoint: the price `(c - left)/r` where it leaves the end it holds at a low
   price (`hi` when `r > 0`, else `lo`), and `(c - right)/r` where it reaches the other. Each carries its change to the
   slope and offset of `S`. An infinite end has no breakpoint and changes nothing; a row free from the start puts its
   slope in the piece before the first event.
3. One window per group sums the changes in order of price, framed by RANGE: events at one price are peers, and each
   sees all their changes, so coincident breakpoints need no grouping. Since `S` is continuous, `S` at each event is
   exact whatever the order of equal prices.
4. One aggregate per group takes the last event at which `S` is at least `T` (`max`, and `arg_max` for its slope and
   offset), the group's reachable spend, and whether its checks held. The price solves the piece by one division.

The second read joins each row to its group's price and clamps. The plan holds every row in the window and every event
in the aggregate before the group's checks run, and the join builds on the groups, so an error raises however little
of the result a parent reads.

## Verified by

- `test_direct_r3_quadratic_knapsack.py`: an independent Gurobi oracle, the solver path and the direct path agree on the
  objective and the amounts, for each limit spelling, an equality, clamped rows, coincident breakpoints, weights of
  mixed sign and zero, infinite ends, the linear forms, groups, `when`, `per`, data limits from either side, the
  infeasible cases, three parent queries, and the error cases on both paths.
- `test_direct_rule_conformance.py` (`R3` in `_direct_rule_fixtures.py`): schema, prepared plans, serialization,
  EXPLAIN, near misses, and errors on the last of 5,000 rows in fifty groups.
- `test_decidb_direct_decline.cpp`: `R3AppliesShapes`, `R3DeclineShapes`, and R3's row in `EveryRuleWithItsShapes`.
