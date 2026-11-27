# Stochastic DECIDE: tasks

The tasks of each stage in [plan.md](plan.md), in order. The reasoning behind each decision is in
[design.md](design.md); section numbers below point there. Each task names the pipeline stage that owns it
([../README.md](../README.md) § Pipeline stages) and when it is done. How to work and the checks:
[`../direct_solve/framework/todo.md`](../direct_solve/framework/todo.md) § How to work any task in these todo files.

Stages 6 and 7 are listed at the grain of plan.md; they are broken into tasks once Stage 5 is built.

## 0. Foundations

Owner decisions. Stage 1 depends on 0.1, 0.4 and 0.7; Stage 2 on 0.6.

- **0.1 Representation.** Scenario tables first, declared distributions in Stage 5 (§2;
  [practice.md](practice.md) §6). Done when chosen and §2 records the choice, including how a column binds to its
  scenario table.
- **0.2 First distributions.** Which distributions Stage 5 provides first (normal is the minimum for the paper's
  workloads). Done when listed in §2.
- **0.3 The mean in `EXPECTED`.** Over a scenario table it is the average of the stored scenarios; for a declared
  distribution, exact or averaged (§9.2). Done when §9.2 is settled.
- **0.4 Syntax review.** `EXPECTED` and `WITH PROBABILITY` as in §3, checked against the deck's conventions. Done
  when the grammar in §3 is final.
- **0.5 Naming.** A name for the stochastic path that does not collide with `DeterministicNaive` (§9.6).
- **0.6 CVaR.** Its syntax, and whether it bounds a constraint, appears in the objective, or both (§9.7). Done when §3
  shows it.
- **0.7 Scenario count over a table.** Whether the model uses every stored scenario, or `decide_scenarios` of them
  with the rest held out for `VERIFY` (§5). Done when §5 records it.

## 1. Stage 1: expectation over scenario tables

- **1.1 Scenario-table binding** (binder, 02). A column bound to a scenario table as chosen in 0.1; the binder marks
  every expression that reads one as random. Done when a query can bind one and the mark reaches the logical plan.
- **1.2 Grammar** (parser, 01). `EXPECTED e` (§3). Done when it parses into the DECIDE clause and
  `make grammar-build` passes.
- **1.3 Placement rules** (binder, 02). The refusals of §3: a bare random value in a constraint or objective, a
  product of two random values, a random value in `WHERE`, `when`, `per` or `by`. Each raises per
  [errors.md](../language/errors.md). Done when each refusal has a test that reaches it.
- **1.4 Expectation coefficients** (execution, 08). Each random value under `EXPECTED` becomes its mean (per 0.3).
  Done when an `EXPECTED` objective solves as the equivalent deterministic query.
- **1.5 Other paths** (optimizer, 05). Direct solve, `DIAGNOSE` and `EXPLAIN` each support or refuse a query with
  `EXPECTED`. Done when each has a test.
- **1.6 Random columns in output.** What plain `SELECT` shows for a random column (§9.4). Done when chosen, built and
  tested.
- **1.7 Tests** (`test/decide/`). An `EXPECTED` query against the same query over a precomputed mean column. Done when
  it passes under `make decide-test`.
- **1.8 Docs.** The guide gains a section on uncertain data; design.md's built parts leave it for the guide.

## 2. Stage 2: CVaR

- **2.1 Grammar** (parser, 01). The CVaR operator as decided in 0.6. Done when it parses and `make grammar-build`
  passes.
- **2.2 Per-scenario coefficients** (execution, 08). A CVaR term's coefficients evaluated once per scenario (§4). Done
  when the model receives M coefficient sets per term.
- **2.3 CVaR model** (model formulation, 06). The Rockafellar–Uryasev form: one threshold variable, one nonnegative
  shortfall variable and one copy of the inner expression per scenario. Done when a CVaR query solves on both
  solvers.
- **2.4 Oracle and tests** (`test/decide/`). The Python oracle builds the same linear program from the same scenario
  table. Done when a portfolio query matches it under `make decide-test` and `DECIDB_FORCE_SOLVER=highs`.
- **2.5 Docs.** CVaR in the guide's uncertain-data section.

## 3. Stage 3: chance constraints

- **3.1 Grammar** (parser, 01). `c WITH PROBABILITY >= p` (§3). Done when it parses and `make grammar-build` passes.
- **3.2 SAA model** (model formulation, 06; solver, 07). Stage 2's copies plus M indicators and the count constraint,
  with Gurobi's native indicator (§4). Done when the paper's portfolio query solves on Gurobi.
- **3.3 HiGHS big-M** (solver, 07). The indicator in big-M form from implied bounds (§4); refusal where no finite bound
  exists. Done when 3.2's tests pass under `DECIDB_FORCE_SOLVER=highs`, and the refusal has a test.
- **3.4 Scoped chance constraints.** `per` on a chance constraint generates one per class (§3). Decide first whether
  `per row` is allowed (§9.3). Done when a `per depot` chance constraint matches the oracle.
- **3.5 Oracle and tests** (`test/decide/`). The oracle builds the same SAA from the same scenario table. Done when the
  portfolio query and a small sensor-style query match it on both solvers.
- **3.6 Docs.** `WITH PROBABILITY` and its meaning (§6) in the guide.

## 4. Stage 4: `VERIFY`

- **4.1 Grammar and output** (parser, 01; binder, 02). `VERIFY <query>` returning one row per constraint (§7),
  following `DIAGNOSE`'s prefix implementation ([diagnose.md](../language/diagnose.md) § Implementation).
- **4.2 Stochastic check.** Each chance constraint and CVaR bound evaluated on scenarios the model never saw: the
  held-out part of its table (per 0.7) or a second scenario table. Reports the rate over the model's scenarios and
  over the unseen ones. Done when a query over 10 scenarios shows the gap that 1000 scenarios close.
- **4.3 Deterministic check** (side track, any time). Each constraint evaluated as ordinary SQL over the answer rows,
  independent of the model; the tolerance rule of §9.5. Done when a seeded translation defect (a test-only fault) is
  reported.
- **4.4 Docs.** `VERIFY` documented in `../language/`, beside `diagnose.md`.

## 5. Stage 5: declared distributions

- **5.1 Counter-based generator** (new code, `src/decidb/`). A function of (seed, scenario, key) returning a uniform
  draw, and the transforms to the distributions of 0.2 (§2). Done when C++ tests show the same value for the same
  arguments under any thread count and order.
- **5.2 Declaration and sharing key** (binder, 02). Declaring a distribution on a column, with the key its draw is
  shared on. Done when two rows with one key draw the same value in every scenario.
- **5.3 Settings.** `decide_scenarios` and `decide_seed` drive the generator (§5). Done when both are read by 5.1.
- **5.4 Fresh scenarios for `VERIFY`.** `decide_verify_scenarios` generated from a separate seed stream (§7). Done
  when 4.2's test passes on a declared distribution.
- **5.5 Exact Gaussian path** (optimizer, 05; solver, 07). A chance constraint over jointly normal values becomes
  mean + Φ⁻¹(p)·σ ≤ v, a second-order cone; Gurobi only, refused on HiGHS (§2). Done when its answer converges to
  Stage 3's sampled answer as M grows, and `EXPLAIN` names the path.
- **5.6 Oracle and docs.** The oracle reproduces the generator or reads scenarios DeciDB exports; the guide documents
  declarations.

## 6. Stage 6: scale

- **6.1 Growing M.** An option that adds scenarios until `VERIFY` passes (the paper's Naïve loop).
- **6.2 Approximation algorithms.** SummarySearch, then Stochastic SketchRefine, each measured against the exact path.
- **6.3 Scenario reduction.** Fewer representative scenarios for a large table.

## 7. Stage 7: richer language

- **7.1 Joint chance constraints.** Several inner constraints under one probability.
- **7.2 Recourse.** Decisions declared `per scenario`; the two-stage inventory query against the oracle.
- **7.3 `DIAGNOSE` of a stochastic failure.** The highest probability any decision attains.
- **7.4 Wider placement.** Random values in positions §3 refuses today, where a meaning exists.
