# Stochastic DECIDE: first-version design

The decisions for the first version of DECIDE over uncertain data, Stages 1–4 of [plan.md](plan.md), each with its
reasoning; §2 also covers Stage 5's generator. The concepts (scenario, chance constraint, SAA, optimizer's curse) are
in [README.md](README.md), industry practice in [practice.md](practice.md), and the tasks in [todo.md](todo.md).
Nothing here is built. The deck has no stochastic syntax, so every piece of syntax below is a proposal.

## 1. DeciDB's setting differs from the paper's

The paper solves package queries: each decision is how many copies of a row to select. DeciDB generalizes this to
`BOOL`, `INT` and `REAL` decisions, scoped with `per`, `when` and `by`. SAA carries over unchanged in principle: a
decision is still fixed before the uncertainty resolves and shared by every scenario, and only coefficients vary by
scenario. Four things the paper relies on do not carry over:

1. **Chance constraints multiply.** In a package query a chance constraint is one condition on the whole package. In
   DeciDB `per` generates one per class, and each needs M indicators. `per row` over 50,000 rows with M = 100 is
   5,000,000 binary variables. Scoped chance constraints are where model size grows first.
2. **Checking a decision is no longer cheap.** The paper validates on 10⁶ scenarios cheaply because a package holds
   few rows, and only those rows need generated values. A `REAL` allocation is often nonzero on most rows, so a check
   costs about rows × check scenarios: 50,000 × 10⁶ = 5 × 10¹⁰ values.
3. **Unbounded `REAL` decisions complicate HiGHS.** An indicator needs either native support (Gurobi) or a big-M
   bound on each scenario's sum (HiGHS); see §4.
4. **Random values have more places to appear.** Tuple terms, `when` conditions, `per` and `by` keys, and quadratic
   terms; §3 says which are allowed.

## 2. Representing a random column — open

DuckDB has no random-variable type. It has `random()` (uniform) and `setseed()`, whose seed is shared by the whole
session, so a column computed with `random()` gives neither repeatable scenarios nor the same values when threads read
rows in a different order.

The generator must provide three things:

- **Repeatable scenarios.** Scenario j has the same values every time it is generated, under any thread order.
- **Any scenario on demand.** `VERIFY` (§7) needs scenarios the model never saw, in numbers too large to store.
- **Correlation.** Rows that depend on one underlying quantity must share its draw within a scenario.

The standard pattern that gives all three is a **counter-based random number generator** (Random123, Philox): a draw
is a hash of (seed, scenario number, key), mapped to the distribution. It is stateless, so any value can be computed
alone, in parallel and in any order. Rows whose keys are equal share a draw, which is how correlation is expressed.

Two ways to define a random column:

| | Declared distribution with a sharing key | User-supplied scenario table |
|---|---|---|
| The user writes | a distribution, its parameters and the key its draw is shared on | a table of (row, scenario, value) made by their own model |
| Scenarios available | any number, generated on demand | exactly the stored ones |
| Correlation | through the sharing key | whatever the stored scenarios carry |
| Distributions covered | the ones DeciDB provides | any, including simulation and ML outputs |
| `VERIFY` | fresh scenarios on demand | only a held-out part of the stored table |
| Solve path | exact cone form for a Gaussian; SAA otherwise | SAA |

**Recommendation: both sources, scenario tables first.** In finance, energy and current supply-chain tools the
scenarios are the output of a specialist's model (a risk engine, an inflow model, a probabilistic forecast) and
already sit in tables ([practice.md](practice.md) §5). Declared distributions serve analysts with no such model, as
in Excel's Analytic Solver. The reason for two sources is that they take different solve paths:

- **A scenario table** is solved by SAA (§4).
- **A declared Gaussian** has an exact deterministic form. For jointly normal values and p ≥ 0.5, `Σ ξᵢxᵢ <= v WITH
  PROBABILITY >= p` holds exactly when mean + Φ⁻¹(p)·(standard deviation of the sum) ≤ v, a second-order cone
  constraint: no sampling, no binaries. A cone constraint needs Gurobi; HiGHS refuses it, as it refuses a quadratic
  limit today.

The cost of scenario tables is checking: a stored table offers `VERIFY` only a held-out part of itself, while
declared distributions give unlimited fresh scenarios.

## 3. Syntax: `EXPECTED` and `WITH PROBABILITY`

```sql
SELECT ...
DECIDE x(INT)
FROM investments
SUCH THAT SUM(price * x) <= 1000
      AND SUM(gain * x) >= -10 WITH PROBABILITY >= 0.95
MAXIMIZE EXPECTED SUM(gain * x)
```

- **`EXPECTED e`** reduces a random expression to its mean. It is allowed in the objective and on either side of a
  constraint.
- **`c WITH PROBABILITY >= p`** turns an inner constraint `c` into a chance constraint, with `0 <= p <= 1`. A scope in
  front applies as usual: `per depot: SUM(stock * x) >= demand WITH PROBABILITY >= 0.9` is one chance constraint per
  depot.

Where a random value may appear:

| Position | First version | Reason |
|---|---|---|
| Inside `EXPECTED`, linear in random values | allowed | the expectation is the sum of the means |
| Inside a chance constraint's inner constraint, linear in random values | allowed | evaluated per scenario |
| Random value × decision, or × a square of a decision | allowed | still linear in the random value |
| Bare in a constraint or objective (no `EXPECTED`, no `WITH PROBABILITY`) | refused | a distribution has no single truth value or optimum |
| Product of two random values | refused | the expectation of a product is not the product of expectations |
| `=` as a chance constraint's inner comparison | refused | a continuous sum equals a value with probability 0; Analytic Solver and GAMS refuse it too |
| `WHERE`, `when`, `per` or `by` key | refused | the rows kept or grouped would differ per scenario |
| Plain `SELECT` output | open (§9) | a distribution has no single value to print |

## 4. The model

The model is SAA over M scenarios, built once per query:

- **Expectations** become ordinary coefficients: each random value is replaced by its mean (§9 asks whether the mean
  is exact or estimated).
- **Each chance constraint** becomes M copies of its inner constraint, copy j reading scenario j's values, all reading
  the same decisions. Copy j gets an indicator `yⱼ`, and `Σ yⱼ ≥ ⌈p·M⌉` is added. Under `per`, this happens once per
  class.
- **Gurobi** links `yⱼ` to its copy with a native indicator constraint. **HiGHS** has none and needs the big-M form,
  which needs finite bounds on each copy's sum; the automatic M that `norm(e, 0)` fills after implied-bound
  propagation (`DecideTightPerRowBigM`, [functions.md](../language/functions.md)) is the machinery to reuse. Where
  no bound exists, HiGHS refuses the model, as it refuses other classes it cannot solve.

Coefficient evaluation gains an axis: today every coefficient is evaluated once in stage 08's `Finalize`; a chance
constraint's coefficients are evaluated once per scenario. Conceptually the scenario number acts like a `per` class
whose rows are generated rather than read.

## 5. Settings: the scenario count stays out of the syntax

| Setting | Role | Default |
|---|---|---|
| `decide_scenarios` | M, the number of scenarios in the model | 100 |
| `decide_seed` | the seed of every generated scenario | fixed, so a query repeats its answer |
| `decide_verify_scenarios` | fresh scenarios `VERIFY` checks against (§7) | open (§9) |

The test for setting versus syntax is whether a number changes what the query means or how precisely it is answered.
`WITH PROBABILITY >= 0.95` is the meaning; M is the precision of the estimate. DeciDB already keeps precision knobs in
settings (`decide_mip_gap`, `decide_l0_tolerance`), and DuckDB does the same (`threads`, `memory_limit`). A setting
also survives a change of algorithm: when an approximation algorithm arrives, its knobs replace M without editing any
stored query.

M is fixed: the first version does not grow M after a failed check, so it is one SAA solve, not the paper's iterating
Naïve algorithm. The loop is a later layer over the same solve.

## 6. What `WITH PROBABILITY >= p` means

**A chance constraint holds in at least ⌈p·M⌉ of the `decide_scenarios` sampled scenarios.** The answer is exact for
that statement. Whether the sample represents the true distribution is a separate question, answered on request by
`VERIFY` (§7). No check runs by default.

M alone does not set how far the answer is from the truth. The gap between the sampled and the true probability
depends on the query: the more freedom the decisions have, the more the solver exploits favorable scenarios. A
priori bounds are far too large to use (the paper: 690,000 scenarios for 50,000 rows), so the honest contract is the
sampled one above plus an opt-in check.

Checking by default is rejected for two reasons. It is expensive for allocations (§1.2). And DeciDB already keeps
optional analysis off the default path: an unprefixed query never pays for diagnostic work
([diagnose.md](../language/diagnose.md)).

## 7. The `VERIFY` prefix

`VERIFY <query>` solves the query and checks the answer against the query **as written, independently of the model
built to solve it**. It returns a relation, one row per constraint (per class under `per`).

| | Deterministic query | Stochastic query |
|---|---|---|
| Evaluates | each constraint, on the stored data | each chance constraint, on scenarios the model never saw: a held-out part or a second table; fresh generated ones from Stage 5 |
| Reports | the constraint's value against its bound | the rate over the model's scenarios against the rate over fresh ones |
| Answers | did the solver and DeciDB's translation keep the query? | were M scenarios enough? |

**Independence is the requirement.** The check is a translation validation (Pnueli et al.): instead of proving the
translation correct, each output is checked against its source. It is worth having only if it shares no code path with
what it checks. A stochastic check uses scenarios the model never saw, from a separate seed stream. A deterministic
check evaluates the constraints as ordinary SQL over the answer rows, with the decision values as columns, not through
the coefficient extraction that built the model. What it catches:

- **Solver tolerance.** The solver works in doubles: `SUM(cost) <= 1000` can return 1000.0000003, and an integer can
  return 2.9999999 ([guide.md](../language/guide.md) §10: a direct answer is exact, the solver's carries its
  tolerance).
- **Translation defects.** The canonicalizer, the optimizer's rewrites and direct solve stand between the SQL and the
  answer. A defect in any of them gives an answer that is optimal for the wrong model.

**`VERIFY` is not `DIAGNOSE`.** `DIAGNOSE` explains a query that failed and proposes the edit; for a feasible query it
returns one row saying so. `VERIFY` examines an answer that succeeded. The two answer different questions and have
different output.

**Limits.** `VERIFY` checks that the answer obeys the query, not that it is optimal; optimality would need another
solve, and the solve already reports its own status. A deterministic check needs a rule for differences at the scale
of solver tolerance, or every equality reports a violation of 1e-7 (§9).

Once built, `VERIFY` belongs in `../language/` beside `diagnose.md`, because it applies to deterministic queries too.

## 8. Not in the first version

| Left out | What it is | Stage |
|---|---|---|
| Declared distributions, the exact Gaussian cone | a distribution on a column instead of a scenario table (§2) | 5 |
| Growing M after a failed check | the paper's Naïve loop; a layer over the fixed-M solve | 6 |
| Approximation algorithms | SummarySearch and later work; the follow-up paper *Stochastic SketchRefine* is in the reading list | 6 |
| Recourse | decisions taken after part of the uncertainty resolves (multi-stage stochastic programming) | 7 |
| Joint chance constraints | several inner constraints holding together with one probability | 7 |
| Random values in `WHERE`, `when` and keys | the row set would differ per scenario (§3) | 7 |

## 9. Open questions

1. **Representation** (§2): scenario tables, declared distributions, or both (recommended, scenario tables first).
   Which distributions to provide first.
2. **The mean in `EXPECTED`**: exact from a declared distribution's parameters, or the average over the M scenarios.
   The average keeps the objective consistent with the sampled constraints; the exact mean removes sampling noise.
3. **Size of scoped chance constraints** (§1.1): whether `per row` chance constraints are allowed in the first version.
4. **A random column in plain `SELECT` output**: the mean, the value in one scenario, or a refusal.
5. **`VERIFY`'s deterministic tolerance** (§7) and the default of `decide_verify_scenarios`, which trades the check's
   precision against rows × scenarios of evaluation.
6. **Naming**: the HiGHS backend is already called `DeterministicNaive` (`src/decidb/naive/`), after the paper's term.
   A stochastic "Naïve" beside it would confuse; the stochastic path needs another name, or the backend a rename.
7. **CVaR / expected shortfall**: the average loss over the worst (1 − p) share of scenarios. It is what finance
   optimizes and regulators require ([practice.md](practice.md) §1), and over scenarios it is a linear program (one
   variable, plus one continuous variable per scenario), with none of the binaries a chance constraint adds.
   Recommended at the same priority as `WITH PROBABILITY`; its syntax is open.
