# D1 (block decomposition) — open work

D1 splits a query whose decisions form independent problems and hands each to the rule that matches it. The class is in
[definition.md](definition.md). How to work and the checks are in `../../framework/todo.md` § How to work any task.

## Rulings

- **D1 — scope: a split by decision column (owner, 2026-11-30).** Every built rule answers its own `by` and `per`
  groups, so the definition's worked example (one S1 per department) runs today. What D1 adds is a query whose
  decision columns fall into sets that share no clause, under an additive objective, each set matching a built rule
  (`x` solved as S1, `y` as A1). Splits made by fixed decisions and an outer `MIN` or `MAX` are out of scope.
- **D3 — planned, after O2 and S4 (owner, 2026-11-30).** `DECIDE pick(BOOL), ship(REAL)` on `partsupp`, with
  `SUM(pick) by (ps_suppkey) <= 2` and `ship BETWEEN 0 AND ps_availqty`, under
  `MAXIMIZE SUM(ps_supplycost * pick) - SUM(POWER(ship - 5000, 2))`: an S1 part and an A1 part. Gurobi takes 0.44 s
  at 100,000 rows and 3.6 s at 800,000; HiGHS refuses it ("a squared objective beside a whole-number value"). Each
  part alone runs on its rule in 0.02 to 0.03 s, and the two objectives add up to the joint one.
- **D2 — to evaluate (owner, 2026-11-30).** A user with independent decision columns can write them as separate queries,
  and D1 is a framework feature (one rule handing parts to others), the largest piece of the remaining work. Its gain
  is unmeasured: D1-1 settles it.

## D1-2 — Design: one rule that hands parts to others

- **Decision needed.** How the rule driver splits one DECIDE node into parts and answers each with its rule.
- **Problem.** Every rule answers a whole DECIDE node. D1 must find the sets of decision columns that share no clause
  under an additive objective (D1), give each set to the rule that applies to it alone, and join the answers into
  one row per source row.
- **Options.** To be drawn up by the design: where the split sits (the rule driver, or a rule that builds one DECIDE
  node per set and runs the driver on each), how each part reads the source (`DirectSourceReader`), and how the
  parts' answers meet on the source row.
- **Recommendation.** A `decidb-architect` review of the options against `../../architecture/rules.md`, then the
  owner's choice.
- **Done when.** The chosen design is in `../../architecture/` and D1-3 names it.

## D1-3 — Plain rule: a split by decision column

- **Problem.** A query whose decision columns fall into independent sets takes the solver path (D3).
- **Change.** Build the design of D1-2 for D1's scope: decision columns in sets that share no clause, an additive
  objective, each set answered by a built rule. A set no rule takes declines the whole query.
- **Needs.** D1-2, O2 and S4 built.
- **Done when.** The three standard test sets of `../../architecture/rules.md` exist for D1. Oracle cases cover: the
  query of D3, a split into three sets, a set no rule takes (declines), sets that share a clause (declines), and a
  non-additive objective (declines). `./test/decide/run_tests.sh -k "d1 or conformance"` and
  `build/release/test/unittest "[decidb]"` pass.

## D1-4 — Benchmark

- **Problem.** D1's cost against the solver path is unmeasured.
- **Change.** Add `d1` to `benchmark/decide/direct_solve/queries/` and `hand/` (the query of D3; the hand plan runs
  each part's hand plan and joins them), and measure it as R3 is measured.
- **Needs.** D1-3.
- **Done when.** The figures are in D1's `done.md`.
