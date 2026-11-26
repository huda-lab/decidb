# Testing

What the DECIDE test suite covers and how it judges an answer. Tests live in `test/decide/` (Python, differential
against independent solvers) and `test/common/` (C++).

| File | Holds |
|---|---|
| [oracle.md](oracle.md) | How the suite works: the gurobipy oracle, comparison, fixtures, cache, markers, adding a test, and the golden model dumps |
| [scope_suite.md](scope_suite.md) | The scoping language's suite (`per`, `when`, `by`): the scope oracle, the 784-cell grid, deck examples 1–8, the removed-spelling scanner |
| [coverage.md](coverage.md) | What each feature area's tests cover, one section per area |
| [redesign.md](redesign.md) | The redesign of the Python suite: why, the target layout, the gates, the phases and the rulings |
| [todo.md](todo.md) | Open work on the suite: the phases of the redesign, and coverage gaps |

Coverage of direct solve is in each rule's `done.md` under [../direct_solve/rules/](../direct_solve/rules/).

## Feature areas

| Section of coverage.md | Feature | Key test files |
|---|---|---|
| Clause order | The two `DECIDE` clause positions (split / single-block) | `suites/language/sql_context/test_clause_order.py` |
| Variable types | BOOL / INT / REAL, multi-variable | `suites/language/declarations/` (`test_mandatory_type.py`, `test_real_type.py`, `test_multiple_decisions.py`), `suites/workloads/test_knapsack.py` |
| Keyed decisions | Keyed decisions (`DECIDE per K: x(TYPE)`) over joins | `suites/language/declarations/test_keyed_decisions.py` |
| Query-wide decisions | Query-wide decisions (`DECIDE per (): x(TYPE)`) | `suites/language/declarations/test_query_wide_decisions.py`, `suites/language/declarations/test_query_wide_beside_reducer.py` |
| Relation-qualified reducers | A reducer whose own key is a relation, `sum(per D: expr)` | `suites/language/reducers/test_inner_relation_key.py` |
| Constraint operators | `=`, `<`, `<=`, `>`, `>=`, `<>`, BETWEEN, IN; per-row vs aggregate | `suites/language/constraints/` |
| `when` | `when` in front of a constraint or the objective, and a reducer's own `when` | the `when` files of `suites/language/scopes/`, `suites/language/objectives/test_when.py`, `suites/language/reducers/test_inner_when.py` |
| `per` constraints and two-level objectives | `per K:` constraints and `outer(per k: inner(e) by (k))` | the `per` files of `suites/language/scopes/`, `suites/language/objectives/test_two_level_form.py` |
| MIN and MAX | MIN/MAX linearization (easy and hard directions, beside a `SUM`, two-level) | `suites/language/reducers/test_min_max.py`, `suites/language/objectives/test_two_level_form.py` |
| AVG | AVG (execution-time coefficient scaling) | `suites/language/reducers/test_avg.py` |
| ABS | ABS linearization | `suites/language/functions/test_abs.py` |
| Bilinear terms | `x * y` (McCormick for Bool × anything, Q-matrix otherwise) | `suites/language/functions/test_bilinear.py` |
| Quadratic programs | QP objectives, QCQP constraints | `suites/language/functions/test_quadratic_objectives.py`, `suites/language/functions/test_quadratic_constraints.py` |
| Subqueries | Scalar and correlated subqueries as a constraint's bound | `suites/language/constraints/test_uncorrelated_subquery.py`, `suites/language/constraints/test_correlated_subquery.py` |
| Errors | Parser errors, binder errors, infeasibility, solver-specific errors | `suites/messages/test_syntax_errors.py`, `test_semantic_errors.py`, `test_infeasible_and_unbounded.py`, `suites/pipeline/s07_solver/test_time_limit.py` |
| Edge cases and data shapes | Boundary conditions, data shapes, scale, JOIN sources, EXPLAIN plan, objective shapes | `suites/robustness/test_edge_cases.py`, `suites/workloads/test_large_scale.py`, `suites/language/sql_context/test_joins.py`, `suites/messages/test_explain.py`, `suites/language/objectives/test_minimize.py`, `suites/language/objectives/test_coefficient_arithmetic.py` |

## Coverage quality levels

- **oracle** (✓): DeciDB's output is compared with an independently formulated gurobipy model via `compare_solutions`,
  on both the objective and the decision vector (`identical`, or `optimal` for an alternate optimum at the same
  objective). It catches silent optimality bugs: wrong coefficients, wrong constraint direction, rewrite errors, Big-M
  encoding bugs. It does not check that DeciDB's answer obeys the constraints: an answer that breaks one and reaches
  the optimal objective passes as `optimal` (Phase 4 of [redesign.md](redesign.md) closes the gap).
- **scope oracle** (✓): the scope suites state rows, decisions and clauses to `suites.language.scope_oracle.ScopedModel` in plain
  Python; `judge_scoped` checks that the answer gives every class one value, satisfies every generated clause and
  matches the oracle's optimum. For shapes the scope oracle cannot state, `testkit/oracle/brute_force.py` enumerates every assignment.
  See [scope_suite.md](scope_suite.md).
- **constraint only**: checks that constraints hold and the result is non-empty, not optimality. Acceptable only for a
  pure feasibility query (no objective); a new correctness test uses an oracle.
- **xfail**: a known defect or an unbuilt feature, kept so the fix is detected.
- **error test**: an invalid query is rejected with the right message.

A hand-computed expected answer is not an oracle ([oracle.md](oracle.md) §1). Every correctness test states the same
problem independently, in gurobipy via `oracle_solver` and `compare_solutions`, or to `suites/language/scope_oracle.py` / `testkit/oracle/brute_force.py`. For a
non-linear objective, pass `decidb_objective_fn` to `compare_solutions`. The pattern is in [oracle.md](oracle.md) §7;
shared primitives are in `test/decide/testkit/oracle/encodings.py`.

## Risk priorities for gaps

- **High:** an optimizer rewrite interacting with another feature (`per` with bilinear, Big-M with `per`, a Q matrix
  with `per`); auxiliary-variable indexing across linearizations; a boundary condition that could crash or hang.
- **Medium:** a documented feature with no standalone test; an untested but plausible pair of features; an error path
  with no explicit test.
- **Low:** unlikely edge cases; stress tests of structural limits; error-message wording.

## Keeping this folder current

When a change touches a tested area, read its section of `coverage.md` and the gaps in `todo.md` first. After adding
tests, update the section; a closed gap leaves `todo.md` in the same change.
