# Query Diagnostics — Infeasible — open work

Current behavior and the accepted repair-tie policy are recorded in [`done.md`](done.md).

## DIAG-AGG-ONCE — One finding for an aggregate with no `per` in the expanded scope

- **Ruling (owner, 2026-11-30).** In the expanded scope, a clause reports once per distinct constraint it stands
  for. An aggregate clause with no `per` key states the same constraint on every kept row of its `by` group, so it
  reports once per `by` group (once for the query with no `by`), as a `per ()` clause reports once. A clause whose
  rows state different constraints, a row-wise bound or a data bound read on each row, keeps one finding per kept
  row. This amends D28 and D33 (`../../language/decisions.md`).
- **Problem.** Expanded `DIAGNOSE` on `SUM(x) >= 500` over two rows prints two `expanded_row` findings of amount 430,
  which reads like a gap of 860: each kept row's copy of the one aggregate gets its own slack in the elastic model
  (`folds()` in `BuildElasticModel`, `decide_diagnostic_engines.cpp`, keeps a `per_kept_row` row's own slack in
  expanded mode whatever its shape).
- **Change.** In expanded mode, fold the kept rows of an aggregate clause with no `per` key within their `by` group,
  as a row that stands for its group's classes folds; report the finding once per group. Amend D28 and D33 and the
  expanded-scope paragraph of `done.md` to match.
- **Done when.** Oracle tests show expanded `DIAGNOSE` reports one finding of the true amount for `SUM(x) >= K` with
  no `by`, one per group with `by (g)`, and still one per kept row for a row-wise bound (`x <= t.cap`); golden and
  existing diagnosis test diffs are inspected before any is updated. `./test/decide/run_tests.sh -k "diagnose or
  elastic or infeasible"` passes.
