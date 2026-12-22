# Stochastic DECIDE: optimization over uncertain data

A proposed extension that lets a DECIDE query read values that are not known yet, such as tomorrow's gain on a stock.
**Nothing here is built.** The language is designed; how to build it is left open.

| Read | For |
|---|---|
| This page | the whole picture: the problem, the proposal, how such a problem is solved |
| [language.md](language.md) | the language: every construct, its rules, and the alternatives rejected |
| [system.md](system.md) | what the language means for DeciDB: what is tricky, and an approach to start from |
| [practice.md](practice.md) | how finance, energy and supply chain handle uncertain data today |
| [advanced_features.md](advanced_features.md) | features set aside: recourse, multi-stage, joint chance constraints, variance, scenario weights |

## 1. The problem

Decide how many shares `x` of each stock to buy with $1000, when the gains are not known. A **scenario** is one
possible outcome, with a gain for every stock. All scenarios are equally likely.

| Stock | Price | Gain, scenario 1 | Gain, scenario 2 | Gain, scenario 3 |
|---|---|---|---|---|
| MSFT | 140 | −4 | 10 | −2 |
| TSLA | 258 | 6 | 0 | −14 |
| BOND | 100 | 0.5 | 1 | 0.5 |
| **Total for x = (2, 1, 3)** | | **−0.5** | **23** | **−16.5** |

`x` is the same in every scenario, and the total gain is not. It has one value per scenario, so it cannot be compared
with a limit or maximized until something turns those values into one number:

| Measure | Meaning | For x = (2, 1, 3) |
|---|---|---|
| Expected value | average of all scenarios | 2 |
| Hard constraint | total ≥ −10 in every scenario | not met: scenario 3 fails |
| Chance constraint | total ≥ −10 in at least 2 of 3 scenarios | met |
| CVaR | average of the lowest scenarios, here 2 of 3 | −8.5 |

A chance constraint limits how often the bad scenarios happen. CVaR measures how bad they are.

## 2. The proposal

The data is in `stocks(id, name, price)` and `gains(id, scenario, gain)`. **Today** a chance constraint is encoded by
hand, with a yes/no decision per scenario, a large constant and a count:

```sql
SELECT s.name, g.scenario, x
FROM stocks s JOIN gains g USING (id)
DECIDE per s: x(INT), per g.scenario: ok(BOOL)
SUCH THAT per (): sum(per s: s.price * x) <= 1000
      AND per g.scenario: sum(g.gain * x) by (g.scenario) >= -10 - 100000 * (1 - ok)
      AND per (): sum(per g.scenario: ok) >= 2
MAXIMIZE sum(g.gain * x) / 3
```

**Proposed**, the same problem:

```sql
SELECT s.name, x
FROM stocks s
SCENARIO JOIN gains g USING (id) ACROSS scenario
DECIDE per s: x(INT)
SUCH THAT per (): sum(s.price * x) <= 1000
      AND per (): probability(sum(g.gain * x) >= -10) >= 2/3
MAXIMIZE expected(sum(g.gain * x))
```

| Part | Role | Rules |
|---|---|---|
| `SCENARIO JOIN ... ACROSS` | brings the scenarios in, and keeps one row per stock | [language.md](language.md) §3 |
| `sample(x -> pdf, count)` | makes scenarios from a distribution, when there is no scenario table | §3.3 |
| `UNCERTAIN(...)` | the type of a value that has one value per scenario | §4 |
| `expected(e)`, `expected(lowest 5 percent: e)` | the average, and the average of a tail (CVaR) | §5.1 |
| `probability(c)` | the share of scenarios where `c` holds | §5.2 |
| `VERIFY` | checks the answer, on other scenarios if named | §6 |

The central idea: DECIDE already folds rows with reducers such as `sum`, so scenarios are folded with reducers too.

## 3. How such a problem is solved

**Scenarios stand in for the distribution.** No formula gives the probability of an arbitrary expression over arbitrary
distributions, so the problem is solved over a finite set of scenarios. This is *sample average approximation*, the
standard method of stochastic programming. An average is taken over the scenarios, and a probability becomes a count of
them. The result is an ordinary optimization problem, which grows with the number of scenarios
([system.md](system.md) §2).

**Correlation lives inside a scenario.** The values in one scenario occurred together, so two stocks that move together
do so in every scenario. It matters: two assets that each lose 10% of the time lose together 10% of the time if they
move as one, and at least one of them loses 19% of the time if they are independent.

**The answer fits the scenarios it was solved on.** The solver picks the decision that looks best on them, and the same
decision can do worse on others. This is the *optimizer's curse*: in the paper's example, a portfolio meant to keep its
limit 95% of the time keeps it 65% of the time on fresh scenarios. `VERIFY` is the check. Checking is cheap, since it
evaluates one fixed decision, so it can use far more scenarios than the solve.

## 4. Source

The starting point is Brucato, Yadav, Abouzied, Haas and Meliou, *Stochastic Package Queries in Probabilistic
Databases*, SIGMOD 2020 ("the paper"). It generates scenarios from functions attached to a table, and repeats solve and
validation until the answer holds. Its *SummarySearch* algorithm replaces many scenarios with a few pessimistic
summaries, and is a candidate for making chance constraints faster. The proposal differs in two ways: scenarios are
ordinary data named in the query, and validation is the user's choice (`VERIFY`).
