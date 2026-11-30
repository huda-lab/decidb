# S4 (cardinality-constrained bottleneck knapsack) — open work

S4 picks exactly `k` items within one budget so that the best reward among them is highest. The class is in
[definition.md](definition.md). How to work and the checks are in `../../framework/todo.md` § How to work any task.

## Rulings

- **D1 — deferred (owner, 2026-11-30).** The objective, the single best reward among the picked items, is one no
  realistic query in the benchmark or the tests asks for, and the solver path answers its modest models without
  trouble. S4 is not built until such a query exists.
- **D2 — rewards of any sign (agent, 2026-11-30).** For the build: an unpicked row adds 0 to `MAX(reward*selected)`, so
  with more rows than `k` the objective is `max(0, best picked reward)`, and the anchor construction stays optimal
  whatever the signs. A negative reward changes values in the same pass, not the kind of problem, so
  `definition.md`'s "nonnegative" condition can be dropped.
