# Testing — open work

Open work on the test suites. How the suite is built is [design.md](design.md); coverage that exists is in
[coverage.md](coverage.md). How to work and the checks:
[`../direct_solve/framework/todo.md`](../direct_solve/framework/todo.md) § How to work any task in these todo files.

## TK-6 — DIAGNOSE repairs are judged by an oracle

- **Problem.** DIAGNOSE's repair amounts and texts (`suggested_change == "x <= 55"`) in
  `suites/diagnose/test_scoped_clauses.py`, `test_written_clause.py` and `test_infeasible_findings.py` are worked by
  hand, and about 59 `_apply_reported_fix` sites and `test_repair_sweep.py` take a repair's success from DeciDB's own
  re-solve of the edited query.
- **Decision needed.** Whether each test builds the elastic program of `../diagnostics/infeasible/done.md` § Elastic
  engine in gurobipy (min dropped groups, then Σ data slack, then Σ α·edit slack) as the oracle of the repair.
- **Ruling (owner, 2026-12-01).** Yes: each test builds the elastic program in gurobipy from the documented
  definition, and DeciDB's repair is judged against that oracle's optimum.
- **Done when.** No repair amount, text or success in `suites/diagnose/` comes from a hand-worked number or a DeciDB
  re-solve; `./test/decide/run_tests.sh -k diagnose` passes.
