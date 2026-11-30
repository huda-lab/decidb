# D1 (block decomposition) — open work

D1 splits a query whose decisions form independent problems and hands each to the rule that matches it. The class is in
[definition.md](definition.md). How to work and the checks are in `../../framework/todo.md` § How to work any task.

## Rulings

- **D1 — scope: a split by decision column (owner, 2026-11-30).** Every built rule answers its own `by` and `per`
  groups, so the definition's worked example (one S1 per department) runs today. What D1 adds is a query whose
  decision columns fall into sets that share no clause, under an additive objective, each set matching a built rule
  (`x` solved as S1, `y` as A1). Splits made by fixed decisions and an outer `MIN` or `MAX` are out of scope.
- **D3 — the evidence (owner, 2026-11-30).** `DECIDE pick(BOOL), ship(REAL)` on `partsupp`, with
  `SUM(pick) by (ps_suppkey) <= 2` and `ship BETWEEN 0 AND ps_availqty`, under
  `MAXIMIZE SUM(ps_supplycost * pick) - SUM(POWER(ship - 5000, 2))`: an S1 part and an A1 part. Gurobi takes 0.44 s
  at 100,000 rows and 3.6 s at 800,000; HiGHS refuses it ("a squared objective beside a whole-number value"). Each
  part alone runs on its rule in 0.02 to 0.03 s, and the two objectives add up to the joint one.
- **D2 — the gain (owner, 2026-11-30).** A user with independent decision columns can write them as separate queries,
  and D1 is a framework feature (one rule handing parts to others), the largest piece of the remaining work. Its gain
  is unmeasured: D3 settles it.
- **D4 — deferred (owner, 2026-11-30).** Not built, for three reasons:
  1. The user has a plain way to the fast path: the independent sets written as separate queries each run on a built
     rule (D3: 0.02 to 0.03 s each at 800,000 rows), on Gurobi and HiGHS alike.
  2. Gurobi answers the joint query in seconds (D3), so the gain is a ratio on a query that already finishes.
  3. Every built rule answers a whole DECIDE node. D1 is the largest change left, a split of one node into parts that
     different rules answer and a join of their answers, a second route through the rule driver
     (`../../architecture/rules.md` § Keep the layer lean).

  Reopen if users write independent decision sets in one query often enough that splitting it is a burden.
