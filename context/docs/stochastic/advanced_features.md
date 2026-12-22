# Stochastic DECIDE: advanced features

Features set aside: the core language in [language.md](language.md) does not need them. Each entry says what the feature
is, the syntax proposed so far if any, and what is unresolved. Nothing here is built.

## 1. Recourse: a decision taken once a value is known (`AFTER`)

In the core language every decision is taken before any uncertain value is known and is one number. Recourse adds
decisions taken afterwards. Proposed syntax:

```sql
SELECT item, order_qty, rush
FROM items i
SCENARIO JOIN forecasts f USING (item) ACROSS scenario
DECIDE order_qty(INT), rush(INT) AFTER f.demand
SUCH THAT probability(order_qty + rush >= f.demand) = 1
MINIMIZE sum(cost * order_qty) + expected(sum(rush_cost * rush))
```

`DECIDE rush(INT) AFTER f.demand` declares a decision taken once `demand` is known. It is a plan: one value for each
outcome of `demand`. A shop orders stock today; demand is 80, 100 or 120. With 100 ordered:

| Demand | `order_qty` | `rush` |
|---|---|---|
| 80 | 100 | 0 |
| 100 | 100 | 0 |
| 120 | 100 | 20 |

A constraint that reads `rush` is checked in each scenario with that scenario's value, and
`expected(sum(rush_cost * rush))` averages the plan's cost. Without `AFTER`, `rush` is one number fixed today and must
be 20 in every case.

A soft constraint that may fail at a price is the same construct: the shortfall is a decision `AFTER` the uncertain
value, and its expected cost stands in the objective.

DECIDE can already express recourse over an ordinary join, with a decision keyed by scenario
(`DECIDE per g.scenario: short(REAL)`). `AFTER` would hide the key.

Unresolved:

1. **`probability(c) = 1` beside an `AFTER` decision.** It reads as a statement about probability but
   means "in every scenario, with that scenario's `rush`".
2. **Output.** An `AFTER` decision has one value per scenario; `SELECT` shows its average, or one row per scenario.
3. **What `AFTER demand` keys on.** With several uncertain names, the decision has one value per scenario, or one per
   value of `demand` alone.
4. **An expression that reads an `AFTER` decision** is uncertain and must stand inside a scenario
   reducer; the rule is not written.
5. **The word.** `AFTER` has no precedent in a SQL system.
6. **One scenario set.** A plan is shared by every clause that reads it, so those clauses must read the same
   scenarios.

## 2. Multi-stage: decisions in several rounds

"Order, see week 1's demand, reorder, see week 2's." A decision of a round may depend on what that round has seen and
on nothing later (non-anticipativity).

`AFTER demand_week1` does not give this on its own. A scenario table of independently sampled paths has no two
scenarios that agree on week 1, so "one value per outcome of week 1" is one value per scenario, and the decision sees
week 2. It holds only if scenarios share their early values (a scenario tree). What the scenario table must look
like, or what else the query must say, is not settled.

## 3. Joint chance constraints

Several constraints that hold together with one probability: "in 95% of scenarios, every depot is within capacity."
`probability(c) >= p` on each constraint separately is weaker, since each may fail in a different 5%. It needs a way to
group constraints under one probability. With `probability` a reducer over a condition, a condition that joins
several comparisons (`probability(c1 AND c2) >= p`) is a candidate spelling; one that covers every class of a `per`
is not found.

## 4. Spread (variance)

Penalizing how much an outcome swings, as in the Markowitz portfolio: maximize the average gain minus a multiple of
its variance. It has no reducer, and it gives a quadratic model. In reducer form it would be a third scenario
reducer beside `expected` and `probability`.

## 5. Scenario weights

In the core language every scenario counts equally. Scenarios are often not equally likely: a planner's normal, good
and bad year at 60%, 20% and 20%, or the output of a tool that reduces a large scenario set to a few representatives.

Proposed, not settled: one optional word on the join, naming a column of the scenario table.

```sql
SCENARIO JOIN forecast f USING (id) ACROSS scenario weight f.prob
```

| Reducer | With weights |
|---|---|
| `expected(e)` | a weighted average |
| `probability(c)` | the total weight of the scenarios where `c` holds |
| `expected(lowest n percent: e)` | the lowest scenarios that together carry `n`% of the weight |

- The weight is one value per scenario; two weights inside one scenario is an error, and so is a negative one.
- Weights are relative: they are divided by their total, so 60/20/20 and 0.6/0.2/0.2 mean the same.
- A separate table of (scenario, weight) needs no syntax: joined to the scenarios in a subquery, it is a source.
- The error that `probability(c) = p` raises when `p` times the scenario count is not a whole number
  ([language.md](language.md) §5.2) has no simple form under weights.

## 6. Uncertain values in `when`, `per` and `by`

The core language refuses an uncertain value in a `when`, a `per` or a `by` ([language.md](language.md) §4).
`expected(sum(when f.demand > 100: x))` is well defined scenario by scenario, but the rows kept, and under `per` the
number of constraints, would differ per scenario. Accepting it needs a rule for a scenario that keeps no row, and
changes no query that is accepted without it. For a `sum`, the filter can be written as a coefficient:
`expected(sum(CASE WHEN f.demand > 100 THEN 1 ELSE 0 END * x))`.
