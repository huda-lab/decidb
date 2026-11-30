# R2 (discrete separable convex resource allocation) — open work

R2 splits a whole number of units among `INT` decisions that each want to be near their own best value, a convex
penalty per row. What works is in [done.md](done.md) and the class in [definition.md](definition.md). How to work
and the checks are in `../../framework/todo.md` § How to work any task.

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
- **D6 — strict limits and `<>` (agent, 2026-11-28).** A whole sum meets a strict limit as the next whole number
  inside it, so `SUM(x) < 10` is `SUM(x) <= 9`, a constant limit and one read from the data alike. Of two constant
  limits on one side the tighter holds, and of two equal ones the strict. A `<>` on the sum bounds no side, so the
  shared budget reader declines it for every rule that reads a budget.
- **D7 — the range error past 2^53 (agent, 2026-11-28).** A floor past 2^53 raises the whole-number range error, as A1
  does (`DirectCheckWholeAnswer`), though the solver path may call such a query unbounded: the direct path cannot
  return the answer exactly and says so at the decision.
- **D8 — limits rounded in the class plan (agent, 2026-11-28).** Every limit of a whole sum, constant or read from the
  data, is rounded where the class plan reads it (`DirectBudgetLimit`), one path for both: a data limit has no value
  before the plan runs, and rounding the constants apart would be a second path for the same shape.
- **D9 — an item the price does not move takes its whole minimum (agent, 2026-11-28).** A row outside every budget (a
  NULL key, a `when` that is false) has `r = 0` and no target, and takes `CLAMP(CEIL(c - 1/2), lo, hi)`, its optimum
  with no budget. It shares no group with the budget's rows, so it never takes a unit owed and adds nothing to a
  group's floors.
- **D10 — one curvature in a budget (owner, 2026-11-30).** The floor at R3's price takes the units that cost at most
  `-λ - K`, a threshold of each item's own `K`, so with two curvatures an item may need two more units while another
  gives one back. Three items with `K = 10` and target 1.7 and one with `K = 1` and target 3.2, under `SUM(x) = 7`:
  R3's price gives 1.6, 1.6, 1.6, 2.2, the floor and the cheapest next units give 2, 2, 1, 2 (objective 8.14), and the
  optimum is 2, 2, 2, 1 (7.54). Decisions of unequal `K` in one budget decline to the solver.
- **D11 — whole coefficients only (agent, 2026-11-30).** D3 divides each limit by the coefficient `c` before the class
  plan rounds it. A `c` with no exact binary value lands the quotient just under the whole number it stands for
  (`0.3 / 0.1` is 2.9999999999999996), and the floor then admits one unit fewer than the solver, whose tolerance admits
  `SUM(0.1*x) <= 0.3` at 3. A whole `c` divides a whole limit exactly, so R2 admits a whole `c` and declines any other.
  The division is built at plan time; on a limit read from the data it runs on each row, where the class plan reads
  the limit (D8).
- **D12 — several decisions stay with the solver (owner, 2026-11-30).** Two decisions of one row can each take a unit
  owed, so the rank runs over items while the answer is one row with a column per decision, and the source has no row
  identity to fold items back by. Either plan that does it roughly doubles R2's: unpivot, rank and pivot by a row
  number (`ROW_NUMBER() OVER ()`, a streaming window DuckDB runs on one thread), or a third read that gives a unit to
  each item below the group's cut and hands out the tied units by a running count over the group. No query of the
  benchmark or the tests has the shape, so R2 reads one decision and several decline. Admitting them would also take
  D10's one curvature across decisions and a common whole coefficient, and decline a decision the budget does not name.

## R2-4 — Benchmark

- **Problem.** R2's cost against a hand plan and against Gurobi is unmeasured.
- **Change.** Add `r2` and `r2_groups` to `benchmark/decide/direct_solve/queries/` and `hand/`, and measure them as
  R3's are measured: `run.py --compare --sf 1` and a Gurobi sweep at sf 0.125 to 1.
- **Needs.** Nothing.
- **Done when.** The figures are in R2's `done.md`.
