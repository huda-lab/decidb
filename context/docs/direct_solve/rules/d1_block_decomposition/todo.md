# D1 (block decomposition) — open work

D1 splits a query whose decisions form independent problems and hands each to the rule that matches it. The class is in
[definition.md](definition.md). How to work and the checks are in `../../framework/todo.md` § How to work any task.

## Rulings

- **D1 — scope: a split by decision column (owner, 2026-11-30).** Every built rule answers its own `by` and `per`
  groups, so the definition's worked example (one S1 per department) runs today. What D1 adds is a query whose
  decision columns fall into sets that share no clause, under an additive objective, each set matching a built rule
  (`x` solved as S1, `y` as A1). Splits made by fixed decisions and an outer `MIN` or `MAX` are out of scope.
- **D2 — deferred (owner, 2026-11-30).** A user with independent decision columns can write them as separate queries,
  and D1 is a framework feature (one rule handing parts to others), the largest piece of the remaining work. D1 is
  not built until a query that needs it exists.
