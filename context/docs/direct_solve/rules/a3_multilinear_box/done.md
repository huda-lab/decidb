# A3 (multilinear optimization over a box) — what works today

Code: `src/optimizer/decide/direct/a3_multilinear_box_rule.cpp`, on A1's verify-then-stream projections, with the
product reader `DirectReadProductTerm` (`direct_bound_reader`). Class definition: [definition.md](definition.md).

## What it admits

Two to four row-scoped `REAL` decisions (D1), with:

- **A finite box each.** A constant box at plan time: the default lower bound 0 or a constant, and a constant upper
  bound below 1e20. A bound read from the row may only narrow it (`x BETWEEN 0 AND 10 AND x <= cap`): an end of `inf`
  or NULL on a row leaves the constant end, and `-inf` empties the box (D5). A lower bound read from the row beside no
  constant one replaces the default 0, so it declines, as an upper bound read from the row alone does.
- **No other clause.** Only the boxes; no aggregate, no `when`, no key.
- **A multilinear objective.** `MINIMIZE` or `MAXIMIZE` of SUM parts whose terms are linear terms, constants, and at
  least one product of two linear forms in two different decisions under a data coefficient
  (`SUM(s*m*ps_supplycost - 50*m)`, `(x - 1)*(y + 2)`, `x*y + y*z - z*w`). The binder refuses a product of three
  decisions on every path, so A3's decisions are joined by products of two (D4). An objective with no product is A1's
  (D3).

## What it does not admit (falls back to the solver)

A square of a decision (`x*x`, `(x - 1)*(x + 2)`); a factor in two decisions (`(x + y)*z`); one decision or more than
four; an `INT` or `BOOL` decision; an end that is not a finite constant (a bound read only from the row); any clause
beyond the boxes; a `when` or a key on the objective.

## How it works

With every other decision fixed, the objective is linear in each decision, so a corner of the box is optimal
(`definition.md` § Correctness). The plan follows A1: it reads and checks every row, then streams. One projection
computes each of the `2^k` corners' values on the row (as a minimization), and each decision's answer is its end at the
first corner whose value equals the least of them (D6). It needs no cross product and no row number, so duplicate rows
each get their answer, on every thread.

A NaN or infinite coefficient or end, and an empty box, raise the solver's errors word for word, with their caret. A
corner value that is not finite raises the too-large error. `EXPLAIN` shows `A3_MULTILINEAR_BOX` and `min/max
SUM(c*x*y + c*x), l <= x <= u, each row's best box corner`.

## Where it differs from the solver

Where corners tie, the plan takes the first in its order; the solver may return another optimum, a corner or a point
between tied corners. HiGHS refuses a product of decisions in the objective, so on HiGHS direct solve is the only path
that answers; the solver path needs Gurobi.

## Performance

Measured on 2026-11-30 at `357e94a894`, on an 11-core Apple M3 Pro. The query is
`benchmark/decide/direct_solve/queries/a3.sql`, over TPC-H `partsupp`: price each offer by the share `s` of its stock
shipped and its markup `m`, with a fixed cost per point of markup.

**Against a hand-written plan.** `run.py --compare --sf 1 --queries a3` (800,000 rows, best of 5, machine load 3.2 to
3.4), beside `hand/a3.sql`, which writes the four corner values as the minimization the rule compares, checks every
value is finite before the first row leaves, and takes the first best corner. Both gave the same answer.

| query | direct CPU ms | hand CPU ms | ratio | direct latency ms | hand latency ms | threads: direct, hand |
|---|---:|---:|---:|---:|---:|---:|
| a3 | 76.3 | 100.3 | 0.76 | 17.1 | 18.3 | 3.58, 4.48 |

DECIDE planning adds 1.73 ms. The threads column is how many times faster each plan runs on all threads than on one.
The rule takes less CPU than the hand plan: it computes each corner's value once in one projection, where the hand
plan carries them through a subquery and a materialized verdict.

**Against Gurobi.** `run.py --sf 0.0125 0.125 0.25 0.5 1 --queries a3 --modes direct gurobi --timeout 300
--repeat-budget 60 --solver-budget 300`: a fresh `decidb` process per run, median of 3, machine load 4.1 to 5.8. Every
Gurobi objective agrees with the direct one within 1e-6:

| decisions | direct s | Gurobi s | speedup |
|---:|---:|---:|---:|
| 9,600 | 0.024 | 0.500 | 21x |
| 100,000 | 0.030 | 4.743 | 156x |
| 200,000 | 0.033 | 9.458 | 284x |
| 400,000 | 0.034 | 19.570 | 580x |
| 800,000 | 0.037 | 38.175 | 1,032x |

The solver path hands Gurobi a nonconvex quadratic objective, one bilinear term per row, which it solves by spatial
branching; A3 compares four corners per row in one pass, so its time barely moves with the size.

## Verified by

`test/decide/suites/direct/rules/test_a3_multilinear_box.py` compares A3 with the independent oracle on Gurobi: the worked
example in both senses, two, three and four decisions, shifted factors, ends read from the row (NULL and `inf`
included), the pricing query, equal corner values, a coefficient of 0, a NULL weight, an empty box, and parent
queries. `suites/direct/test_user_facing.py` compares the error texts with the solver's. The standard tests
(`suites/direct/rule_fixtures.py`, forced to Gurobi) cover A3 as every rule; `test/common/test_decidb_direct_decline.cpp`
holds the forms A3 takes, one decline per branch of its proof, and its row in the overlap test against every other
rule; `test_decidb_direct_readers.cpp` reaches each arm of the product reader.
