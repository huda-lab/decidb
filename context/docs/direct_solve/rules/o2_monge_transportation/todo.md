# O2 (Monge transportation) — open work

O2 moves divisible mass between the rows of two sorted sides, each source with its supply and each destination with its
demand, at the least total distance. The class is in [definition.md](definition.md). How to work and the checks are in
`../../framework/todo.md` § How to work any task; a new rule follows `../../architecture/rules.md` § Adding a rule.

O2 is O1 with masses: one `REAL` flow per pair of a complete cross product, `per l: SUM(flow) by (l) = l.supply` and
`per r: SUM(flow) by (r) = r.demand`. Each side's masses laid end to end in order of position make intervals on one
mass line, and each pair's flow is the overlap of its two intervals. The solver path builds one variable per pair, so a
side of 10,000 rows against another of 10,000 is a model of 100 million variables; the plan is two sorts and two
running sums.

## Rulings

- **D4 — one reading of a cross product (owner, 2026-11-30).** O1's reading of a cross-product source (the cost, the
  side keys, the pair check, one source reader per side) moves unchanged into shared code (`direct_monge_pairs`), which
  O1 and O2 call (Extract Function, `../../architecture/rules.md`: shared once a second rule needs it). Each rule
  checks its own right side and chooses its own direction.
- **D5 — a negative mass within the tolerance (owner, 2026-11-30).** The solver path answers a mass of -5e-7: it sits
  within the feasibility tolerance. A mass below `-DECIDE_FEASIBILITY_TOLERANCE` raises the infeasible error; one
  within it is read as 0. This refines D3's "a negative mass raises it too".

- **D1 — planned (owner, 2026-11-30).** Of the classes not started, O2 has the largest gain over the solver path, and it
  reuses O1's reading of a cross-product source.
- **D2 — numeric policy (owner, 2026-11-30).** O2 follows the framework's "warn and solve" policy, as R3's D1 does:
  no certification pass, so `definition.md` § Prototype limitations and its "common exact mass quantum" line are
  dropped. Masses of any numeric type are admitted.
- **D3 — balance within the solver's tolerance (owner, 2026-11-30).** Total supply and total demand are equal when
  they agree within DeciDB's feasibility tolerance (`DECIDE_FEASIBILITY_TOLERANCE`, `decide_numeric_policy.hpp`), as
  the solver accepts them: `0.1 + 0.2` of supply meets `0.3` of demand. Totals that differ by more raise the solver's
  infeasible error. A negative mass raises it too.

## O2-1 — Plain rule: one flow per pair, balanced sides

- **Problem.** A transport query over a cross product with masses read from each side takes the solver path.
- **Change.** Add rule O2 (`o2_monge_transportation_rule.cpp`). It applies where O1's source, key and position
  conditions hold (`../o1_monge_assignment/done.md` § What it admits), with:
  - one row-scoped `REAL` decision, its box `[0, +∞)` (the default lower bound, no other bound);
  - exactly two constraints, `per K: SUM(flow) by (K) = m`, one per side, with `m` a column of that side that holds no
    NULL (`DirectSourceFacts::not_null`) and that the side's key determines;
  - the objective `k * cost * flow` with `cost` `ABS(a - b)` or `POWER(a - b, 2)` minimized with `k >= 0`, as O1 reads
    it. O1's `a * b` (rearrangement) is not a Monge cost for masses and declines.

  O2 is disjoint from O1 by the right side of the side constraints: O1 requires the constant 1 and a `BOOL` decision.
  The plan, per side: the classes, their masses and positions, a running sum in order of position (ties in any order,
  `../../architecture/policy.md`) giving each class its interval `[lo, hi)`. The totals checked under D3. The pairs: the
  overlap `GREATEST(0, LEAST(l.hi, r.hi) - GREATEST(l.lo, r.lo))`, joined back to every pair row, so a pair with no
  overlap gets 0. Correct `definition.md` to match: catalogue status Exact (D2), D3's balance line under § Eligibility
  conditions.
- **Done when.** The three standard test sets of `rules.md` exist for O2 (a `RuleFixture`, the oracle file
  `test_direct_o2_monge_transportation.py`, C++ decline cases and O2's row in `EveryRuleWithItsShapes`). Oracle cases
  cover: the worked example, unequal side sizes, a zero mass, equal positions, both costs, unit masses (O1's answer),
  totals equal only within the tolerance, totals that differ (infeasible), a negative mass (infeasible) and an empty
  side. `./test/decide/run_tests.sh -k "o2 or o1 or conformance"` and `build/release/test/unittest "[decidb]"` pass.

## O2-2 — Benchmark

- **Problem.** O2's cost against a hand plan and against Gurobi is unmeasured.
- **Change.** Add `o2` to `benchmark/decide/direct_solve/queries/` and `hand/` over TPC-H (for example `supplier`
  against `customer` by account balance, with masses read from each side), and measure it as R3 is measured:
  `run.py --compare --sf 1` and a Gurobi sweep from the smallest size, under a timeout.
- **Needs.** O2-1.
- **Done when.** The figures are in O2's `done.md`.
