# O2 (Monge transportation) — what works today

Code: `src/optimizer/decide/direct/o2_monge_transportation_rule.cpp`, on the cross-product reading O1 shares
(`direct_monge_pairs`). Class definition: [definition.md](definition.md).

## What it admits

One row-scoped `REAL` decision `flow` over a cross product of two sides, as O1 reads its source, keys and positions
(`../o1_monge_assignment/done.md` § What it admits), with:

- **Its box.** `[0, +∞)`, the default lower bound and no other bound on `flow`.
- **Two masses.** Exactly two clauses, `per K: SUM(flow) by (K) = m`, one per side, where `m` is a column of that
  side that holds no NULL (`DirectSourceFacts::not_null`) and that the side's key determines. A relation key
  (`per s`) admits it; so does a column key that holds the mass column (`per s.spos, s.supply`), where the mass stays a
  column. A column key that does not (`per s.sid`) declines: the bound-side rewrite reads the mass from a table of its
  class's values, which is no column of the source. A mass of any numeric type is admitted (D2).
- **A Monge cost.** `MINIMIZE SUM(k * cost * flow)` with `cost` `ABS(a - b)` or `POWER(a - b, 2)` of one position of
  each side and `k >= 0`, read as O1 reads it. O1's product cost `a * b` is not a Monge cost for masses and declines.

O2 and O1 are disjoint by the right side of the side clauses: O1 takes the constant 1 and a `BOOL` decision.

## What it does not admit (falls back to the solver)

Any bound on `flow` beyond its default box; a mass that is not a column, may be NULL, or comes from a table the
rewrite builds; a product cost or a maximized cost; any other clause or objective term.

## How it works

Per side, the plan reads the classes with their masses and positions and orders them by position (ties in any order,
`../../architecture/policy.md`). A running sum of the masses gives each class its interval `[lo, hi)` on one mass
line. Each pair ships the overlap of its two intervals, `GREATEST(0, LEAST(l.hi, r.hi) - GREATEST(l.lo, r.lo))`,
joined back to every pair row, so a pair with no overlap ships 0. This is the north-west corner rule on sorted
positions, optimal for a Monge cost (`definition.md` § Correctness).

The checks raise the solver's errors:

- **Totals.** Total supply and total demand are equal when they agree within `DECIDE_FEASIBILITY_TOLERANCE` (D3);
  totals that differ by more raise the infeasible error.
- **Masses.** A mass below `-DECIDE_FEASIBILITY_TOLERANCE` or infinite raises the infeasible error. A mass within the
  tolerance below 0 ships as 0, within the solver's tolerance of its answer (D5).
- **Values.** A NaN mass raises the bound-side rewrite's own check, word for word with the solver and with its caret.
  The rule makes that check in the pass that already checks every pair (`checks_on_pairs`), so the rule driver takes
  no read of the source for it, which would copy the pairs. With an empty side there are no pairs and no check, as on
  the solver (D6).
- **Size.** A running sum past a DOUBLE raises the too-large error.

O2 gives no number-range warning: it does not divide. `EXPLAIN` shows `O2_MONGE_TRANSPORTATION` and `x >= 0, SUM(x) =
mass in each left and each right class, min SUM(ABS(a - b)*x) or SUM((a - b)^2*x)`.

## Where it differs from the solver

Among equally cheap flows the plan returns the north-west corner flow; the solver may return another. A class's flow
lands on one copy of a duplicated row, as in O1.

## Performance

Measured on 2026-11-30 at `357e94a894`, on an 11-core Apple M3 Pro. The query is
`benchmark/decide/direct_solve/queries/o2.sql`: `supplier` paired with itself, each supplier shipping and receiving its
nation key's units, by balance on one side and by key on the other, the least total distance. Its decision count is the
square of the supplier count.

**Against a hand-written plan.** `run.py --compare --sf 0.32 --queries o2`, best of 5, machine load 3.2 to 3.4, over
3,200 suppliers a side (10.24M pairs), beside `hand/o2.sql`, which lays each side's masses end to end by position and
ships each pair the overlap of its intervals, with the rule's checks for a negative mass and unequal totals. Both gave
the same answer.

| query | direct CPU ms | hand CPU ms | ratio | direct latency ms | hand latency ms | threads: direct, hand |
|---|---:|---:|---:|---:|---:|---:|
| o2 | 641.0 | 279.1 | 2.30 | 649.7 | 280.6 | 1.02, 1.00 |

DECIDE planning adds 0.34 ms. The threads column is how many times faster each plan runs on all threads than on one;
neither plan gains from more threads, since each side's running sum is one ordered window. The rule's extra work is the
pass that checks every pair before any pair is returned, and the copy and class ranks of each side, which the hand
plan does not need on distinct supplier rows.

**Against Gurobi.** `run.py --sf 0.01 0.02 0.04 0.08 0.16 --queries o2 --modes direct gurobi --timeout 300
--repeat-budget 60 --solver-budget 300`: a fresh `decidb` process per run, median of 3, machine load 4.1 to 5.8. Every
Gurobi objective agrees with the direct one within 1e-6. Times include process start and database open, about 20 ms.

| Suppliers a side | decisions | direct s | Gurobi s | speedup |
|---:|---:|---:|---:|---:|
| 100 | 10,000 | 0.022 | 0.047 | 2.1x |
| 200 | 40,000 | 0.025 | 0.089 | 3.6x |
| 400 | 160,000 | 0.033 | 0.290 | 8.7x |
| 800 | 640,000 | 0.064 | 1.290 | 20.1x |
| 1,600 | 2,560,000 | 0.180 | 7.406 | 41.1x |

The solver path builds one continuous flow per pair and an equality per class, a transportation LP that Gurobi solves
quickly; O2 sorts each side's n rows, so the gap grows with the side.

## Verified by

`test/decide/suites/direct/rules/test_o2_monge_transportation.py` compares O2 with the independent oracle: the definition's
example, unequal side sizes, a zero mass, equal positions, both costs, unit masses (O1's answer), totals equal only
within the tolerance, a column key that holds the mass, and the infeasible cases (totals that differ, a negative mass,
an infinite one), beside a tiny negative mass that answers. Error cases check that both paths raise the same error, by
kind and place: a NaN mass with both sides present, and with the other side empty (no rows, no error). A plan test
checks that the rule driver takes no read for the row checks. The standard tests (`suites/direct/rule_fixtures.py`)
cover O2 as every rule; `test/common/test_decidb_direct_decline.cpp` holds the forms O2 takes, one decline per branch of
its proof, and its row in the overlap test against every other rule.
