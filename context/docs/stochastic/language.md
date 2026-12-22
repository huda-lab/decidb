# Stochastic DECIDE: the language

The proposed syntax for DECIDE over uncertain data, and its rules. Nothing here is built. The problem it solves and the
running example (`stocks`, `gains`, three scenarios) are in [README.md](README.md); what it means for DeciDB is in
[system.md](system.md).

## 1. Principles

1. **The query describes the result, not the method.** A constraint or an objective never names a scenario.
2. **The query names its scenarios.** They are not declared in the schema, so the same query runs on another scenario
   set by changing one name.
3. **Folding scenarios is a reducer**, as folding rows is ([guide.md](../language/guide.md) §5).
4. **Matching stays in `FROM`.** A join matches rows to their scenarios, with `USING` and `ON` as SQL has them.
5. **Uncertainty is a type.** The rules of uncertain data are that type's rules, not a list of cases.
6. **Constraints keep their form**, `[when c] [per K]: C`.

## 2. The query

```sql
SELECT s.name, x
FROM stocks s
SCENARIO JOIN gains  g USING (id) ACROSS scenario
SCENARIO JOIN stress t USING (id) ACROSS scenario                        -- a second set, of extreme scenarios
DECIDE per s: x(INT)
SUCH THAT per (): sum(s.price * x) <= 1000                               -- budget
      AND per (): probability(sum(g.gain * x) >= -10) >= 0.95            -- chance constraint
      AND per (): expected(lowest 5 percent: sum(g.gain * x)) >= -25     -- CVaR limit
      AND per (): probability(sum(t.gain * x) >= -50) = 1                -- every stress scenario
MAXIMIZE expected(sum(g.gain * x))
```

The result has one row per stock. A query may have several scenario joins; a reducer picks its scenarios by the alias
it reads.

## 3. Scenarios

### 3.1 `SCENARIO JOIN`

`SCENARIO JOIN source [alias] (USING (key) | ON condition) [ACROSS scenario_key]`

A scenario table has one of two shapes, and both give the same result:

| | Long | List |
|---|---|---|
| Rows | one per stock and scenario: `(1, 1, −4)`, `(1, 2, 10)`, `(1, 3, −2)` | one per stock: `(1, [−4, 10, −2])` |
| Join | `SCENARIO JOIN gains g USING (id) ACROSS scenario` | `SCENARIO JOIN gains g USING (id)` |
| The scenario is | the value of the `ACROSS` column | the position in the list |
| Uncertain columns | all but the scenario key and the matched columns | the list columns |

- **`ACROSS`** names the column, or columns, that tell the scenarios apart: `ACROSS (run_id, path_id)`.
- **The scenario key cannot be read.** `g.scenario` is an error, since a row stands for every scenario. `SELECT *`
  leaves it out.
- **Scenarios can be coarser than the data.** One gain per sector is `USING (sector)`; one interest rate for all stocks
  is `ON true`. The result is still one row per stock.
- **Within a source, a scenario is shared.** The values of two rows or two columns in one scenario occurred together,
  which is how correlation is carried. Scenarios of different sources are unrelated.
- **Every scenario counts equally**, and the source sets how many there are. Reading fewer is a `WHERE` in the source,
  or a slice of the list (`gain[1:100]`).
- **A list column of the data table itself** goes through a scenario join too (`stocks` joined to itself).

**Every row needs exactly one value in every scenario.** These are errors:

- a missing row, or lists of different lengths;
- two rows for one stock and scenario, or two lists for one stock;
- a NULL in an uncertain column the query reads. A user who means zero writes it in the source (`coalesce(gain, 0)`);
- a source with no scenarios;
- a long source without `ACROSS`.

Only the rows `WHERE` keeps are checked, so a stock with incomplete scenarios can be filtered out. Source rows that
match no stock are ignored. There is no outer form.

**Keywords.** `SCENARIO` is a keyword only directly before `JOIN`, and `ACROSS` only after the match of a scenario join,
so a table can have a column named `scenario`. One existing form changes: in `FROM a scenario JOIN b`, the alias
`scenario` has to be quoted.

### 3.2 Sources

The source is anything that can stand in `FROM`. A subquery turns any other structure into one of the two shapes, so no
kind of source has syntax of its own.

| The user has | Source |
|---|---|
| A long table | `gains g USING (id) ACROSS scenario` |
| A list table | `gains g USING (id)` |
| One column per scenario | `(SELECT id, [s1, s2, s3] AS gain FROM wide) g USING (id)` |
| One column per stock | `(UNPIVOT wide ON COLUMNS(* EXCLUDE day) INTO NAME name VALUE gain) g USING (name) ACROSS day` |
| Past prices, each past day a scenario | `(SELECT id, day, price - lag(price) OVER (...) AS gain FROM prices ...) g USING (id) ACROSS day` |
| Two tables that share their scenarios | `(SELECT id, scenario, gain, units FROM gains JOIN demand USING (id, scenario)) g USING (id) ACROSS scenario` |
| A distribution (§3.3) | `(SELECT id, sample(x -> pdf, 1000) AS gain FROM stocks) g USING (id)` |
| A file | `'gains.parquet' g USING (id) ACROSS scenario` |
| A model that makes scenarios on request | `risk_model(...) g USING (id) ACROSS scenario`, a table function |

### 3.3 `sample`: scenarios from a distribution

`sample(x -> pdf, count [, low, high])` returns `count` values as a list.

```sql
SCENARIO JOIN (
    SELECT id, sample(x -> exp(-0.5 * ((x - mean) / spread)^2), 1000) AS gain    -- a normal distribution
    FROM stocks
) g USING (id)
```

- **`x -> pdf`** is the probability density, a formula in `x` that can read the columns of the row. Another
  distribution is another formula, so none has syntax of its own. The area need not be 1: `sample` scales it.
- **`low, high`** are the smallest and largest value allowed. By default there is no limit. They are for values with a
  hard limit, such as a waiting time (`sample(x -> exp(-x / 3), 1000, 0, 100)`), and for densities that are hard to
  find, such as narrow peaks far apart. A density with no finite area, or none that can be found, is an error.
- **`sample` runs once per row**, so each stock has its own distribution and its own draws. The same query over the same
  data repeats them.
- **Stocks that move together** share a draw by a join: sample once per sector in a subquery, join it to the stocks, and
  add the two columns in the query (`g.sector_move + g.own_move`).

## 4. The `UNCERTAIN` type

A column read through a scenario join has one value per scenario. Over a `DOUBLE` column its type is
`UNCERTAIN(DOUBLE)`. For x = (2, 1, 3):

| Expression | Type | Value |
|---|---|---|
| `s.price`, for MSFT | `DOUBLE` | 140 |
| `g.gain`, for MSFT | `UNCERTAIN(DOUBLE)` | −4, 10, −2 |
| `sum(g.gain * x)` | `UNCERTAIN(DOUBLE)` | −0.5, 23, −16.5 |
| `sum(g.gain * x) >= -10` | `UNCERTAIN(BOOLEAN)` | true, true, false |
| `expected(sum(g.gain * x))` | `DOUBLE` | 2 |

Every rule follows from the type:

- **An expression that reads an uncertain value is uncertain**, and is computed within each scenario. This covers
  arithmetic, functions, `CASE` and SQL's aggregates.
- **A position that needs a plain value refuses it:** a constraint, the objective, `WHERE`, `GROUP BY`, `ORDER BY`, a
  join condition, and `when`, `per` and `by`.
- **Only `expected` and `probability` make it plain.** The first takes an uncertain number, the second an uncertain
  boolean.
- **Two scenario joins do not mix.** `g.gain - t.gain` is an error, since nothing says which scenario of one goes with
  which of the other. A user joins the two tables on the scenario in a subquery and uses that as one source. Within one
  source, a product of two uncertain values is allowed.
- **It exists only inside a query.** It cannot be stored or exported.

**In `SELECT`:**

| Written | Gives |
|---|---|
| `g.gain` | a placeholder, `<uncertain: 100 scenarios>`, so that `SELECT *` runs |
| `expected(g.gain)` | a plain value per stock, also allowed in `WHERE` and `when` |
| `expected(sum(g.gain * x))` | the expected gain of the answer, on the scenarios it was solved with |

A scenario join, the type and the reducers also work in an ordinary `SELECT` with no `DECIDE`.

## 5. The scenario reducers

```
expected([lowest n percent: | highest n percent:] e)
probability(c)
```

Each folds the scenarios into one number, and stands wherever a reducer may.

### 5.1 `expected`

The average of `e` over the scenarios. The part before the colon selects scenarios, as `when` selects rows:
`expected(lowest 5 percent: e)` averages the 5% of scenarios where `e` is lowest (CVaR). The bad end of a gain is
`lowest`; the bad end of a cost is `highest`.

- **The default is `lowest 100 percent`**, every scenario. `highest 100 percent` means the same. The share is above 0
  and at most 100.
- **It is the average of the tail, not the cutoff where the tail begins.** A probability counts failures and ignores
  their size. Two portfolios can both lose more than 10 in 5 of 100 scenarios, one by a little (−11, −11, −12, −12, −14:
  the tail is −12) and one by a lot (−11, −50, −200, −400, −900: the tail is −312.2).
- **A share that is not a whole number of scenarios** counts the one at its edge in part. Over 30 scenarios, 5 percent
  is 1.5: with −20 and −10 the lowest, the result is (−20 + 0.5 × −10) / 1.5 = −16.7. A share under one scenario gives
  the single lowest.
- **The extreme scenario has no reducer.** A bound on it is `probability(c) = 1`. As an objective it is a tail under one
  scenario.

### 5.2 `probability`

The share of scenarios where `c` holds, a number from 0 to 1.

```sql
per (): probability(sum(g.gain * x) >= -10) >= 0.95     -- chance constraint
per (): probability(sum(g.gain * x) < -10) <= 0.05      -- the same, as a cap on the bad event
per (): probability(sum(g.gain * x) >= -10) = 1         -- hard constraint: every scenario
MAXIMIZE probability(sum(g.gain * x) >= 0)              -- the best chance of no loss
```

**Which comparisons can stand inside**, when the values can be fractional:

| | `>= p`, `= 1`, `MAXIMIZE` | `<= p`, `MINIMIZE` |
|---|---|---|
| `c` written with `>=` or `<=` | accepted | an error |
| `c` written with `<` or `>` | an error | accepted |

The reason is that a solver has no strict comparison. The right column needs `c` to fail in some scenarios, and
`total >= -10` fails only where `total < -10`. The solver would stop exactly at −10, and the constraint would be broken
with no warning. Over whole numbers, judged by declared type ([guide.md](../language/guide.md) §3), every form is
accepted. A probability that is only computed, over data alone or in `SELECT`, is not restricted.

**`= p` below 1** is an error over fractional values. Over whole numbers, `p` times the scenario count must be a whole
number; 0.95 of 30 scenarios is an error before the solve.

### 5.3 `when`, `per` and `by`

They keep their meaning: they work on rows. By the time a scenario reducer runs, the rows are already added up, so they
belong to the row reducer inside it, or in front of the constraint.

| Written | |
|---|---|
| `expected(sum(when s.price < 200: g.gain * x))` | allowed: the average gain of the cheaper stocks |
| `per s.sector: probability(sum(g.gain * x) by (s.sector) >= -10) >= 0.9` | allowed: one chance constraint per sector |
| `per (): expected(g.gain * x) >= 5` | allowed: with no `sum`, one constraint per stock ([guide.md](../language/guide.md) §7.1) |
| `expected(when s.price < 200: sum(g.gain * x))` | an error: the `when` belongs inside `sum` |
| `expected(sum(g.gain * x)) by (s.sector)` | an error: the `by` belongs after `sum` |
| `expected(sum(when g.gain > 0: x))` | an error: an uncertain `when` ([advanced_features.md](advanced_features.md) §6) |

Under a `per` whose class holds rows with different values, two rows are the same variant
([guide.md](../language/guide.md) §7.1) where they agree in every scenario.

### 5.4 Nesting

A scenario reducer and a row reducer nest in either order, and the order says what is folded first. For x = (2, 1, 3),
where 5 percent of three scenarios is the single lowest:

| Written | Folds | Value |
|---|---|---|
| `expected(lowest 5 percent: sum(g.gain * x))` | the total per scenario, then the lowest total | −16.5 |
| `sum(expected(lowest 5 percent: g.gain) * x)` | the lowest gain per stock, then the total | −20.5 |

The first keeps each scenario together. The second mixes them, as if every stock had its worst scenario at once.

To the row reducers around it, a scenario reducer is a function of one value, as `abs` is, so the rules of nested
reducers ([guide.md](../language/guide.md) §5.5) apply unchanged. Scenario reducers also nest in each other:
`probability(sum(g.gain * x) >= expected(sum(g.gain * x)) - 5) >= 0.9` keeps the gain within 5 of its average.

## 6. `VERIFY`

`VERIFY [alias ON source [, ...]] <query>`

Solves the query, computes each constraint again for the answer found, and returns one row per constraint (per class
under `per`).

```sql
VERIFY g ON gains_holdout
SELECT s.name, x
FROM stocks s
SCENARIO JOIN gains g USING (id) ACROSS scenario
DECIDE per s: x(INT)
SUCH THAT per (): probability(sum(g.gain * x) >= -10) >= 0.95
MAXIMIZE expected(sum(g.gain * x))
```

| Constraint | On `gains` | On `gains_holdout` | Bound | Gap | Verdict |
|---|---|---|---|---|---|
| `probability(...)` | 0.96 | 0.93 | >= 0.95 | −0.02 | not met |

- **With a source**, it computes the constraints on those scenarios in place of the join `g`, and answers *were the
  scenarios enough?* The source has the same columns, and reuses the join's match and `ACROSS`.
- **With no source**, it computes them on the scenarios the solve read, and answers *did the solve keep the query?* This
  also works for a query with no scenarios.
- **Holding scenarios back is plain SQL:** two views over one table, or a later period (backtesting).
- **The verdict allows the solver's tolerance**, so 1000.0000003 meets `<= 1000`. The gap is always shown.
- **It checks that the answer obeys the query, not that it is optimal**, and it runs only when asked. `DIAGNOSE`
  explains a query that failed; `VERIFY` checks one that succeeded.

## 7. Classes of problem

| Class | Written as |
|---|---|
| Average outcome | `expected(e)` |
| Chance constraint (Value-at-Risk) | `probability(c) >= p` |
| Hard constraint | `probability(c) = 1` |
| Best chance of reaching a target | `MAXIMIZE probability(c)` |
| Tail risk (CVaR) | `expected(lowest n percent: e)` |
| Worst case | `probability(c) = 1`; as an objective, a tail under one scenario |
| Recourse, soft constraints at a price, multi-stage, joint chance constraints, variance, weighted scenarios | set aside: [advanced_features.md](advanced_features.md) |

Out of reach of any scenario table: decisions that change the probabilities, and distrust of the distribution itself.

## 8. Alternatives considered

| Alternative | Why not |
|---|---|
| **Bringing scenarios in** | |
| The scenario key in the query (`per g.scenario: ...`, `/ 3`) | states the method, and a chance constraint has no direct form |
| An ordinary `JOIN` | multiplies the result by the scenarios |
| Uncertainty declared in the schema | scenario sets are swapped per query |
| A separate `UNCERTAIN ... FROM` clause, or the source named at each use | a join is where SQL matches rows, and an alias already names the source |
| `per scenario`, `BY scenario` on the join | `per` and `by` already mean something else |
| Assuming a column named `scenario` | SQL rarely gives meaning to a column's name |
| Only the long shape | a list would be unnested, then folded back |
| Syntax per kind of source or per distribution | a list of cases that grows |
| A key argument on `sample`, for shared draws | a join shares a draw already, and two columns given one key would move together by accident |
| A setting for the scenario count | the same query would answer differently in another session |
| **Reducers** | |
| Prefix keywords (`EXPECTED e`) | their reach and mixing need rules that reducers already have |
| `c WITH PROBABILITY >= p`, the paper's spelling | not a value, so `<=`, `= 1`, nesting and objectives each need a rule |
| `lowest(e)`, `highest(e)`, `ALWAYS` | a second spelling of `probability(c) = 1`, and the lowest of a sampled set keeps getting lower as scenarios are added |
| `lowest(5 percent: e)`, with the average implied | reads as the cutoff as easily as the average |
| `worst n percent`; `top`, `upper`, `max` | needs a rule for which direction is bad; the others have other meanings in SQL |
| Rounding a tail to whole scenarios | the result jumps when a scenario is added |
| One notation for both shares | a probability is a number that is compared, and a tail is a slice of the scenarios |
| Reading a strict comparison over fractional values as `<=` | the answer breaks the constraint with no warning |
| **Uncertain values** | |
| A list of rules for where they may stand | one type rule covers them |
| Skipping a NULL, as `sum` does | counts an unknown gain as zero |
| Refusing a product of two uncertain values | within one scenario it is a number |
| An error for a bare uncertain column in `SELECT` | `SELECT *` would fail |
| **`VERIFY`** | |
| A built-in split (`HOLDOUT 20 PERCENT`) | needs a seed, hides which scenarios were read, and cannot use a later period |
