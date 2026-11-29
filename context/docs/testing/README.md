# Testing

What the DECIDE test suite covers and how it judges an answer. Tests live in `test/decide/` (Python, differential
against independent solvers) and `test/common/` (C++).

| File | Holds |
|---|---|
| [design.md](design.md) | How the suite is built: the kit's layers, the oracle ladder, the judges, cases, modes, tiers, the lists that check themselves and the generated pages |
| [recipes.md](recipes.md) | What to touch for each kind of change (a construct, a rewrite, a rule, a backend, a mode, an error, a setting, a DIAGNOSE finding, a reducer), the test that fails until it is done, and the command |
| [oracle.md](oracle.md) | How the suite works: the gurobipy oracle, comparison, fixtures, cache, markers, adding a test, and the golden model dumps |
| [scope_suite.md](scope_suite.md) | The scoping language's suite (`per`, `when`, `by`): the scope oracle, the 784-cell grid, deck examples 1–8, the removed-spelling scanner |
| [coverage.md](coverage.md) | Why each feature area is tested as it is, one section per area |
| [inventory.md](inventory.md) | Generated: every folder of the suite, what it tests, and its files |
| [citations.md](citations.md) | Generated: per guide section, decision and stage, the tests that cite it, and what nothing cites |
| [redesign.md](redesign.md) | The redesign of the Python suite: why, the target layout, the gates, the phases and the rulings |
| [todo.md](todo.md) | Open work on the suite: the phases of the redesign, and coverage gaps |

Coverage of direct solve is in each rule's `done.md` under [../direct_solve/rules/](../direct_solve/rules/).

## Feature areas

Which tests cover what is [inventory.md](inventory.md), generated from the suite's folders and docstrings; which
guide sections, decisions and stages they pin, and which nothing pins, is [citations.md](citations.md), generated from
the tests' `Cites:` paragraphs and `cites=` records; [coverage.md](coverage.md) says why each area is tested as it is.
[recipes.md](recipes.md) says what to add for each kind of change.

## Coverage quality levels

- **oracle**: DeciDB's output is compared with an independently formulated gurobipy model via `compare_solutions`,
  on both the objective and the decision vector (`identical`, or `optimal` for an alternate optimum at the same
  objective). It catches silent optimality bugs: wrong coefficients, wrong constraint direction, rewrite errors, Big-M
  encoding bugs. It does not check that DeciDB's answer obeys the constraints: an answer that breaks one and reaches
  the optimal objective passes as `optimal` (Phase 4 of [redesign.md](redesign.md) closes the gap).
- **scope oracle**: the scope suites state rows, decisions and clauses to `testkit.cases.scoped.ScopedModel` in
  plain Python, with the constructors of `testkit/oracle/scoped.py`, and it solves and judges them through the language
  oracle, `testkit/oracle/language.py`; `judge_scoped` checks that the answer gives every class one value, satisfies
  every generated clause and matches the oracle's optimum. For shapes the scope statements cannot state,
  `testkit/oracle/brute_force.py` enumerates every assignment, and `judge_rows` judges the answer against it; the full
  language's statements, nested reducers and frames, are read by `judge_language` too. `compare_solutions`,
  `judge_rows` and `judge_language` (`testkit/judge/answer.py`) each tell the one judge what they checked and raise
  what they always raised. See [scope_suite.md](scope_suite.md).
- **constraint only**: checks that constraints hold and the result is non-empty, not optimality. Acceptable only for a
  pure feasibility query (no objective); a new correctness test uses an oracle.
- **xfail**: a known defect or an unbuilt feature, kept so the fix is detected.
- **error test**: an invalid query is rejected with the right message.

A hand-computed expected answer is not an oracle ([oracle.md](oracle.md) §1). Every correctness test states the same
problem independently, in gurobipy via `oracle_solver` and `compare_solutions`, or to `testkit/cases/scoped.py` / `testkit/oracle/brute_force.py`. For a
non-linear objective, pass `decidb_objective_fn` to `compare_solutions`. The pattern is in [oracle.md](oracle.md) §7;
shared primitives are in `test/decide/testkit/oracle/encodings.py`.

## Risk priorities for gaps

- **High:** an optimizer rewrite interacting with another feature (`per` with bilinear, Big-M with `per`, a Q matrix
  with `per`); auxiliary-variable indexing across linearizations; a boundary condition that could crash or hang.
- **Medium:** a documented feature with no standalone test; an untested but plausible pair of features; an error path
  with no explicit test.
- **Low:** unlikely edge cases; stress tests of structural limits; error-message wording.

## Keeping this folder current

When a change touches a tested area, read its section of `coverage.md`, its recipe in `recipes.md` and the gaps in
`todo.md` and `citations.md` first. After adding or moving tests, rerun both generators and commit their pages
(`test/decide/.venv/bin/python test/decide/tools/inventory.py` and
`test/decide/.venv/bin/python test/decide/tools/citations.py`), and update the section when the reason an area is
tested as it is changes; a closed gap leaves `todo.md` in the same change.
