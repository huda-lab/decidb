# Testing

What the DECIDE tests cover and how they judge an answer. The Python suite is in `test/decide/` (how to run it:
`test/decide/README.md`), the C++ tests in `test/common/`, the sqllogic tests in `test/decidb/`.

| File | Holds |
|---|---|
| [design.md](design.md) | How the suite is built: where a test goes, the kit's layers, the oracle ladder, the cache, the judge and its twins, modes, tiers, the lists that check themselves, citations |
| [recipes.md](recipes.md) | For each kind of change, the files to touch, the test that fails until it is done, and the command |
| [oracle.md](oracle.md) | The oracle, the judge's API, fixtures, the cache, raw cases, adding a test step by step, the golden model dumps |
| [scope_suite.md](scope_suite.md) | The scoping language's suite (`per`, `when`, `by`): the scope oracle, the grid, the deck examples |
| [coverage.md](coverage.md) | Why each feature area is tested as it is |
| [inventory.md](inventory.md) | Generated: every folder of the suite, what it tests, and its files |
| [citations.md](citations.md) | Generated: per guide section, decision and stage, the tests that cite it, and what nothing cites |
| [todo.md](todo.md) | Open work on the suite |

Coverage of direct solve is in each rule's `done.md` under [../direct_solve/rules/](../direct_solve/rules/).

## How strongly a test checks

- **Oracle.** DeciDB's answer is judged against an oracle that reads no SQL (design.md § The oracle ladder): the
  language oracle, an enumeration, or a gurobipy model the test records. `judge_language`, `judge_rows` and
  `judge_assignment` check one value per class, every constraint and the optimum. `compare_solutions` checks the
  objective, and its strict twin checks every constraint of the oracle's model as well (design.md § The judge).
- **Two paths.** Direct solve against the solver, or one backend against the other: the paths agree, which does not
  show that either is right. A direct-solve rule's module also checks each answer against an oracle.
- **Constraints only.** The constraints hold and the result is not empty. Acceptable only for a query with no
  objective.
- **Error.** An invalid query is refused with the documented kind, at the documented place.
- **xfail.** A known defect or an unbuilt feature, kept so that the fix is noticed.

A hand-computed expected answer is not an oracle ([oracle.md](oracle.md) §1).

## Risk priorities for gaps

- **High:** an optimizer rewrite meeting another feature (`per` with a product of decisions, Big-M with `per`, a Q
  matrix with `per`); indexing of helper variables across linearizations; a boundary that could crash or hang.
- **Medium:** a documented feature with no test of its own; a plausible pair of features never tested together; an
  error path with no test.
- **Low:** unlikely edge cases; stress tests of structural limits; the wording of a message.

## Keeping this folder current

Before a change to a tested area, read its section of `coverage.md`, its recipe in `recipes.md` and the gaps in
`todo.md` and `citations.md`. After adding or moving a test module, regenerate both pages and commit them:

```bash
test/decide/.venv/bin/python test/decide/tools/inventory.py
```

```bash
test/decide/.venv/bin/python test/decide/tools/citations.py
```
