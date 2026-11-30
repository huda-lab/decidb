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
