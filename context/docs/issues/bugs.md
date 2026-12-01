# Known bugs

## Open

- **BUG-56. An `=` bound's two values can print alike.** `SELECT id, x FROM (VALUES (1, 'a', 9007199254740992::DOUBLE),
  (2, 'a', 9007199254740994::DOUBLE)) t(id, g, cap) DECIDE x(REAL) SUCH THAT x <= 9 AND sum(x) by (g) = t.cap
  MAXIMIZE sum(x)` raises `the = bound 't.cap' takes two values (9.0072e+15 and 9.0072e+15)`.
  `DecideBoundDisagreementMessage` (`decide_value_messages.hpp`) prints each value with `%g`, six significant digits.
  Test: `test_an_equal_bound_names_two_close_values_as_two_numbers`
  (`suites/pipeline/s05_optimizer/test_bound_side_tables.py`), a strict xfail.
- **BUG-57. An error quotes a constant DeciDB split from the query.** `... MINIMIZE SUM(ABS(c - v - v))` over a row
  with `v = 1e308` raises `'-v - v' is NaN or infinite on some rows` on both paths; the query never writes `-v - v`.
  The `ABS` rewrite (`decide_rewrite_abs.cpp`) checks the constant part of the argument and quotes that part. Where the
  part is one column, the message quotes it with a caret. Test:
  `test_an_infinite_constant_in_abs_is_named_by_the_query_text` (`suites/language/functions/test_abs.py`), a strict
  xfail.

- **BUG-58. An `=` repair's amount has no sign.** With `SET diagnose_decide_infeasible_slack_scope = 'expanded'`,
  `DIAGNOSE SELECT id, x FROM (VALUES (1, 'D1', 'E', 10), (2, 'D1', 'E', 20), (3, 'D2', 'E', 30), (4, 'D3', 'W', 15))
  t(id, depot, region, cap) DECIDE x(INT) SUCH THAT x <= t.cap AND x = 0.5 * sum(x) by (t.region) + 20 MAXIMIZE
  SUM(x)` suggests `x = 0.5 * sum(x) by (t.region) + 20 - 20` with `amount` 20: the text moves the bound down, the
  amount reads as a move up. Test: `test_an_offset_bound_keeps_its_operator_and_moves_the_right_way[equal]`
  (`suites/diagnose/test_scoped_clauses.py`), a strict xfail.

## Limitations (not bugs)

- **Gurobi's non-convex tolerance.** On `SUM(POWER(x, 2)) BY (k) <= 25 MAXIMIZE SUM(POWER(x, 2))`, with optimum 50,
  Gurobi returns 50.0000001 and reports it optimal at tolerance 0. Inside Gurobi's spatial branching.
- **A repair exactly at the tolerance on HiGHS's QP path.** An edit whose rows miss a summed bound by exactly the
  feasibility tolerance (1e-6) passes the certificate's LP on both backends, and Gurobi solves the edited query; HiGHS's
  QP path rejects it. HiGHS judges the same violation differently in its LP and QP paths.
- **Gurobi's barrier QP at stage 2.** On a 9,000-row QP repair Gurobi returns a point that breaks a row by 5.7e-5 and an
  objective value 24 above the optimum HiGHS finds (225000010024 against 225000010000). Inside Gurobi.
- **HiGHS on the edited 9,000-row QP.** It reaches its 300 s limit where Gurobi solves it.
- **Gurobi's barrier on many limits on squares.** With a redundant bound on the decision, a feasible, well-scaled query
  with one `SUM(POWER(x, 2))` limit per group can stop with Gurobi's numerical-trouble status and no solution, at
  Gurobi's default settings. With `x <= 50` and a limit of 25, 7 of 20 random inputs fail on 2,000 rows in 100 groups
  and 9 of 20 on 20,000 rows in 1,000 groups. No Gurobi setting tried recovers them. The query raises `the DECIDE
  query could not be solved: numerical trouble`. Inside Gurobi.
- **Gurobi at an objective constant of about 1e200 and above.** `SELECT id, x FROM (VALUES (1, 1e100)) t(id, v) DECIDE
  x(REAL) SUCH THAT x BETWEEN 0 AND 2e100 MINIMIZE SUM(POWER(x - v, 2))` prints the number-range warning, then
  `the DECIDE query is unbounded`, on a model whose every decision is bounded. Gurobi returns an unbounded status
  for the expanded square's constant `v^2`; HiGHS refuses to load it ("the objective holds numbers too far apart in size, which is not supported on this installation"). Inside the
  backends; direct solve answers `x = v`.
- **DuckDB moves a constant across a comparison and drops an overflow.** `SELECT i FROM t WHERE i + 127::TINYINT > 0`
  over a TINYINT `i = 1` returns the row, where `SELECT i + 127::TINYINT FROM t` raises `Overflow in addition of INT8`.
  DuckDB's `MoveConstantsRule` (expression rewriter) rewrites the filter to `i > -127`, which has no addition to
  overflow; with `SET disabled_optimizers = 'expression_rewriter'` the filter raises. Inside DuckDB, for integer
  comparisons only. No DECIDE check depends on an integer overflow in a filter: they compute in DOUBLE.
- **HiGHS on a query-wide absolute loss.** `DECIDE per (): center(REAL) ... MINIMIZE SUM(ABS(center - v))` gives the
  solver one shared column and two rows per data row (`t >= center - v`, `t >= v - center`), the standard model. HiGHS
  solves it in 247 s at 100,000 rows and 998 s at 200,000, quadratic in the rows, with model build at 4 to 9 ms; Gurobi
  solves the same model in 0.4 and 0.8 s, and direct solve answers in 0.02 s
  (`benchmark/decide/direct_solve/queries/a2_abs_global.sql`). The keyed form, one column per supplier, takes HiGHS
  3 to 70 s from 100,000 to 800,000 rows. Inside HiGHS's solve, on a column that appears in every row.

Resolved behavior is documented by its owning `done.md`.
