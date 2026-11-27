# Stochastic DECIDE: the staged plan

What DECIDE over uncertain data looks like when complete, and the stages that reach it. Each stage says what it adds,
why it comes at that point, and the checkpoint that shows it works. The concepts are in [README.md](README.md), the
practice behind the ordering in [practice.md](practice.md), the decisions for Stages 1–4 in [design.md](design.md),
and the tasks in [todo.md](todo.md). Nothing here is built.

## 1. The complete feature

**Two inputs**, because practitioners arrive with two kinds ([practice.md](practice.md) §4):

- **A column bound to a scenario table.** The scenarios come from the user's own model: a risk engine, a demand
  forecast, a simulation.
- **A declared distribution on a column**, with a sharing key so that correlated rows draw together. This serves
  users with parameters but no model.

**Four questions** about an uncertain outcome:

| Question | Language | Example |
|---|---|---|
| What happens on average? | `EXPECTED` | maximize expected return |
| How often does it go wrong? | `WITH PROBABILITY`, on one constraint or several jointly | keep the loss limit in 95% of scenarios |
| How bad are the bad cases? | CVaR (expected shortfall) | the average loss over the worst 5% is under 10 |
| Decide now, adjust later | recourse: decisions taken separately in each scenario | order stock now, expedite once demand is known |

**One solve path per shape**, chosen by DeciDB and shown by `EXPLAIN`:

| Shape | Path |
|---|---|
| Declared Gaussian values under a chance constraint | exact second-order cone, no sampling |
| Expectation, CVaR | linear program over the scenarios |
| Chance constraint over scenarios | SAA mixed-integer model |
| A sampled model too large to solve directly | an approximation algorithm |

**Trust in the answer:**

- Settings set the precision: the scenario count and the seed.
- `VERIFY` checks an answer on scenarios the model never saw, or a deterministic answer against the constraints as
  written ([design.md](design.md) §7).
- `DIAGNOSE` on a failed stochastic query reports what is reachable: the highest probability any decision attains.

## 2. Ordering principles

1. **One new idea per stage, and a runnable result.** Every checkpoint can be shown and tested.
2. **Build on proven machinery.** A hard stage reuses what an easier stage already tested.
3. **Users before the paper.** The paper starts with chance constraints; practice starts with scenario tables and
   CVaR ([practice.md](practice.md) findings 1–2).
4. **Correctness before scale.** An approximation is built only once an exact path exists to measure it against.

## 3. The stages

### Stage 0: foundations

**Adds:** the owner's decisions on input order, syntax shape, CVaR and naming ([todo.md](todo.md) §0).

**Why first:** every later stage stands on these choices. Changing the input representation later rebuilds everything
above it.

**Checkpoint:** [design.md](design.md) records each choice.

### Stage 1: expectation over scenario tables

**Adds:** binding a column to a scenario table, the `EXPECTED` keyword, and the rules for where a random value may
appear ([design.md](design.md) §3).

**Why now:** it is the smallest useful feature, planning against the average of a forecast. It builds the parts every
later stage needs (the input, the syntax, the placement rules) without changing the model: an expectation becomes
ordinary mean coefficients, so the solver sees a deterministic problem.

**Checkpoint:** an `EXPECTED` query returns the same answer as the same query over a precomputed mean column.

### Stage 2: CVaR

**Adds:** the CVaR operator, and with it the **scenario axis in the model**: one copy of the risk constraint per
scenario, every copy reading the same decisions.

**Why before chance constraints:**

- CVaR is what finance optimizes and regulators require ([practice.md](practice.md) §1).
- Over scenarios it is a linear program (Rockafellar–Uryasev): per-scenario copies, no binary variables, and both
  solvers handle it. The hardest new machinery, building one copy per scenario, is proven on the easy case.

**Checkpoint:** a portfolio query matches the Python oracle solving the same linear program on the same scenarios.

### Stage 3: chance constraints (`WITH PROBABILITY`)

**Adds:** one indicator per scenario copy and the count `Σ yⱼ ≥ ⌈p·M⌉`. Gurobi links them natively; HiGHS takes the
big-M form where the copies' sums have bounds ([design.md](design.md) §4).

**Why now:** it reuses Stage 2's copies and adds only the indicator layer. That layer is the expensive part: it turns
the problem mixed-integer, and the model grows with every scenario. Building it on proven copies confines any defect
to the new layer.

**Checkpoint:** the paper's portfolio query matches the oracle on both solvers. A chance constraint under `per` is
either solved or refused with a clear error.

### Stage 4: `VERIFY`

**Adds:** checking an answer on scenarios the model never saw: a held-out part of the scenario table, or a second
table such as a later period. This is backtesting.

**Why now:** Stage 3 is the first stage where DeciDB makes a claim that can be wrong without any error. "Holds in 95%"
is measured on the sample only, so users need a test of that claim as soon as it exists.

**Side track:** `VERIFY` on deterministic queries shares nothing with Stages 1–3 and can be built at any point.

**Checkpoint:** a query solved over too few scenarios shows a rate on unseen scenarios below its target, and the gap
closes as the scenario count grows.

### Stage 5: declared distributions

**Adds:** declaring a distribution on a column, a counter-based generator ([design.md](design.md) §2), correlation
through a sharing key, and the exact Gaussian cone.

**Why now:**

- It serves the second group of users, analysts without a model of their own.
- It gives `VERIFY` an unlimited supply of fresh scenarios.
- For Gaussian values it removes sampling altogether.

It follows scenario tables because practitioners' scenarios already exist, and because the exact Gaussian path is
checked against Stage 3's sampled answers.

**Checkpoint:** generated scenarios repeat exactly under any thread order. The exact Gaussian answer and the sampled
answer converge as the scenario count grows.

### Stage 6: scale

**Adds:**

- an option that adds scenarios until `VERIFY` passes (the paper's Naïve loop);
- approximation algorithms (SummarySearch, Stochastic SketchRefine);
- scenario reduction.

**Why now:** the sampled model grows with rows × scenarios, and the paper's solver failed at a few hundred scenarios.
An approximation is trustworthy only when an exact path exists to measure it against, which Stages 3–5 provide.

**Checkpoint:** on benchmark queries, each approximation is within a stated distance of the exact answer and solves
in a fraction of its time.

### Stage 7: richer language

**Adds:**

- **Joint chance constraints:** several constraints holding together with one probability.
- **Recourse:** decisions taken separately in each scenario, declared as a decision `per scenario`.
- **`DIAGNOSE` of a failed stochastic query.**
- Random values in more positions.

**Why last:** these change what a query means, not only how it is solved. Recourse is the largest gap in practice
(energy and production planning are mostly multi-stage, [practice.md](practice.md) §2), and it needs every stage below
it to be stable.

**Checkpoint:** a two-stage inventory query (order now, adjust once demand is known) matches the oracle.

## 4. The stages side by side

| Stage | Input | Language | Model | Check |
|---|---|---|---|---|
| 1 | scenario tables | `EXPECTED` | means become ordinary coefficients | equals the mean-column query |
| 2 | — | CVaR | one copy per scenario (linear program) | oracle |
| 3 | — | `WITH PROBABILITY` | an indicator per copy (mixed-integer) | oracle, both solvers |
| 4 | held-out scenarios | `VERIFY` | — | rate on unseen scenarios |
| 5 | declared distributions | distribution declarations | exact Gaussian cone | converges to the sampled answer |
| 6 | — | — | growing M, approximations | distance from the exact answer |
| 7 | — | joint, recourse, `DIAGNOSE` | decisions per scenario | oracle |

Every stage is tested against the Python oracle on identical scenarios, shows its solve path in `EXPLAIN`, and moves
its built parts into the language docs.

The scenario axis is the core of the plan. Stage 2 builds it; Stage 3 adds indicators to its copies, Stage 4 checks on
copies the model never saw, Stage 6 needs fewer copies, and Stage 7 gives each copy its own decisions. Recourse fits
DeciDB's existing scopes: a decision per scenario is the same idea as a decision per depot.
