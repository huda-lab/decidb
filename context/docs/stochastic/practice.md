# Optimization over uncertain data in practice

How finance, energy and supply chain state and solve problems over uncertain data, which tools they use, and what that
means for DeciDB. The concepts are in [README.md](README.md); the design these findings feed is in
[design.md](design.md). Sources are listed at the end; vendor material (Lokad, Databricks) states the vendor's own
position, and the grid-operator sources date from 2011–2022.

## Findings

1. **Practice rarely optimizes a VaR-style chance constraint directly.** Finance optimizes CVaR, which is an ordinary
   linear program over scenarios. Energy and supply chain turn the probability into a fixed buffer (a reserve margin,
   a safety stock) and solve a deterministic model. The paper's `WITH PROBABILITY` form is the one practice avoids.
2. **Scenarios are the output of someone else's model.** A risk engine, an inflow model or a probabilistic demand
   forecast produces them, and they are stored as large tables in a data platform. The optimizer consumes them.
3. **Checking a decision on unseen data is standard.** Banks backtest by regulation.

## 1. Finance: portfolio risk

**The problem** is the paper's: maximize expected return while bounding the loss at a 95% or 99% level.

**The measure optimized is CVaR, not VaR.** VaR is the paper's chance constraint ("lose at most v in 95% of
scenarios"). CVaR, also called expected shortfall, is the average loss over the worst 5% of scenarios. A VaR
constraint makes the set of feasible portfolios non-convex, which is what forces binary variables under SAA.
Rockafellar and Uryasev showed that a CVaR constraint over scenarios is a linear program: one extra variable and one
continuous variable per scenario, no binaries. CVaR bounds VaR from above at the same level, so a portfolio within a
CVaR limit is within the VaR limit, and Nemirovski and Shapiro showed it is the tightest convex approximation of VaR.
Regulation followed: the Basel trading-book rules (FRTB) replaced 99% VaR with 97.5% expected shortfall.

**The workflow:**

1. **Scenario generation.** Historical simulation (each scenario a past window of returns; MOSEK's tutorial uses
   10-day windows) or Monte Carlo from fitted moments or factor models. Bank risk engines produce standard,
   multi-step, stratified and Sobol samples; a large bank needs about 100,000 scenarios for a stable VaR estimate.
2. **Storage in a data platform.** Databricks' risk reference architecture writes 40 instruments × 50,000
   simulations × 52 weeks = 100 million rows to a data lake and aggregates there.
3. **Modeling in Python.** cvxpy, Riskfolio-Lib, the MOSEK portfolio cookbook or a vendor optimizer; the scenario
   matrix enters the CVaR linear program.
4. **Backtesting.** The chosen portfolio is evaluated on data it was not fitted to; regulatory backtests use the most
   recent 250 days.

## 2. Energy: power systems

**The problem** is scheduling generation a day ahead under uncertain wind, solar and demand.

**Grid operators solve deterministic models with reserves.** US operators schedule with a deterministic unit
commitment and reserve requirements sized outside the model; a 2022 study expects this to remain the practice
because markets are built around deterministic clearing. A middle ground sizes reserves from the probability of a
forecast error of a given size. The chance constraint becomes a fixed buffer; the solver never sees a probability.

**Research uses the analytic Gaussian form.** Chance-constrained optimal power flow assumes Gaussian forecast errors,
under which "holds with probability p" is an exact deterministic constraint, a second-order cone:
mean + z·(standard deviation) ≤ limit. No sampling is involved. These methods are demonstrated on test systems; no
operator deployment was found.

**Hydro planning is fully stochastic and multi-stage.** Brazil plans its reservoirs with stochastic dual dynamic
programming (SDDP) over about 60 months of synthetic inflow scenarios from periodic autoregressive models. Decisions
are revised as inflows become known, which is recourse. Biased inflow forecasts are a documented problem that
propagates through the whole chain of models: the scenario model matters as much as the optimizer.

## 3. Supply chain: inventory

**A service level is a chance constraint**: "do not run out of stock in 95% of periods." Three practices:

- **Safety stock by formula.** z × the standard deviation of lead-time demand, with z the normal quantile of the
  target level: the analytic Gaussian form, applied by hand. When forecast errors are not normal it can give safety
  stocks up to 30% too low.
- **Quantile forecasts.** Forecast the target quantile of demand directly and stock to it, with no normal assumption.
- **Probabilistic forecasts and simulation.** Forecast full distributions of demand and lead time, combine them by
  Monte Carlo, and optimize decisions over the result (Lokad's position; it reports most vendors still use
  service-level formulas).

A study of production planning names a central barrier: in practice, probability distributions are not available.
Planners have forecasts and history, not fitted distributions.

## 4. Tools

| Tool | Users | How uncertainty is written | How it is solved |
|---|---|---|---|
| Analytic Solver (Frontline, Excel) | business analysts | a distribution function in a cell (`PsiUniform`, …); a constraint marked "chance" at a percentage; VaR, CVaR or uncertainty set | sampling or reformulation; `<=` or `>=` only, never `=` |
| GAMS EMP SP | modeling specialists | the deterministic model plus annotations for random parameters and `chance equ … minRatio` | the system builds the stochastic form; joint chance constraints, VaR and CVaR |
| Pyomo + mpi-sppy | researchers, national labs | a Python function returning one model per scenario | the extensive form, or parallel decomposition |
| cvxpy, Riskfolio-Lib, MOSEK cookbook | quantitative developers | NumPy scenario matrices | CVaR as a linear or conic program |
| JuMPChance (Julia) | researchers | affine expressions of normal random variables | exact second-order cone; no longer maintained |
| SDDP tools (NEWAVE, PSR) | hydro planners | inflow time-series models | multi-stage decomposition |

Two patterns:

- **Annotate, don't rewrite.** Analytic Solver and GAMS EMP keep the ordinary model and mark what is random and which
  constraints are chance constraints, as `EXPECTED` and `WITH PROBABILITY` do.
- **Two kinds of input.** Declared distributions appear where users are analysts or noise is Gaussian (Excel,
  JuMPChance); scenario arrays appear wherever a specialist team owns the uncertainty model (Python, mpi-sppy, risk
  engines).

## 5. The common workflow

1. A specialist team (risk, forecasting, hydrology) models the uncertainty and produces scenarios or quantiles.
2. The scenarios land in a data platform, often hundreds of millions of rows.
3. A modeler exports them into Python or a modeling language and builds the model.
4. The risk is reformulated into a solvable form: CVaR as a linear program, a Gaussian cone, a quantile or a buffer.
5. The decision is backtested on unseen data.
6. Results return to the data platform for reporting.

An interview study of 15 optimization practitioners ("It Was a Magical Box", 2025) finds practice shaped as much by
data and dialogue as by algorithms; messy data constrains which model is possible. Steps 3 and 6 are the glue DeciDB
removes.

## 6. What this means for DeciDB

1. **Scenario tables are a primary input.** Practitioners' scenarios are another model's output and already sit in
   tables. Declared distributions serve analysts without such a model. The two take different solve paths: a scenario
   table is solved by SAA; a declared Gaussian has an exact cone form with no sampling and no binaries
   ([design.md](design.md) §2).
2. **CVaR belongs beside `WITH PROBABILITY`.** It is what finance optimizes and regulators require, and over scenarios
   it is a linear program with continuous variables only, so it avoids the binary count that scoped chance
   constraints create ([design.md](design.md) §9.7).
3. **`VERIFY` matches existing practice.** Backtesting is standard, and mandatory in banking ([design.md](design.md)
   §7).
4. **The annotation design matches the closest tools.** Analytic Solver and GAMS EMP take the same approach; both
   allow only `<=` and `>=` in a chance constraint ([design.md](design.md) §3).
5. **Recourse is common.** Two-stage and multi-stage models dominate energy and production planning. It stays out of
   the first version ([design.md](design.md) §8) and is the largest gap after it.

## Sources

Finance:
[CVXR portfolio tutorial](https://bnaras.github.io/cvxr_tutorial/09-portfolio.html) ·
[How challenging is CVaR optimization?](https://antonvorobets.substack.com/p/how-challenging-is-cvar-optimization) ·
[Conditional Value-at-Risk: theory and applications](https://arxiv.org/pdf/1511.00140) ·
[VaR-constrained portfolio optimization](https://arxiv.org/pdf/2402.09194) ·
[CVaR proxies for scenario-based VaR](https://web.actuaries.ie/sites/default/files/erm-resources/190_cvar_proxies_for_minimizing_scenario_based_value_at_risk.pdf) ·
[MOSEK cookbook: risk measures](https://docs.mosek.com/portfolio-cookbook/riskmeasures.html) ·
[MOSEK stochastic risk measures tutorial](https://nbviewer.jupyter.org/github/MOSEK/Tutorials/blob/master/stochastic-risk/stochastic-risk-measures.ipynb) ·
[MOSEK portfolio optimization](https://mosek.com/content/portfolio-optimization) ·
[Databricks risk management, part 1](https://www.databricks.com/kr/blog/2020/05/27/modernizing-risk-management-part-1-streaming-data-ingestion-rapid-model-development-and-monte-carlo-simulations-at-scale.html) ·
[Databricks risk management, part 2](https://databricks.com/blog/2020/06/05/modernizing-risk-management-part-2-aggregations-backtesting-at-scale-and-introducing-alternative-data.html)

Energy:
[Reserve sizing vs stochastic unit commitment](https://arxiv.org/pdf/2209.00707) ·
[LLNL report on ISO unit commitment](https://www.osti.gov/servlets/purl/1055842) ·
[Probabilistic reserve requirements](https://lirias.kuleuven.be/bitstream/123456789/496800/1/Hybrid_final_submission.pdf) ·
[ISO-scale stochastic unit commitment](https://www.math.ucdavis.edu/~rjbw/mypage/Stochastic_Optimization_files/CFGLMRRWWW13_ISO.pdf) ·
[Optimistic inflow forecasts in Brazil](https://arxiv.org/pdf/2607.00504) ·
[Bias in Brazil's inflow forecasts](https://arxiv.org/pdf/2410.13763) ·
[CEPEL on Brazil's model chain](https://www.sintef.no/contentassets/106baff79dc44ca5897fea4c51b1cfa7/pl1_3-diniz_cepel.pdf) ·
[Chance-constrained AC-OPF](https://arxiv.org/pdf/1702.08372) ·
[Chance-constrained OPF, Gaussian reformulation](https://pdf.arxiv.org/pdf/1706.03241)

Supply chain:
[Service levels as chance constraints](https://www.rug.nl/feb/research/som-research-reports/som-research-reports-2019/2019003-opera-def-.pdf) ·
[On the calculation of safety stocks](https://orca.cardiff.ac.uk/id/eprint/92130/1/OnTheCalculationOfSafetyStocks.pdf) ·
[Lokad: probabilistic forecasting in 2025](https://www.lokad.com/blog/2025/12/5/the-state-of-probabilistic-forecasting-in-supply-chain/) ·
[Lokad: quantiles and inventory optimization](https://www.lokad.com/blog/2012/3/12/quantiles-inventory-optimization-20/) ·
[Barriers in stochastic master production scheduling](https://www.ot.mgt.tum.de/fileadmin/w00cjr/scm/ScientificPublications/forel_stoch_mps_working_paper.pdf)

Tools and practice:
[Analytic Solver: stochastic optimization](https://www.solver.com/node/29774) ·
[GAMS EMP stochastic programming](https://gams.com/53/docs/UG_EMP_SP.html) ·
[GAMS chance-constraint example](https://gams.com/51/emplib_ml/libhtml/emplib_simplechance.html) ·
[mpi-sppy examples](https://mpi-sppy.readthedocs.io/en/latest/examples.html) ·
[mpi-sppy paper](https://optimization-online.org/wp-content/uploads/2020/11/mpisppyPaper.pdf) ·
[JuMPChance](https://jumpchance.readthedocs.io/) ·
[JuMPChance solution methods](https://jumpchance.readthedocs.org/en/latest/solution.html) ·
["It Was a Magical Box"](https://arxiv.org/abs/2509.16402) ·
[Sample-based approximation of chance constraints](https://arxiv.org/pdf/1905.07377)
