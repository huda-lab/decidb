# R3 (continuous quadratic knapsack) — what works today

Code: `src/optimizer/decide/direct/r3_quadratic_knapsack_rule.cpp`, and the plan in `direct_budget_price.cpp`
(framework `done.md` § Priced budget). Class definition: [definition.md](definition.md).
The budget comes from `DirectReadBudget` (`direct_plan_fragments.cpp`), as R1's does.

## What it admits

One or more `REAL` decisions on each row (`DirectAreRowDecisions`). An item is one decision on one row; every item is
priced by the same budget, and each answers in its own column. With:

- **A box per decision.** Per-row bounds from `DirectReadBounds`: constants or values of the row, of either sign or
  infinite, the default `[0, ∞)` included, and bounds under a `when`.
- **One budget.** `L <= SUM(a*x) <= U` in any spelling (`<=`, `>=`, `=`, `BETWEEN`, clauses written apart), the only
  aggregate clauses. Each decision's weight `a` is a constant or read from the row, of any sign (D2), and 0 for a
  decision the budget does not name: `a*x(λ)` never increases with
  the price, since its slope is `-a²/(2K)`. A NULL weight counts as 0. The limits are constants or read from the data,
  where the tightest value of a group applies. The budget may be per `by` group, `per K:` and under a `when`.
- **One objective.** `SUM` parts of linear terms, per-row constants and exactly one square `k*(w*x + t)^2` per
  decision, in one part or apart, convex once the part's sign and factor are applied, with `k` and `w` constants (D4):
  one curvature `K = k*w²` per decision, the same on every row. `SUM(POWER(x - target, 2))` is the common form.
- **A square on every row (D3).** No `when` on the square's part or on the objective, and no value its part reads may
  be NULL: a constant, or a column a directly scanned table declares NOT NULL (the clause reader drops the NULL test of
  such a column, framework `done.md` § NULL values). Over a VALUES list, a CTE or a join, which declare nothing, the
  square is admitted when it reads no column: `SUM(POWER(x, 2)) - SUM(2*t*x)` is the same problem.

## What it does not admit (falls back to the solver)

An `INT` or `BOOL` decision, a decision of the whole query or of a key, a decision with no square, no budget, a budget
with a square, two budgets with different weights or scopes, a limit fixed only within the query, a linear objective
(R1's), two squares of one decision, a square under a `when` or over a value that may be NULL, a factor or slope read
from the row, and a square that is not convex in the minimization. A row without the square has no curvature: its spend
jumps at one price, and the rows tied there share what is left of the budget, which is R1's construction, not this one.
The C++ decline cases (`test_decidb_direct_decline.cpp`, `R3DeclineShapes`) name each.

## The answer

Each item orients as minimize `K*x^2 + b*x`. For a budget price `λ` its answer is `x(λ) = CLAMP(c - λ*r, lo, hi)`, with
`c = -b/(2K)` its own minimum and `r = a/(2K)`. The spend `S(λ) = SUM(a*x(λ))` is continuous, never increases, and is
affine between breakpoints, the prices at which an item reaches a finite end of its box. If `S(0)` is inside `[L, U]`
the price is 0 and every item takes its own clamped minimum. Otherwise the limit `S(0)` breaks is the target `T`, and
the price is where `S` meets it. The objective is strictly convex, so the amounts are unique and equal the solver's.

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

1. Each row reads its scope and its data limits, and per decision its bounds, `K`, `b` and `a`, then each item's box,
   `c` and `r`, with its checks.
2. Each item becomes two events, one per breakpoint: the price `(c - left)/r` where it leaves the end it holds at a low
   price (`hi` when `r > 0`, else `lo`), and `(c - right)/r` where it reaches the other. Each carries its change to the
   slope and offset of `S`. An infinite end has no breakpoint and changes nothing; an item free from the start puts
   its slope in the piece before the first event. A row with several decisions unpivots into one event per item and
   breakpoint by a cross product with a small numbers list (`DirectCrossWithNumbers`, as R1 unpivots its decisions).
3. One window per group sums the changes in order of price, framed by RANGE: events at one price are peers, and each
   sees all their changes, so coincident breakpoints need no grouping. Since `S` is continuous, `S` at each event is
   exact whatever the order of equal prices.
4. One aggregate per group takes the last event at which `S` is at least `T` (`max`, and `arg_max` for its slope and
   offset), the group's reachable spend, and whether its checks held. The price solves the piece by one division.

The second read joins each row to its group's price and clamps each item. The plan holds every row in the window and
every event in the aggregate before the group's checks run, and the join builds on the groups, so an error raises
however little of the result a parent reads.

## Performance

Queries `r3` (one budget) and `r3_groups` (a budget per supplier) in `benchmark/decide/direct_solve/queries/`, over
TPC-H `partsupp`: ship close to `ps_availqty` with at most 5,000 per offer, under a budget on `SUM(ps_supplycost *
ship)`, the target and the weight read from columns.

**Against a hand-written plan.** `run.py --compare --sf 1 --queries r3 r3_groups` (800,000 rows, best of 5, machine
load 12 to 20 on 11 cores). Each comparator in `hand/` runs the same breakpoint search and carries the rule's value
checks and number-range warning; on this data the least spend is 0, so it folds the infeasible check:

| query | direct CPU ms | hand CPU ms | ratio | direct latency ms | hand latency ms |
|---|---:|---:|---:|---:|---:|
| r3 | 1,022.9 | 1,056.5 | 0.97 | 911.6 | 227.8 |
| r3_groups | 1,199.7 | 891.3 | 1.35 | 178.7 | 124.6 |

DECIDE planning adds 1.2 ms. The answers are identical. The CPU is the hand plan's, but `r3`'s latency is four times
the hand plan's: the plan does not run in parallel (1.01 times faster on all threads than on one, against 3.37 for the
hand plan). The likely cause is its one window over the unpartitioned events, which also takes the group totals
(`SUM(...) OVER ()`) where the hand plan sums them in an aggregate apart. R3-6 in `todo.md` settles it.

**On a query no rule takes.** The direct-solve check (`optimizer.direct.analyze`, every registered rule) takes
0.47 ms on a query R3 nearly admits (its square under a `when`) and reads no data, so it is the same at every size.
R4's near miss (a lower bound of 1) takes 1.4 times as long on the same machine, above the 0.14 ms that
`architecture/rules.md` and R4's `done.md` record.

**Against Gurobi.** `run.py --sf 0.125 0.25 0.5 1 --queries r3 r3_groups --modes direct gurobi`: a fresh `decidb`
process per run, median of 3, every objective agreeing. The run below had a machine load of 10 to 20:

| query | decisions | direct s | Gurobi s | speedup |
|---|---:|---:|---:|---:|
| r3 | 100,000 | 0.163 | 0.194 | 1.2x |
| r3 | 800,000 | 1.028 | 1.275 | 1.2x |
| r3_groups | 100,000 | 0.091 | 0.236 | 2.6x |
| r3_groups | 800,000 | 0.354 | 1.625 | 4.6x |

A second run at a load of 5, with 9.4 GB of swap in use, took four to five times as long on both sides and gave the
same ratios: `r3` 1.1 times at every size, `r3_groups` 2.1 times at 100,000 decisions to 7.2 times at 800,000.
Gurobi's time grows with the rows, as the plan's does. `r3`'s ratio is the latency of the hand-plan comparison above.

## Verified by

- `test_direct_r3_quadratic_knapsack.py`: an independent Gurobi oracle, the solver path and the direct path agree on the
  objective and the amounts, for each limit spelling, an equality, clamped rows, coincident breakpoints, weights of
  mixed sign and zero, infinite ends, the linear forms, groups, `when`, `per`, data limits from either side, the
  infeasible cases, three parent queries, several decisions in one budget (two curvatures, a decision the budget does
  not name, decisions under a key), and the error cases on both paths.
- `test_direct_rule_conformance.py` (`R3` in `_direct_rule_fixtures.py`): schema, prepared plans, serialization,
  EXPLAIN, near misses, and errors on the last of 5,000 rows in fifty groups.
- `test_decidb_direct_decline.cpp`: `R3AppliesShapes`, `R3DeclineShapes`, and R3's row in `EveryRuleWithItsShapes`.
