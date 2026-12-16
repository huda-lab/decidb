# Stochastic DECIDE: optimization over uncertain data

Nothing in this folder is built. It holds the language design for letting a DECIDE query read uncertain values: what
uncertain data is, what it adds to a query, and the proposed syntax. How it is implemented is not decided. The
starting point is Brucato, Yadav, Abouzied, Haas and Meliou, *Stochastic Package Queries in Probabilistic
Databases*, SIGMOD 2020 ("the paper").

| File | Holds |
|---|---|
| [README.md](README.md) | The mental model: what uncertain data is and how a query over it is solved |
| [practice.md](practice.md) | How finance, energy and supply chain handle uncertain data today, and what follows for DeciDB |
| [language.md](language.md) | The proposed language: its syntax, the problem classes it expresses, `VERIFY`, the open questions |
| [advanced_features.md](advanced_features.md) | Features set aside for later: recourse (`AFTER`), multi-stage, joint chance constraints, variance, scenario weights, uncertain values in scopes |

## 1. A cell holds a distribution

In an ordinary table every cell holds one value. In an uncertain table some cells hold a **random variable**: the
value is unknown, but how it is spread is known ("tomorrow's gain on this stock is roughly normal around 0.1"). Prices
that are known today stay ordinary columns; future gains, noisy sensor readings and values merged from disagreeing
sources are random.

A random variable is represented by a **generator**: a function that returns one plausible value each time it is
called (the paper's *VG function*, from the Monte Carlo database MCDB). Calling every generator of a table once
produces one complete, ordinary table, a **scenario**. The literature also calls it a *possible world*; these docs use
*scenario* throughout.

| id | stock | price | gain in scenario 1 | gain in scenario 2 | gain in scenario 3 |
|---|---|---|---|---|---|
| 3 | MSFT | 140 | −0.2 | 0.5 | −0.1 |
| 6 | TSLA | 258 | −0.7 | −0.001 | 0.3 |

Three properties hold across scenarios:

- **Ordinary columns are the same in every scenario.** Only the random columns change.
- **Row identity is the same in every scenario.** Row 3 is MSFT everywhere, so "row i" means the same row in each.
- **Correlation lives inside a scenario.** Two rows that depend on the same underlying quantity (two trades of one
  stock) rise and fall together within each scenario. Correlation is not stored as a number; it follows from each
  scenario being internally consistent.

## 2. Decisions are fixed; outcomes are not

Decisions are taken once, before the uncertainty resolves ("here and now"). A decision variable holds the same value
in every scenario. What becomes uncertain is every expression that combines a decision with a random value. For the
decision "2 × row 3, 1 × row 6", `SUM(gain * x)` is −1.1 in scenario 1, 0.999 in scenario 2 and 0.1 in scenario 3.

Over certain data `SUM(gain * x)` is one number and `SUM(gain * x) >= 0` is true or false. Over uncertain data the sum
is a distribution, and the constraint holds in some scenarios and fails in others (here, two of three). A
distribution cannot be compared with 0 or maximized, so the query has to say how to reduce it to a number.

## 3. Two reductions: expectation and probability

**`expected(sum(gain * x))`** is the average outcome. Expectation is linear: the expectation of a sum is the sum of the
expectations, so `E[Σ gainᵢ·xᵢ] = Σ E[gainᵢ]·xᵢ`. Each row's mean is computed once and stored as an ordinary
coefficient, and the query becomes a deterministic one. Expectation is cheap.

**`probability(sum(gain * x) >= -10) >= 0.95`** is a **chance constraint**: in at least 95% of scenarios, the
inner constraint holds. In finance this is Value-at-Risk. It is the hard part, because probability is not linear. Two
assets that each lose 10% of the time give a combined loss 10% of the time if they move together, and 19% of the time
(at least one) if they are independent. The probability depends on the joint behavior of exactly the rows the
decision uses, which is why a scenario samples the whole table at once rather than each column alone.

A chance constraint works at two levels: inside a scenario it sums over rows, as an ordinary constraint does; across
scenarios it counts how often that sum passes.

## 4. Solving: sample average approximation

No formula gives the probability of an arbitrary linear expression over arbitrary distributions, so the problem is
approximated by sampling. **Sample average approximation (SAA)**, the standard method of stochastic programming:

1. Generate M scenarios.
2. Replace each expectation by the average over the scenarios.
3. Copy each chance constraint's inner constraint once per scenario; every copy reads the same decision variables.
4. Give copy j an indicator `yⱼ ∈ {0, 1}` that is 1 only if the copy holds, and require `Σ yⱼ ≥ ⌈p·M⌉`.

The result is an ordinary mixed-integer model, with two costs that certain data never has: its size grows with M
(rows × scenarios × chance constraints), and every chance constraint adds M binary variables even when the original
problem is linear.

## 5. The optimizer's curse

The solver picks the decision that looks best on the M scenarios it was given. With freedom to choose, it finds
decisions that look good because those particular scenarios were kind to them; the same decision often meets the
probability on far fewer fresh scenarios. This is overfitting to the sample, called the **optimizer's curse**. The
paper's example: with too few scenarios, a portfolio meant to keep its loss limit with probability 95% can keep it
with probability 65%.

The paper's remedy separates two phases, like training and test data in machine learning. **Optimization** uses few
scenarios, because solving is expensive. **Validation** checks the chosen decision on many fresh scenarios (10⁶),
because evaluating a fixed decision is cheap. The paper's *Naïve* algorithm repeats optimize-then-validate, adding
scenarios after each failure. Its *SummarySearch* algorithm replaces many scenarios with a few pessimistic summary
scenarios (the row-wise worst value over a chosen subset) so that a decision passing the summary passes every scenario
behind it. The proposed language leaves the check to the user: [language.md](language.md) §5, `VERIFY`.

## 6. What uncertain data adds

| Aspect | Certain data | Uncertain data |
|---|---|---|
| A cell | a value | a distribution, represented by a generator |
| The table | one table | many scenarios sharing row identity |
| Correlation | no meaning | carried inside each scenario; changes risk |
| A decision | a fixed value | a fixed value, the same in every scenario |
| `SUM` of decision × value | a number | a distribution |
| A constraint | holds or fails | holds in a fraction of scenarios |
| Language | — | `SCENARIO JOIN`, `expected`, `lowest`, `highest`, `probability` ([language.md](language.md)) |
| Model size | about the number of rows | rows × scenarios × chance constraints |
| Feasible | proven by the solver | a statistical claim about a sample |
| Main failure | infeasibility | overfitting to the sample |
