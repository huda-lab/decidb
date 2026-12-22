# Stochastic DECIDE: what it means for the system

The parts of DeciDB that the [language](language.md) affects. Each section says what changes, why it is tricky, and an
approach to start from. The approaches are suggestions; the design is left to whoever builds it.

| Part | What is tricky | Suggested approach |
|---|---|---|
| Scenario data (§1) | an ordinary join multiplies the rows by the scenarios | one row per stock, with its scenarios in a list |
| Problem formulation (§2) | a chance constraint needs a yes/no decision per scenario | the smallest form for each reducer |
| `EXPLAIN` (§3) | the scenario count sets the problem size, and `EXPLAIN` reads no data | show the join and the uncertain columns; the count under `ANALYZE` |
| `DIAGNOSE` (§4) | a chance constraint has two numbers to edit | let both move in one run, and report the whole constraint |
| `VERIFY` (§5) | a check that shares code with the solve repeats its mistakes | compute from the data, separately |
| `sample` (§6) | draws must be repeatable and independent | a generator of its own |

## 1. Scenario data

Each stock carries one value per scenario. With an ordinary join, 10,000 stocks and 1000 scenarios become 10 million
rows, and every later step has to handle them.

Keep one row per stock, with its scenarios in a list. Only the scenario reducers look inside the list.

- **Fold early.** Both table shapes ([language.md](language.md) §3.1) become the list form at the join, so the rest of
  the system has one case.
- **Position is the scenario.** Position 7 must mean the same scenario in every row, which is why a missing, duplicate
  or NULL value is an error.
- **Memory still grows with the scenarios.** The lists hold all 10 million values. What stays small is the number of
  rows, which joins, filters and decisions work on.

## 2. Problem formulation

Each reducer gives the solver a different problem. With 1000 scenarios:

| Constraint | Added constraints | Added variables | Solve time |
|---|---|---|---|
| `expected(...) >= 100` | 1 | none | under 0.1 s |
| `probability(...) = 1` | 1000 | none | 0.7 s |
| `expected(lowest 5 percent: ...) >= -300` | 1001 | 1001 numbers | 0.5 s |
| `probability(...) >= 0.95` | 1001 | 1000 yes/no | not solved in 60 s |

The times are one test: 50 stocks, random gains, whole-number decisions, one budget, models written by hand, Gurobi with
4 threads. They compare the forms and are not a benchmark. After 60 seconds the last one had an answer with a 62% gap.

Use the smallest form for each reducer, and add yes/no decisions only when the query needs them.

- **`expected` averages first only over a plain sum.** `expected(sum(g.gain * x))` needs one average per stock. With
  `max` or `abs` over a decision inside, averaging first gives a wrong answer, and each scenario needs its own terms.
- **A tail is cheap in one direction.** `expected(lowest ...)` with `>=` or `MAXIMIZE`, and `expected(highest ...)` with
  `<=` or `MINIMIZE`, need one threshold and one number per scenario (Rockafellar and Uryasev). The other directions
  need yes/no decisions.
- **A chance constraint switches a scenario off with a large constant.** Too small, and valid answers are lost; too
  large, and the solve is slow and numerically weak. Compute it from the data, per scenario.
- **A share becomes a count of scenarios, and doubles are not exact.** `0.07 * 100` is 7.000000000000001, which rounds
  up to 8. The conversion has to absorb that error.
- **A solver has no strict comparison.** This is the reason for the rule on comparisons inside `probability`
  ([language.md](language.md) §5.2).

**What DECIDE can already express.** With the scenario table joined as ordinary data, the scenario is a key, and part of
the extension is shorthand over it:

| Proposed | Today |
|---|---|
| `expected(sum(g.gain * x))` | `sum(g.gain * x) / M`, with `M` scenarios |
| `probability(sum(g.gain * x) >= -10) = 1` | `per g.scenario: sum(g.gain * x) by (g.scenario) >= -10` |
| `probability(...)` below 1 | by hand: a yes/no decision per scenario ([README.md](README.md) §2) |
| `expected(lowest n percent: ...)` | by hand: a threshold and a number per scenario |

Each of the four runs in DeciDB on the example of the README, and matches an enumeration of every portfolio within the
budget. They give a reference to test the new constructs against.

## 3. `EXPLAIN`

The plan gains a scenario join, and some columns hold one value per scenario. The number of scenarios decides how large
the problem is, but `EXPLAIN` does not read the data and cannot know it.

`EXPLAIN` shows the join and which columns are uncertain, which their type already says. `EXPLAIN ANALYZE` runs the
query, so it adds the count:

```
SCENARIO JOIN
  Source: gains
  Match: id = id
  Across: scenario
  Uncertain: gain
  Scenarios: 3          -- EXPLAIN ANALYZE only
```

`EXPLAIN` also prints what a clause is rewritten into ([explain.md](../language/explain.md)). A scenario reducer needs
one line there that says what it becomes, and not one line per scenario.

## 4. `DIAGNOSE`

When a query has no solution, `DIAGNOSE` solves a relaxed version and reports the smallest edit that fixes it. A chance
constraint has two numbers that can be edited, the limit and the probability, and several edits can fix it. On the
README's data, `probability(sum(g.gain * x) >= 50) >= 0.95` is fixed by any of these:

| Limit | Probability |
|---|---|
| 50 → 5 | 0.95 |
| 50 → 10 | 0.95 → 2/3 |
| 50 | 0.95 → 1/3 |

Keep the method. Let both numbers move in one run, and report the edited constraint as a whole.

**The choice to make is the weight between the two.** `DIAGNOSE` already compares edits in different units by scaling
each one by the size of its constraint's coefficients. A probability has no such coefficients, so it needs a scale of
its own, and that scale decides which edit is the smallest. `expected` has one number to edit and works as today.

## 5. `VERIFY`

`VERIFY` recomputes each constraint for the answer found ([language.md](language.md) §6). It is worth having only if it
shares no code path with the solve; otherwise a mistake in the solve also hides in the check. This is translation
validation (Pnueli et al.): each result is checked against its source, instead of proving the translation correct.

The verdict allows the tolerance the solver was given. DeciDB has no general tolerance setting, so the margin is read
from the solver.

## 6. `sample`

`sample` ([language.md](language.md) §3.3) can cover any density in one way: divide the range into small steps, add up
the density from left to right, and pick the value where a random share of the total is reached. A prototype in SQL with
1000 steps matched the known averages, spreads and 5% cutoffs of normal, exponential, triangular and two-peak densities.

- **The draws need a generator.** They must be the same on every run and with any number of threads, and independent
  between rows and calls. DuckDB supplies neither: `random()` depends on the thread count, and the draws of `hash(...)`
  are not independent.
- **Finding the range is the weak point.** With no `low` and `high`, a search has to find where the density lies. In a
  prototype, two narrow peaks far apart (0 and 50,000) returned only one of them, with no error.

## 7. To check before building

- **Grammar.** `SCENARIO` as a keyword only before `JOIN`, and `ACROSS` only after a scenario join's match, are not
  tried in the parser.
- **External sources.** Parquet and CSV files read in this build. Not tried: Postgres, MySQL and SQLite through DuckDB's
  extensions, files over HTTP or S3, and Python DataFrames by name. Whether DuckDB's published extensions load in DeciDB
  is not known.
- **Models that produce scenarios on request.** Such a model is a table function; how a user registers one is open.
