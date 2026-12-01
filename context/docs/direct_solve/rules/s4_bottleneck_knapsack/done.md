# S4 (cardinality-constrained bottleneck knapsack) — what works today

Code: `src/optimizer/decide/direct/s4_bottleneck_knapsack_rule.cpp`, with S3's per-clause readers and a plan builder of
its own made from the shared fragments. Class definition: [definition.md](definition.md).

## What it admits

One row-scoped `BOOL` decision `x` (output `INTEGER` 0/1) with no bound of its own, and:

- **A count.** `SUM(x) = k` with `k` a constant.
- **A budget.** `SUM(w*x) <= B`, weights of any sign, `B` a constant or a value of the data with one value in each
  group (the shared limit reader).
- **One scope.** The count and the budget share one scope: none, or one `by` key, as S3 reads it. A row with a NULL key
  is in no group: it is free, and the plan sets `x = 1` exactly where its reward is positive.
- **A bottleneck objective.** `MAXIMIZE MAX(r*x)` with `r` a value of the row, under a `when` of its own or none.

## What it does not admit (falls back to the solver)

A `when` or `per` on the count or the budget; a per-row clause on `x`; a count that is not `= k` with a constant `k`;
a factor on the MAX (`2 * MAX(r*x)`) or a term of the MAX without the decision (`MAX(r*x + w)`); a second objective
part; any other decision type.

## How it works

The MAX reads the rewards of the rows it keeps. A row it does not read (a NULL reward, a row its `when` drops) adds
nothing; a row it reads and that is not selected adds `r*0 = 0`. So with `P_m` the total weight of a group's `m`
lightest rows, the best selection is one of two kinds of candidate (D2, D3):

- **An anchor**: a selected row the MAX reads, worth its reward, completed by the lightest other rows. Its cost is
  `P_k` when it is among the `k` lightest, and else `P_{k-1} + w_j`.
- **A row left out**: a row the MAX reads that is not selected, worth 0, completed by the `k` lightest other rows. Its
  cost is `P_k` when it is not among the `k` lightest, and else `P_{k+1} - w_j`, which needs more than `k` rows.

The best candidate that fits the budget wins, NULL rewards last. A group is feasible when `P_k <= B`. The plan sorts
each group's rows by weight, takes the running sums at ranks `k-1`, `k` and `k+1`, scores every candidate, ranks them,
and selects the winner with its companions. `k = 0` takes a short plan that only checks the empty selection fits.

A `k` below 0, above a group's rows or not a whole number, and a group with `P_k > B`, raise the solver's infeasible
error before the first row leaves. When the MAX reads no row at all the solver path warns that the objective is 0;
direct solve answers without the warning, as the other rules do. `EXPLAIN` shows `S4_BOTTLENECK_KNAPSACK` and `max
MAX(r*x), SUM(x) = k, SUM(w*x) <= B`.

## Where it differs from the solver

Among equally good selections the plan picks one; the solver may pick another. The budget compares a DOUBLE total, so a
total within rounding of `B` can fall on the other side from the solver's tolerance, as in S3. A running total past a
DOUBLE at ranks `k-1` to `k+1` raises the too-large error where the solver may answer.

## Performance

Measured on 2026-11-30 at `357e94a894`, on an 11-core Apple M3 Pro. Queries `s4` (one count and budget) and
`s4_groups` (a count and budget per supplier) in `benchmark/decide/direct_solve/queries/`, over TPC-H `partsupp`: pick
5 offers within a supply-cost budget of 1,000, or 2 of each supplier's offers within 700, so that the best of them has
the most stock.

**Against a hand-written plan.** `run.py --compare --sf 1 --queries s4 s4_groups` (800,000 rows, best of 5, machine
load 3.2 to 3.4). Each comparator in `hand/` ranks the offers by cost in one window, takes the totals of the `k-1` and
`k` cheapest, picks the fitting offer of largest stock and completes it with the cheapest others. It has no left-out
candidate: every stock is at least 1, so leaving the best out never wins on this data.

| query | direct CPU ms | hand CPU ms | ratio | direct latency ms | hand latency ms | threads: direct, hand |
|---|---:|---:|---:|---:|---:|---:|
| s4 | 715.7 | 388.2 | 1.84 | 110.3 | 264.1 | 3.30, 1.01 |
| s4_groups | 860.7 | 558.0 | 1.54 | 110.9 | 78.1 | 3.87, 3.94 |

DECIDE planning adds 0.30 ms (`s4`) and 0.33 ms (`s4_groups`). The answers are identical. The threads column is how
many times faster each plan runs on all threads than on one. The rule takes more CPU for its three sorts and its
left-out candidates; on `s4` its latency is lower, since the hand plan's one window over all rows runs on one thread.

**Against Gurobi.** `run.py --sf 0.0125 0.125 0.25 0.5 1 --queries s4 s4_groups --modes direct gurobi --timeout 300
--repeat-budget 60 --solver-budget 300`: a fresh `decidb` process per run, median of 3 (one run for a cell past 60 s),
machine load 4.1 to 5.8. The solver path proves its answer optimal, and every answer agrees with the direct one:

| query | decisions | direct s | Gurobi s | speedup |
|---|---:|---:|---:|---:|
| s4 | 9,600 | 0.027 | 0.281 | 10.5x |
| s4 | 100,000 | 0.064 | 7.420 | 116x |
| s4 | 200,000 | 0.083 | 6.518 | 79x |
| s4 | 400,000 | 0.104 | 71.564 | 688x |
| s4 | 800,000 | 0.574 | 72.078 | 126x |
| s4_groups | 9,600 | 0.030 | 0.151 | 5.0x |
| s4_groups | 100,000 | 0.072 | 1.669 | 23x |
| s4_groups | 200,000 | 0.087 | 3.372 | 39x |
| s4_groups | 400,000 | 0.105 | 7.120 | 68x |
| s4_groups | 800,000 | 0.350 | 15.783 | 45x |

The solver path models the MAX with a binary and a big-M row per offer, a MIP; S4 sorts each group once. Gurobi's time
on `s4` is not monotone in the size (200,000 decisions took less than 100,000); that is inside its search.

## Verified by

`test/decide/suites/direct/rules/test_s4_bottleneck_knapsack.py` compares S4 with an independent 0-1 oracle: the worked
example, `k = 1`, `k = 0`, `k` equal to the rows, an anchor among and outside the `k` lightest, a best anchor that does
not fit, negative weights and budgets, negative rewards, NULL rewards beside a negative one, every reward NULL, an
objective `when` that drops rows, ties in weight and reward, a data budget, `by` groups, and each infeasible case. It
also checks a parent `LIMIT` and filter, a joined source, ties that end a parallel sort, an empty source, each error's
verdict, or kind and place, on both paths, and a NaN reward on a row the MAX drops (no error on either path). The
standard tests (`suites/direct/rule_fixtures.py`) cover S4 as every rule; `test/common/test_decidb_direct_decline.cpp`
holds the forms S4 takes, one decline per branch of its proof, and its row in the overlap test against every other rule.
