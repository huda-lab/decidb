# S4 (cardinality-constrained bottleneck knapsack) — open work

S4 picks exactly `k` items within one budget so that the best reward among them is highest. The class is in
[definition.md](definition.md). How to work and the checks are in `../../framework/todo.md` § How to work any task; a new rule follows `../../architecture/rules.md` § Adding a rule.

## Rulings

- **D3 — rows the MAX does not read (owner, 2026-11-30).** A NULL reward, or a row the objective's `when` drops, is
  left out of the MAX (`../../../language/guide.md` § 7.2). When the `k` picked rows cover every row the MAX reads and
  their rewards are negative, a pick that leaves one of those rows out scores 0 and does better, so D2's
  `max(0, best picked reward)` holds only when every row is in the MAX. The plan adds a second candidate: a row `j`
  the MAX reads left unpicked, worth 0, at the cost of the `k` lightest rows other than `j` (`P_k` when `j` is not
  among them, otherwise `P_{k+1} - w_j`). The answer is the best candidate; feasibility stays `P_k <= B`. Checked by
  exhaustive search on 20,000 random cases.

- **D1 — planned (owner, 2026-11-30).** The solver path struggles with the `MAX` objective: on TPC-H `partsupp`,
  `SUM(p) = 5 AND SUM(ps_supplycost * p) <= 1000 MAXIMIZE MAX(ps_availqty * p)` takes Gurobi 2.2 s at 9,600 rows and
  8.5 s at 100,000, and HiGHS does not finish within 120 s at 100,000. The plan is a sort, two prefix sums and a
  ranking.
- **D2 — rewards of any sign (agent, 2026-11-30).** An unpicked row adds 0 to `MAX(reward*selected)`, so with more
  rows than `k` the objective is `max(0, best picked reward)`, and the anchor construction stays optimal whatever the
  signs. A negative reward changes values in the same pass, not the kind of problem, so `definition.md`'s
  "nonnegative" condition is dropped.

## S4-1 — Plain rule: exactly k items, one budget

- **Problem.** A count of exactly `k`, one budget and a `MAX` objective over `BOOL` decisions take the solver path.
- **Change.** Add rule S4 (`s4_bottleneck_knapsack_rule.cpp`). It applies to one row-scoped `BOOL` decision with no
  bound of its own, `SUM(x) = k` with `k` a constant, one budget `SUM(w*x) <= B` (`DirectReadBudget`, upper limit
  only, weights of any sign), both under the same scope (none, or one shared `by` key as S3 reads it), and the
  objective `MAXIMIZE MAX(r*x)` with `r` a row value. The plan follows `definition.md` § Relational construction:
  per group, the weights in order, the prefix sums of the `k` and `k-1` lightest, each item's cheapest extension, the
  feasible anchor with the highest reward, and the anchor with its `k-1` lightest companions. `k < 0`, `k` above the
  group's rows and no feasible anchor raise the solver's infeasible error. Correct `definition.md` to match (D2).
- **Done when.** The three standard test sets of `rules.md` exist for S4 (a `RuleFixture`, the oracle file
  `test_direct_s4_bottleneck_knapsack.py`, C++ decline cases and S4's row in `EveryRuleWithItsShapes`). Oracle cases
  cover: the worked example, `k = 1`, `k = 0`, `k` equal to the rows, an anchor among and outside the `k` lightest,
  negative weights, negative rewards, ties, groups, and each infeasible case.
  `./test/decide/run_tests.sh -k "s4 or s3 or s1 or conformance"` and `build/release/test/unittest "[decidb]"` pass.

## S4-2 — Benchmark

- **Problem.** S4's cost against a hand plan and against Gurobi is unmeasured.
- **Change.** Add `s4` and `s4_groups` to `benchmark/decide/direct_solve/queries/` and `hand/`, and measure them as R3
  is measured, under a timeout.
- **Needs.** S4-1.
- **Done when.** The figures are in S4's `done.md`.
