# Testing — open work

Open work on the test suites. How the suite is built is [design.md](design.md); coverage that exists is in
[coverage.md](coverage.md). How to work and the checks:
[`../direct_solve/framework/todo.md`](../direct_solve/framework/todo.md) § How to work any task in these todo files.

## TK-6 — Rows-only tests get an oracle

- **Problem.** About 500 tests check DeciDB's rows by hand-worked numbers or by their own sums, with no oracle:
  `language/` (`test_bare_clauses`, `test_norm`, `test_min_max`, `test_abs`, `test_aliases`, `test_collated_keys`,
  `test_infinite_bounds`, `test_clause_order`, `test_variant_*`, `test_keys`, `test_query_wide_decisions`), and
  `robustness/test_row_order`, `pipeline/`, `messages/`, `robustness/`. Beside them, 136 asserts in 40 files compare
  only `objective_value` (29 of those tests call no judge: most in `diagnose/test_infeasible_findings` and the n1, o1,
  o2, s3 and `per_class_null_key` direct tests), and s1's `_violations` repeats the judge's constraint check.
- **Change.** Each answer is judged with `judge_against_oracle` or the language oracle, and an objective-only assert
  beside a judge call goes. A test that checks a model dump or a plan shape keeps its own check. The two status-grid
  tests in `suites/tooling/test_language_oracle.py` run DeciDB, so they move to the language suite.
- **Done when.** Each file's focused run passes; no rows-only answer check is left in those files.
