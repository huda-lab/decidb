# Stochastic DECIDE: the proposed language

The proposed syntax for DECIDE over uncertain data and the classes of problem it expresses. Nothing here is built, and
the deck has no stochastic syntax, so every piece of syntax is a proposal. How it is implemented is not decided. The
concepts (scenario, chance constraint, optimizer's curse) are in [README.md](README.md); the practice it serves is in
[practice.md](practice.md). Recourse, multi-stage problems, joint chance constraints, variance and scenario weights
are set aside in [advanced_features.md](advanced_features.md).

## 1. Principles

1. **The query describes the result, not the method.** Scenarios are how the problem is solved; a constraint or an
   objective never names one.
2. **The scenario source is declared in every query**, not in the schema. The same query runs against another scenario
   set by changing one name.
3. **A fold over scenarios is a reducer.** DECIDE writes everything that turns many values into one as a reducer with
   its scope inside the parentheses ([guide.md](../language/guide.md) §5). The average over scenarios, the extreme
   scenario and the share of scenarios where a condition holds take the same form.
4. **Matching stays in `FROM`.** Rows are matched to their scenarios by a join, with `USING` and `ON` as SQL has them.
5. **Uncertainty is a type.** An uncertain value has an uncertain type, and the rules of uncertain data are that
   type's rules, not a list of cases.
6. **Constraints keep their scopes.** A constraint over uncertain data is `[when c] [per K]: C`, as any other.

## 2. The syntax

```sql
SELECT s.name, x
FROM stocks s
SCENARIO JOIN forecast f USING (id) per scenario
SCENARIO JOIN stress   t USING (id) per scenario
DECIDE x(INT)
SUCH THAT per (): sum(s.price * x) <= 1000
      AND per (): probability(sum(f.gain * x) >= -10) >= 0.95
      AND per (): expected(lowest 5 percent: sum(f.gain * x)) >= -25
      AND per (): lowest(sum(t.gain * x)) >= -50
MAXIMIZE expected(sum(f.gain * x))
```

The result has one row per row of the ordinary `FROM` relations; a scenario join never multiplies it.

The extension is one join and four reducers:

| Construct | Gives |
|---|---|
| `SCENARIO JOIN` | the uncertain values of the query |
| `expected(e)` | the average of `e` over the scenarios |
| `lowest(e)`, `highest(e)` | `e` in the scenario where it is lowest, or highest |
| `probability(c)` | the share of scenarios where the condition `c` holds |

### 2.1 `SCENARIO JOIN`: bringing scenarios in

`SCENARIO JOIN source [alias] (USING (key) | ON condition) per scenario_key`

- `source` is a scenario table (§3): a table, a view, a subquery or a table function.
- `USING` or `ON` matches the source's rows to the query's rows, with its ordinary meaning.
- `per` names the column, or columns, of the source that tell the scenarios apart: one scenario per distinct value
  (`per scenario`, `per run_id, path_id`). It is the `per` of the rest of the language, "one per class of this key"
  ([guide.md](../language/guide.md) §1.1), standing after the join with no colon since nothing follows it.
- Every column of the source, except its scenario key and the columns the match reads, is an **uncertain value**
  with an uncertain type (§2.2), read through the alias (`f.gain`). Columns of one source are correlated: their
  values in one scenario occurred together.

It is added syntax, in the position where DuckDB adds its own join kinds (`ASOF JOIN`, `POSITIONAL JOIN`).

**The match: for each data row and each scenario, exactly one source row.**

| Case | Result |
|---|---|
| A data row with no source row in some scenario | an error |
| Two source rows for one data row in one scenario | an error |
| Source rows that match no data row | ignored |
| Several data rows matching the same source rows | allowed |

Scenarios may be coarser than the data. With one gain per sector per scenario,
`SCENARIO JOIN sector_forecast f ON f.sector = s.sector per scenario` gives every stock of a sector the same uncertain
value. Each data row has one uncertain value, however many source rows stand behind it, which is why the result is
not multiplied. There is no outer form: a data row kept without scenarios would hold an uncertain value with no
values.

**No ordering rule.** A scenario join stands anywhere among the joins. A later join that reads an uncertain column in
its `ON` is a type error (§2.2); one that reads plain columns is unaffected.

A query may have several scenario joins. A reducer chooses its scenarios by the alias it reads, so a loss limit can be
checked against a stress set while the objective reads a forecast.

### 2.2 The uncertain type and the scenario reducers

An uncertain value has an **uncertain type**: `f.gain` over a `DOUBLE` column is an `UNCERTAIN(DOUBLE)`, one value
per scenario of its scenario table. The name follows DuckDB's types built from another type (`DECIMAL(18,2)`,
`MAP(VARCHAR, INTEGER)`), and it is what a message prints: *"cannot compare UNCERTAIN(DOUBLE) with INTEGER"*.

The type exists only inside a query and only a `SCENARIO JOIN` produces it: it is never a column type of a stored
table, so uncertain data is always tied to the scenario table the query names.

`expected`, `lowest`, `highest` and `probability` are the **scenario reducers**: each folds the scenarios into one
number, as `sum` folds rows. They are the only functions that turn an uncertain type into a plain one. `expected`,
`lowest` and `highest` take an uncertain number; `probability` takes an uncertain boolean.

The rules of uncertain data are the rules of this type:

| Rule | Why, as a type rule |
|---|---|
| An uncertain value stands inside a scenario reducer to be compared, bounded or optimized | those positions need a plain value, and only a scenario reducer gives one |
| Inside a scenario reducer an uncertain value is ordinary data: arithmetic, functions, `CASE`, aggregates | an operation over an uncertain value gives an uncertain value, computed within each scenario |
| An expression that reads a decision and an uncertain value is uncertain | `sum(f.gain * x)` is an `UNCERTAIN(DOUBLE)` |
| A comparison over an uncertain value is the argument of `probability` | `sum(f.gain * x) >= -10` is an `UNCERTAIN(BOOLEAN)` |
| One source per reducer; a product of two uncertain values needs both from the same scenario table | the type carries its scenario table, and two tables do not mix |
| Refused in a `when`, a `per`, a `by`, `WHERE`, `ORDER BY`, `GROUP BY` | those positions need a plain value: the rows kept or grouped would differ per scenario |
| Not stored: no `CREATE TABLE AS`, no export | the type exists only inside a query |

**A product of two uncertain values.** `f.price * f.volume` is taken within each scenario: scenario 2 holds the price
and the volume that occurred together, so the product is one number per scenario and the scenario count does not
change. `f.price * t.volume`, from two scenario joins, is a type error: nothing says which scenario of one goes with
which of the other, and pairing every scenario with every other (a cross join) gives combinations that never
occurred. A user with the two in separate tables joins them on the scenario in a subquery and uses the result as one
source; how they pair is theirs to state.

**In `SELECT`.** A bare uncertain column prints a placeholder, so `SELECT *` over a scenario join runs. Printing is
the one thing a bare uncertain value allows. The column's type is `UNCERTAIN(DOUBLE)` and each cell shows the
scenario count, the one fact the type name does not carry:

```
┌─────────┬───────┬────────────────────────────┐
│  name   │   x   │            gain            │
│ varchar │ int64 │     uncertain(double)      │
├─────────┼───────┼────────────────────────────┤
│ MSFT    │     3 │ <uncertain: 100 scenarios> │
│ BOND    │     5 │ <uncertain: 100 scenarios> │
└─────────┴───────┴────────────────────────────┘
```

**A scenario reducer over data alone is a plain value per row**, and stands wherever a column may:

```sql
SELECT s.name, x, expected(f.gain), lowest(f.gain), probability(f.gain < 0)
WHERE expected(f.gain) > 0                       -- only stocks that gain on average
when lowest(f.gain) > -0.5: x <= 100             -- a limit on the stocks that are never disastrous
```

`f.gain` in a `when` is refused and `expected(f.gain)` is not: the second is the same number in every scenario.

**A scenario reducer over decisions stands in `SELECT`**, as an aggregate over decisions does today
(`SELECT sum(gain * x)`, and `sum(gain * x) OVER ()` beside each row; both run, checked 2026-12-14):

```sql
SELECT expected(sum(f.gain * x))            AS expected_gain,
       probability(sum(f.gain * x) >= -10)  AS chance_within_limit,
       lowest(sum(f.gain * x))              AS worst_case
```

It reports what the solution does on the scenarios it was solved with; `VERIFY` (§5) checks it on others. After the
solve `x` is a plain number, `sum(f.gain * x)` is an uncertain value, and the reducer makes it plain. SQL's
aggregates, the `OVER ()` form included, take an uncertain value and give an uncertain one, computed within each
scenario, as arithmetic does.

Everything else follows from their being reducers:

- **Reach.** The parentheses say what is folded.
- **Scopes.** A constraint that holds one keeps its scope: `per ():` for one constraint, `per D.depotID:` for one per
  depot, none for one per row.
- **Position.** A scenario reducer stands wherever a reducer may: either side of a constraint, the objective, inside
  another reducer.
- **Nesting.** A scenario reducer and a row reducer nest in either order, and the order is the meaning (§2.6).

### 2.3 `expected(e)`: the average

The average of `e` over the scenarios.

`expected(lowest n percent: e)` and `expected(highest n percent: e)` average over only the `n`% of scenarios where `e`
is lowest or highest (in finance, CVaR or expected shortfall). The part before the colon narrows which scenarios are
read, in the position where `when` narrows the rows of `sum(when c: e)`. The share is written `5 percent`, since `%`
is SQL's remainder operator.

It is the average of that share, not the cutoff where the share begins; the cutoff is what `probability` constrains.
A probability counts failures and ignores their size. Over 100 scenarios, two portfolios both pass "lose at most 10
with probability 95%":

| | The 5 lowest scenarios | `expected(lowest 5 percent: ...)` |
|---|---|---|
| Portfolio A | −11, −11, −12, −12, −14 | −12 |
| Portfolio B | −11, −50, −200, −400, −900 | −312.2 |

`per (): expected(lowest 5 percent: sum(f.gain * x)) >= -25` keeps A and rejects B.

**A share that is not a whole number of scenarios** counts the scenario at its edge in part, as CVaR is defined. Over
30 scenarios, 5 percent is 1.5 scenarios: with −20 and −10 the two lowest, the result is (−20 + 0.5 × −10) / 1.5 =
−16.7. A share smaller than one scenario gives the lowest scenario, so `expected(lowest 1 percent: e)` over 30
scenarios is `lowest(e)`; 100 percent is `expected(e)`. The result changes a little, never by a jump, when a scenario
is added. `probability(c) = p` differs (§2.5): a condition holds in a scenario or does not, so its count is whole.

### 2.4 `lowest(e)` and `highest(e)`: the extreme scenario

The value of `e` in the scenario where it is lowest, or highest. The word states the direction: the bad end of a gain
is `lowest`, the bad end of a cost is `highest`. They range over scenarios as `min` and `max` range over rows, and
follow the same easy and hard directions ([guide.md](../language/guide.md) §5): `lowest(e) >= v` bounds every
scenario; `lowest(e) <= v` asks that some scenario reach `v`.

`min` in place of `lowest` is a type error, not a wrong answer: `min(f.gain * x)` leaves an uncertain value where a
plain one is needed (§2.2). `lowest(min(f.gain * x))` is the lowest scenario of the worst single holding.

### 2.5 `probability(c)`: how often

The share of scenarios where the condition `c` holds, a number from 0 to 1. It is compared like any number (a chance
constraint; in finance, Value-at-Risk):

```sql
per (): probability(sum(f.gain * x) >= -10) >= 0.95     -- keep the loss limit 95% of the time
per (): probability(sum(f.loss * x) >= 100) <= 0.05     -- a loss over 100 at most 5% of the time
per (): probability(sum(f.cost * x) <= 1000) = 1        -- a hard constraint: every scenario
per D.depotID: probability(sum(ship) by (D.depotID) <= f.capacity) >= 0.9     -- one per depot
MAXIMIZE probability(sum(f.gain * x) >= 0)              -- the chance of no loss, as the objective
```

- `>=`, `<=` and `=` are all accepted. `= 1` is a hard constraint, as `>= 1` also says; no separate word exists for
  it.
- `= p` below 1 is accepted, and its caveats are the user's to weigh: it forces `c` to fail in the remaining
  scenarios, and a share that holds exactly on the solved scenarios will not hold exactly on others. When `p` times
  the scenario count is not a whole number (0.95 of 30), no decision can satisfy it; the query raises an error that
  names the probability and the scenario count before any solve.
- A probability is a number from 0 to 1, and a tail is `n percent` (§2.3). The two are different things: a
  probability is a number that is compared, a tail is a slice of the scenarios.
- `c` is an uncertain boolean (§2.2): a comparison that reads an uncertain value. `probability` is to it what
  `expected` is to an uncertain number.

### 2.6 Nesting: the order is the meaning

```sql
lowest(sum(f.gain * x))        -- the worst scenario for the whole portfolio
sum(lowest(f.gain) * x)        -- every stock at its own worst, all at once
```

The first reads each scenario as a whole, so correlation counts. The second takes each row's own worst value and adds
them, as if every stock hit its low together; it is never better than the first. Both are accepted. The same holds
for a chance constraint per row (`probability(x <= f.capacity) >= 0.9`, each row within its own capacity 90% of the
time) against one over a sum.

Scenario reducers compose with each other as well:
`probability(sum(f.gain * x) >= expected(sum(f.gain * x)) - 5) >= 0.9` keeps the gain within 5 of its average 90% of
the time.

## 3. The scenario table

One row per (data row, scenario):

| id | scenario | gain |
|---|---|---|
| 1 | 1 | −0.2 |
| 1 | 2 | 0.5 |
| 2 | 1 | −0.7 |
| 2 | 2 | −0.001 |

Three origins give the same shape:

1. **Another model.** A risk engine or a demand forecast writes scenarios into the database
   ([practice.md](practice.md) §5).
2. **History, by SQL.** "Each of the last 250 trading days is one scenario" is a view over a returns table
   (historical simulation).
3. **A declared distribution.** A subquery draws the rows from a distribution's parameters (§3.1).

Rules:

- **Complete.** Every data row has exactly one value in every scenario (§2.1). A gap is an error.
- **The table carries the scenario count.** No setting limits it. Reading fewer is a `WHERE` in the source
  (`SELECT * FROM forecast WHERE scenario <= 100`), and a declared distribution writes its count (§3.1). Everything
  that affects the answer is in the query or the tables it reads.
- **Every scenario counts equally.** Weighted scenarios are set aside
  ([advanced_features.md](advanced_features.md) §5).
- **A scenario is shared within a source.** Values of two columns of one source in one scenario occurred together;
  this is how correlation is carried.
- **Sources are unrelated.** Scenario 7 of one source and scenario 7 of another are different events, which is why
  a scenario reducer reads from one source (§2.2).

### 3.1 A declared distribution is a subquery

A user with parameters and no scenario table ("each stock's gain is roughly normal, with this mean and spread")
writes the source as a subquery. It needs no syntax of its own:

```sql
SCENARIO JOIN (
    SELECT s.id, n.scenario, draw_normal(s.mean, s.spread, n.scenario, s.id) AS gain
    FROM stocks s, range(1000) n(scenario)
) f USING (id) per scenario
```

- The subquery is an ordinary scenario table: 1000 rows per stock, each with a drawn gain.
- **A draw must be repeatable**: the same value for the same scenario and key on every run and machine, so that a
  query repeats its answer and `VERIFY` reads the scenarios it is told to. `random()` is not; its seed is shared by
  the session.
- **The key carries correlation.** The last argument is what the draw depends on: the stock's id gives each stock
  its own draw, its sector makes every stock of a sector move together.

`draw_normal` does not exist yet.

### 3.2 Draw functions: for the build

DeciDB defines functions that make drawing from a standard distribution simple, `draw_normal` and its like. They need
attention when this is built, because DuckDB does not supply them (reviewed 2026-12-14, DeciDB's DuckDB v1.0.1):

- `random()` is not repeatable across thread counts, and no function samples a distribution.
- `hash(seed, scenario, key)` is repeatable but its draws are not independent, so it is not a generator.

Which distributions, and how the repeatable draw is built, are decided then.

## 4. Expressibility

A problem over uncertain data makes three independent choices:

1. **Where the randomness is:** the objective, a constraint's coefficients, a constraint's bound.
2. **When each decision is taken:** before the outcome is known, after it, or in several rounds. The core language
   covers the first; the others are in [advanced_features.md](advanced_features.md).
3. **How an uncertain outcome becomes one number:** the average, the share that holds, the average of the worst
   share, the worst case, the spread.

| Class | The user wants | Written as |
|---|---|---|
| Average outcome | the best typical result | `expected(e)` |
| Chance constraint | a limit kept most of the time | `probability(c) >= p` |
| Hard constraint | a limit kept in every scenario | `probability(c) = 1` |
| Probability objective | the best chance of reaching a target | `MAXIMIZE probability(c)` |
| Tail risk (CVaR) | bearable bad cases | `expected(lowest n percent: e)` |
| Worst case | a bearable worst scenario | `lowest(e)`, `highest(e)` |
| Soft constraint at a price | to pay for a shortfall | [advanced_features.md](advanced_features.md) §1 |
| Two-stage recourse | to decide now and adjust later | [advanced_features.md](advanced_features.md) §1 |
| Multi-stage | to decide in several rounds | [advanced_features.md](advanced_features.md) §2 |
| Joint chance constraint | several limits kept together most of the time | [advanced_features.md](advanced_features.md) §3 |
| Spread (variance) | to penalize how much the outcome swings | [advanced_features.md](advanced_features.md) §4 |
| Weighted scenarios | scenarios that are not equally likely | [advanced_features.md](advanced_features.md) §5 |

Out of reach of any scenario-table design: decisions that change the probabilities themselves, and distrust of the
distribution (optimizing against a family of distributions).

## 5. The `VERIFY` prefix

`VERIFY [alias ON source [, ...]] <query>`

`VERIFY` solves the query and checks the answer against the query **as written, independently of the model built to
solve it**. It returns a relation, one row per constraint (per class under `per`).

```sql
VERIFY f ON forecast_holdout
SELECT s.name, x
FROM stocks s
SCENARIO JOIN forecast f USING (id) per scenario
DECIDE x(INT)
SUCH THAT per (): probability(sum(f.gain * x) >= -10) >= 0.95
MAXIMIZE expected(sum(f.gain * x))
```

- **`alias ON source`** names the scenarios to check against: the query is solved as written, then each constraint
  is evaluated with `source` standing in for the scenario join `alias`. The source has the columns of the one it
  replaces and reuses that join's match and `per`. Several joins are listed: `VERIFY f ON a, t ON b`.
- **With nothing named**, each constraint is rechecked on the scenarios the solve read. For a query with no scenario
  join this is the whole check.
- **Holding scenarios back is plain SQL.** Two views split one table (`WHERE scenario <= 80` for the solve, the rest
  for the check), or the check reads a later period, which is backtesting. `VERIFY` splits nothing itself.

| | No source named | A source named |
|---|---|---|
| Evaluates | each constraint, on the data and scenarios the solve read | each constraint over uncertain values, on the named scenarios |
| Reports | the constraint's value against its bound | the value over the solve's scenarios beside the value over the named ones |
| Answers | did the solver and DeciDB's translation keep the query? | were the scenarios enough? |

A solve over scenarios is exact for those scenarios only. The solver picks the decision that looks best on them, so
the same decision can do worse on new ones (the optimizer's curse, [README.md](README.md) §5). `VERIFY` is the opt-in
check; no check runs by default. It matches backtesting, which is standard practice and mandatory in banking
([practice.md](practice.md) §1).

**Independence is the requirement.** The check is a translation validation (Pnueli et al.): each output is checked
against its source instead of proving the translation correct. It is worth having only if it shares no code path with
what it checks. It catches solver tolerance (`sum(cost) <= 1000` returning 1000.0000003) and translation defects (an
answer optimal for the wrong model).

**`VERIFY` is not `DIAGNOSE`.** `DIAGNOSE` explains a query that failed and proposes the edit. `VERIFY` examines an
answer that succeeded.

**What a row reports.** The constraint's value, its bound, the gap between them, and a verdict. The verdict allows
the solver's own tolerance: a solver works in doubles, so `sum(cost) <= 1000` can return 1000.0000003, and a gap
within the margin the solver was allowed is not a violation. A larger gap is one. The gap is always shown, so a user
can judge it. Inside `probability`, the margin applies to each scenario's comparison and the count of scenarios is
exact.

**Limit.** `VERIFY` checks that the answer obeys the query, not that it is optimal.

## 6. Alternatives considered

| Alternative | Why not |
|---|---|
| Writing the scenario key in the query (`per g.scenario: ...`, `/ M`) | states the method; this is the form the reducers stand for (§8) |
| An ordinary `JOIN` to the scenario table | multiplies the result: one row per data row per scenario |
| Declaring uncertainty in the schema (`ALTER TABLE ... SET UNCERTAIN`) | a query must name its scenarios; scenario sets are swapped per run |
| An `UNCERTAIN name FROM source USING (key)` clause beside `DECIDE` | matches rows from outside `FROM`; a join is where SQL matches |
| `ACROSS scenario`, `SCENARIO KEY scenario`, `BY scenario` | a new word, two more words, and a word that means which rows a reducer reads; `per` already means one per class of a key |
| Assuming a column named `scenario` | SQL rarely gives meaning to a column's name |
| Naming the source at each use (`... OVER gains USING (id)`) | repeats the matching in every clause; an alias already says which source |
| Prefix keywords (`EXPECTED e`, `LOWEST e`, `EXPECTED LOWEST 5 PERCENT OF e`) | not DECIDE's form: the reach of a keyword, a keyword inside a reducer and mixing keywords each needed a rule that reducers already have |
| A suffix on a constraint (`c WITH PROBABILITY >= p`, the paper's spelling) | not a value: both directions, `= 1`, nesting and use as an objective each needed a rule; `probability(c)` is a number |
| `worst(e)` | needs a rule for which direction is bad; `lowest` and `highest` state it |
| A tail with the average implied (`lowest(5 percent: e)`) | reads as the cutoff as easily as the average; `expected` around it settles it |
| Rounding a tail to whole scenarios, or an error when it is not whole | the result jumps as the scenario count changes; an average can weigh a scenario in part |
| Refusing a product of two uncertain values | the refusal came from replacing each value by its mean before solving; within a scenario a product is a number |
| An error for a bare uncertain column in `SELECT` | `SELECT *` over a scenario join would fail; a placeholder runs and shows the column is uncertain |
| A list of rules for where an uncertain value may stand | the rules are one fact, its type |
| A built-in split for `VERIFY` (`VERIFY HOLDOUT 20 PERCENT`) | needs a seed, hides which scenarios were read, and cannot check against a later period; a split is a `WHERE` |
| A rule that a scenario join follows the ordinary joins | the uncertain type already refuses a join that reads an uncertain column |
| Syntax for a declared distribution | a source is any subquery; only repeatable draw functions are missing |
| A setting for the scenario count (`decide_scenarios`) | the same query would answer differently under another session's setting; the count is visible in the source |
| Refusing a scenario reducer over decisions in `SELECT` | an aggregate over decisions already stands there; an outer query joining the result back to the scenarios is the plumbing the language hides |
| A cell placeholder naming the type (`<uncertain_int>`) | the column header already names the type; the cell shows the scenario count |
| A word for a hard constraint (`ALWAYS`) | a second spelling of `probability(c) = 1` |
| One notation for both shares (`>= 95 percent`, or `lowest 0.05:`) | a probability is 0 to 1 and a tail is a slice; each reads wrong in the other's notation |
| `top`/`bottom`, `upper`/`lower`, `max`/`min` | `TOP n PERCENT` limits rows in SQL Server; the others are existing functions |

## 7. Open questions

None in the core language. The draw functions (§3.2) are work for the build; the features set aside are in
[advanced_features.md](advanced_features.md).

## 8. Notes for later: the core form

Internals are not decided. One observation to start from: the scenario reducers are shorthand for two things DECIDE
already has, a key and reducers. With the scenario table joined in as an ordinary relation, the scenario is a key, and
each class is a scope or a reducer over it:

```sql
SELECT s.name, g.scenario, x, short
FROM stocks s JOIN gains g USING (id)
DECIDE per s: x(INT), per g.scenario: short(REAL)                        -- short: one value per scenario
SUCH THAT sum(per s: s.price * x) <= 1000
      AND per g.scenario: sum(g.gain * x) by (g.scenario) >= -0.5        -- probability(...) = 1
      AND per g.scenario: sum(g.gain * x) by (g.scenario) + short >= 0.5
      AND short >= 0
MAXIMIZE sum(g.gain * x) / 3 - sum(per g.scenario: 2 * short) / 3        -- expected, over 3 scenarios
```

`short` is a recourse decision ([advanced_features.md](advanced_features.md) §1).
`MAXIMIZE min(per g.scenario: sum(g.gain * x) by (g.scenario))` is `lowest`. The query above and the `min` form
solved in the shell on a three-stock, three-scenario table on 2026-12-09; they were not compared with the oracle. A
share of scenarios (`probability` below 1) and the average of a share (`lowest n percent:`) have no reducer today.

`VERIFY`'s verdict allows the solver's tolerance (§5). DeciDB has no general tolerance setting today
(`decide_l0_tolerance` covers one function); the size of the margin, and whether it is a setting, is an internals
decision.
