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
  be NULL: a constant, or a column a scanned table declares NOT NULL, read directly or through a subquery, a CTE or
  an inner join, and a value NULL only where such columns are, such as `t / 10.0` (the clause reader drops the NULL
  test of such a column, framework `done.md` § NULL values). Over a VALUES list, which declares nothing, the square is
  admitted when it reads no column: `SUM(POWER(x, 2)) - SUM(2*t*x)` is the same problem.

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

Group-then-join over three reads of the source (`DirectJoinClassAnswers`), as N1 builds it. Each read starts the same
way: each row reads its scope and its data limits, and per decision its bounds, `K`, `b` and `a`, then each item's
box, `c` and `r`, with its checks. The first two reads give one row per budget group:

1. The first read sums each group's totals in a hash aggregate on the group key, as the hand plan sums them apart from
   its window: the spend at price 0, the most and least the group can spend, the piece before the first event, the
   tightest of each data limit, and whether every row's checks held.
2. On the second read each item becomes two events, one per breakpoint: the price `(c - left)/r` where it leaves the end it holds at a low
   price (`hi` when `r > 0`, else `lo`), and `(c - right)/r` where it reaches the other. Each carries its change to the
   slope and offset of `S`. An infinite end has no breakpoint and changes nothing; an item free from the start puts
   its slope in the piece before the first event. A row with several decisions unpivots into one event per item and
   breakpoint by a cross product with a small numbers list (`DirectCrossWithNumbers`, as R1 unpivots its decisions).
3. One window per group sums the changes in order of price, framed by RANGE: events at one price are peers, and each
   sees all their changes, so coincident breakpoints need no grouping. Since `S` is continuous, `S` at each event is
   exact whatever the order of equal prices. The window holds the two running sums alone, which share one sort; the
   group's totals join each event on the key after it. A total beside them in the window (`SUM(...) OVER ()`) kept the
   window of a budget over every row on one thread.
4. One aggregate per group takes the last event at which `S` is at least `T` (`max`, and `arg_max` for its slope and
   offset). The price solves the piece by one division.

The third read joins each row to its group's price and clamps each item. The totals' aggregate holds every row before
an event reads them, and the price's aggregate every event before the group's checks run, and the join builds on the
groups, so an error raises however little of the result a parent reads.

## Performance

Queries `r3` (one budget) and `r3_groups` (a budget per supplier) in `benchmark/decide/direct_solve/queries/`, over
TPC-H `partsupp`: ship close to `ps_availqty` with at most 5,000 per offer, under a budget on `SUM(ps_supplycost *
ship)`, the target and the weight read from columns.

**Against a hand-written plan.** `run.py --compare --sf 1 --queries r3 r3_groups` (800,000 rows, best of 5, machine
load 11 to 14 on 11 cores). Each comparator in `hand/` runs the same breakpoint search and carries the rule's value
checks and number-range warning; on this data the least spend is 0, so it folds the infeasible check:

| query | direct CPU ms | hand CPU ms | ratio | direct latency ms | hand latency ms | threads: direct, hand |
|---|---:|---:|---:|---:|---:|---:|
| r3 | 1,201.3 | 989.1 | 1.21 | 190.3 | 272.8 | 4.43, 2.76 |
| r3_groups | 1,053.9 | 808.7 | 1.30 | 129.2 | 108.5 | 4.76, 4.15 |

DECIDE planning adds 1.3 ms. The answers are identical. The threads column is how many times faster each plan runs
on all threads than on one. With the group totals in the window (`SUM(...) OVER ()` beside the running sums), `r3`
took 923 ms at the same CPU and ran 1.01 times faster on all threads than on one; summing them in an aggregate on a
read of their own costs one more read and wins the threads. Run back to back at one load (8 to 9), the plan with the
totals in the window took 0.93 to 1.06 s on `r3` and 0.17 to 0.19 s on `r3_groups`, and this one 0.25 to 0.28 s and
0.14 s. Giving the totals the running sums' order instead, so the window shares one sort, halved `r3` and doubled
`r3_groups`.

**On a query no rule takes.** The direct-solve check (`optimizer.direct.analyze`, every registered rule) takes
0.47 ms on a query R3 nearly admits (its square under a `when`) and reads no data, so it is the same at every size.
R4's near miss (a lower bound of 1) takes 1.4 times as long on the same machine, above the 0.14 ms that
`architecture/rules.md` and R4's `done.md` record.

**Against Gurobi.** `run.py --sf 0.0125 0.125 0.25 0.5 1 --queries r3 r3_groups --modes direct gurobi`: a fresh
`decidb` process per run, median of 3, every objective agreeing, machine load 12 to 18:

| query | decisions | direct s | Gurobi s | speedup |
|---|---:|---:|---:|---:|
| r3 | 9,600 | 0.030 | 0.033 | 1.1x |
| r3 | 100,000 | 0.068 | 0.136 | 2.0x |
| r3 | 200,000 | 0.077 | 0.251 | 3.3x |
| r3 | 400,000 | 0.163 | 0.534 | 3.3x |
| r3 | 800,000 | 0.281 | 0.973 | 3.5x |
| r3_groups | 9,600 | 0.051 | 0.041 | 0.8x |
| r3_groups | 100,000 | 0.071 | 0.167 | 2.3x |
| r3_groups | 200,000 | 0.083 | 0.308 | 3.7x |
| r3_groups | 400,000 | 0.110 | 0.712 | 6.5x |
| r3_groups | 800,000 | 0.175 | 1.247 | 7.1x |

Gurobi's time grows with the rows faster than the plan's. At 9,600 decisions both take a few hundredths of a second,
and the plan's three reads and its window cost `r3_groups` more than Gurobi's solve.

## Verified by

- `suites/direct/rules/test_r3_quadratic_knapsack.py`: an independent Gurobi oracle, the solver path and the direct path agree on the
  objective and the amounts, for each limit spelling, an equality, clamped rows, coincident breakpoints, weights of
  mixed sign and zero, infinite ends, the linear forms, groups, `when`, `per`, data limits from either side, the
  infeasible cases, three parent queries, several decisions in one budget (two curvatures, a decision the budget does
  not name, decisions under a key), a target divided by a constant, a NOT NULL target read through a subquery, a CTE
  and a join, and the error cases on both paths.
- `suites/direct/test_rule_conformance.py` (`R3` in `suites/direct/rule_fixtures.py`): schema, prepared plans, serialization,
  EXPLAIN, near misses, and errors on the last of 5,000 rows in fifty groups.
- `test_decidb_direct_decline.cpp`: `R3AppliesShapes`, `R3DeclineShapes`, and R3's row in `EveryRuleWithItsShapes`.
