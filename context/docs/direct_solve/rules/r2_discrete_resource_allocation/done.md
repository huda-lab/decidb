# R2 (discrete separable convex resource allocation) — what works today

Code: `src/optimizer/decide/direct/r2_discrete_resource_allocation_rule.cpp`, over R3's plan in
`direct_budget_price.cpp` (framework `done.md` § Priced budget). Class definition: [definition.md](definition.md).
The rulings it follows are in [todo.md](todo.md) § Rulings.

## What it admits

One `INT` decision on each row (`DirectIsOneRowDecision`), with:

- **A box.** Per-row bounds from `DirectReadBounds`, constants or values of the row, the default `[0, ∞)` included,
  and infinite ends (D5). The solver path folds a bound into whole ends before any rule reads it, so `x <= 2.5` is
  `x <= 2`, and a bound read from a column never lowers the default floor of 0.
- **One budget, in any scope.** `L <= SUM(c*x) <= U` in any spelling (`<=`, `>=`, `=`, `BETWEEN`, `<`, `>`, clauses
  written apart), the only aggregate clauses, over every row, per `by` group, `per K:` or under a `when` (outside or
  inside the sum), with limits constant or read from the data (the tightest of a group's applies). Each limit is
  rounded to the whole numbers the sum can take: an upper limit down, a lower one up, and a strict one past itself
  (`SUM(x) < 10` is `SUM(x) <= 9`). Of equal constant limits on one side, a strict one holds.
- **A whole coefficient.** `c` is one nonzero whole constant (D3, D11), written once or as several terms
  (`SUM(x + x)`). Each limit is divided by `c` before it is rounded, so `SUM(2*x) <= 9` is `SUM(x) <= 4`, and a
  negative `c` swaps the sides: `SUM(-x) >= -5` is `SUM(x) <= 5`. This is MIP presolve's division of an integer row by
  its common coefficient.
- **One objective,** read as R3 reads it (`DirectReadPricedObjective`): `SUM` parts of linear terms, per-row
  constants and exactly one square `k*(w*x + t)^2`, on every row and convex, with `k` and `w` constants (D2). One
  curvature `K = k*w²` on every row. `SUM(POWER(x - target, 2))` is the common form; a square that reads a column the
  source may hold NULL in declines, as R3's does.

## What it does not admit (falls back to the solver)

A `REAL` or `BOOL` decision, several decisions (D12), a decision of the whole query or of a key, a weight read from the
data, of 0 or that is no whole number (D11), a `<>` on the sum, which bounds no side, and every objective R3 declines. The C++ decline cases
(`test_decidb_direct_decline.cpp`, `R2DeclineShapes`) name each.

## The answer

Each row orients as minimize `K*x^2 + b*x`, and its q-th unit costs `K*(2q - 1) + b`, which grows with q. Each group
is answered on its own, at its own price. A row outside every budget (a NULL key, a `when` that is false) takes its
own whole minimum, `CLAMP(CEIL(c - 1/2), lo, hi)`.

1. **The target.** Each row's own whole minimum takes every unit that costs less than 0, `CLAMP(CEIL(c - 1/2), lo, hi)`
   with `c = -b/(2K)`. Their sum over the group is the unpriced spend. When it breaks a limit, that limit is the target
   `T`; otherwise `T` is the unpriced spend itself. A group whose limits are all NULL has no budget, and its rows take
   their own whole minima. The test is on the whole minima, not R3's continuous ones: targets of 1.4 on three rows spend
   4.2 continuously and 3 in whole units, so `SUM(x) <= 4` does not bind.
2. **The price.** R3's search finds the continuous price `λ` at which the rows' continuous answers sum to `T`, on
   either side of 0 (targets of 0.6 on three rows under `SUM(x) <= 2` need a price below 0).
3. **The floor.** Each row takes `FLOOR(CLAMP(c - λ*r, lo, hi))`, every unit that costs at most `-λ - K`. With one `K`
   on every row the floor is a threshold, and the units still owed, `T` less the floors' sum, are fewer than the rows
   left with a fraction. Each such row's next unit costs less than any row's second next unit.
4. **The units owed.** The group's rows are ranked by their next unit's cost, and the first `T` less the floors' sum
   take one more. A row at its upper end has no next unit and ranks last.

Every unit taken costs no more than every unit left, so the answer is the `T` cheapest units, an optimum. Units that
cost the same are interchangeable: which tied rows take the last units follows the window's sort, and may differ from
the solver's (D4, `../../architecture/policy.md`). The answer is a `BIGINT`, the decision's type.

**Like the solver.** An empty box, limits that cross (an equality between two whole numbers, `SUM(x) = 11.5` or
`SUM(2*x) = 9`, included), and a limit the rows cannot reach raise infeasible. A NaN target, an infinite linear coefficient and a NaN
bound raise the solver's messages at the value. An empty source returns no rows, whatever the budget says. A floor past
2^53 raises the whole-number range error the solver raises for an answer there (`DirectCheckWholeAnswer`), where the
solver path itself may call such a query unbounded instead.

**Numbers.** As R3's (its D1): no certification pass, and the framework's one number-range warning where a quotient
falls below the normal range. The floors' sum is a `DOUBLE`, exact while it stays within 2^53.

## How it works

R3's three reads (`DirectPriceTotals`, `DirectPriceClasses`, `DirectPriceRows` with `DirectPricedProblem::whole`): the
first two give the price and `T` of each group, and the third joins them back and floors each row, with its next unit's cost as `floor - c` (the
cost is `2K*(floor - c) + K`, so with one `K` the order is the same). Over that, R2's own stages:

1. **P7.** The group key, the floor, its next cost, `T`, and the checks: the class plan's and the floor's range.
2. **W.** One window over each group in order of the next cost: each row's rank (`ROW_NUMBER`) and the floors' sum,
   framed over the group so that both share one sort.
3. **A.** `x = floor + 1` where the rank is within `T` less the floors' sum, else the floor, cast to the decision's
   type.

The window holds every row before it gives one, and the checks stand below it, so an error raises however little of
the result a parent reads.

## Performance

Queries `r2` (one budget) and `r2_groups` (a budget per supplier) in `benchmark/decide/direct_solve/queries/`, over
TPC-H `partsupp`: ship whole crates of 10 units, each offer as close to `ps_availqty` as its cap of 500 crates allows,
under a budget on the crates, `SUM(crates) <= 15000000` or `SUM(crates) by (ps_suppkey) <= 15000`. The square is
`POWER(10 * crates - ps_availqty, 2)`: the same target written `POWER(crates - ps_availqty / 10.0, 2)` declines, as
the framework's todo records (NULL-DIVIDE).

**Against a hand-written plan.** `run.py --compare --sf 1 --queries r2 r2_groups` (800,000 rows, best of 5, machine
load 11 to 13 for `r2` and 4 to 5 for `r2_groups`, on 11 cores). Each comparator in `hand/` runs R3's breakpoint search
for the whole target, floors each answer at the price, gives the units owed by one `ROW_NUMBER` in order of the next
unit's cost, and carries the rule's value checks and whole-number range check:

| query | direct CPU ms | hand CPU ms | ratio | direct latency ms | hand latency ms | threads: direct, hand |
|---|---:|---:|---:|---:|---:|---:|
| r2 | 1,337.7 | 939.6 | 1.42 | 253.3 | 334.2 | 3.72, 1.95 |
| r2_groups | 1,452.0 | 930.3 | 1.56 | 216.6 | 135.4 | 3.76, 3.82 |

DECIDE planning adds 1.6 ms. The answers are identical. The threads column is how many times faster each plan runs on
all threads than on one.

**Against Gurobi.** `run.py --sf 0.0125 0.125 0.25 0.5 1 --queries r2 r2_groups --modes direct gurobi --timeout 300
--repeat-budget 60 --solver-budget 300`: a fresh `decidb` process per run, median of 3 (one run for a cell past 60 s),
machine load 12 to 18. The solver path proves its answer optimal (`decide_mip_gap` defaults to 0), and every answer it
returned agrees with the direct one:

| query | decisions | direct s | Gurobi s | speedup |
|---|---:|---:|---:|---:|
| r2 | 9,600 | 0.032 | 0.034 | 1.1x |
| r2 | 100,000 | 0.071 | past 300 | - |
| r2 | 800,000 | 0.388 | not run | - |
| r2_groups | 9,600 | 0.061 | 75.9 | 1,250x |
| r2_groups | 100,000 | 0.089 | past 300 | - |
| r2_groups | 800,000 | 0.390 | not run | - |

At 9,600 decisions `r2`'s budget does not bind: every offer takes its own whole minimum, and both sides take the same
time. Once a budget binds, the solver path must prove a whole-number optimum, and at 100,000 decisions it returns none
within 300 s on either query; the runner then skips the larger sizes. The direct plan takes 0.4 s at
800,000. Allowed a gap of 1e-4 (`SET decide_mip_gap=1e-4`), Gurobi returns `r2` at 100,000
decisions in 91 s with an objective of 1,428,582,935,456, 0.004% above the direct plan's 1,428,524,081,956.

## Verified by

- `test_direct_r2_discrete_resource_allocation.py`: an independent Gurobi oracle (integer variables), the solver path
  and the direct path agree on the objective, with every answer a whole number in its box and the budget met, for the
  worked example (a tie), a budget that binds for the continuous answers only and one that binds for the whole answers
  only, rounded targets, every unit owed tied, each limit spelling, limits that are no whole number, strict ones and
  strict ones beside a tighter or looser limit, coefficients that divide a limit or round it, one written as six terms, negative ones on constant
and strict data limits, box ends of a half read from a column, an equality between two whole
  numbers, clamped rows, open, free and negative boxes, groups with a price each (where one rank over all rows would
  give a unit to the wrong group), `per K:`, a `when` outside and inside the sum and with a key, rows outside every
  budget, data limits from either side, fractional and strict, the objective forms, fifty rows, the infeasible cases,
  three parent queries, and the error cases on both paths.
- `test_direct_rule_conformance.py` (`R2` in `_direct_rule_fixtures.py`): schema, prepared plans, serialization,
  EXPLAIN, near misses, and errors on the last of 5,000 rows, the whole-number range error among them.
- `test_decidb_direct_decline.cpp`: `R2AppliesShapes`, `R2DeclineShapes`, and R2's row in `EveryRuleWithItsShapes`.
