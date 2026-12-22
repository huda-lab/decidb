"""Tests for the type of a DECIDE declaration: it is mandatory, and it is written ``x INT`` or ``x(INT)``.

Covers:
  - both spellings, in both clause orders and under every key form, judged against every assignment
  - one list that mixes the spellings, the types and the keys
  - a declaration with no type, a type DECIDE does not have, and a word after the type are parser errors
  - ordinary SQL still aliases a column with a type's name

Cites: guide §2, D50, D94.
"""

import pytest

from suites.language.scope_cases import answer
from testkit.judge.alignment import by_template
from testkit.judge.answer import judge_against_oracle, judge_rows
from testkit.oracle.model import ObjSense, VarType

#: id, g, w.
_ROWS = [(1, 1, 3), (2, 1, -1), (3, 2, 1)]
_FROM = f"FROM (VALUES {', '.join(map(str, _ROWS))}) t(id, g, w)"


@pytest.mark.parametrize("spelling", ["x BOOL", "x bool", "x(BOOL)"])
@pytest.mark.parametrize("split", [True, False], ids=["split", "single_block"])
@pytest.mark.parametrize(
    "key, classes",
    [("", [0, 1, 2]), ("per row: ", [0, 1, 2]), ("per g: ", [0, 0, 1]), ("per (): ", [0, 0, 0])],
    ids=["none", "row", "keyed", "query"],
)
def test_each_spelling_declares_the_decision(decidb_cli, key, classes, split, spelling):
    """At most two of the three rows are chosen: rows 1 and 3 per row, the two rows of g = 1 per ``g``. A query-wide
    decision, which no reducer reads, takes 1 on every row. So a key the spelling dropped shows in the answer."""
    decide = f"DECIDE {key}{spelling}"
    source = f"{decide} {_FROM}" if split else f"{_FROM} {decide}"
    query_wide = key == "per (): "
    model = "x <= 1 MAXIMIZE x" if query_wide else "sum(x) <= 2 MAXIMIZE sum(w * x)"
    judge_rows(
        answer(decidb_cli, f"SELECT id, x {source} SUCH THAT {model} ORDER BY id"),
        {f"x{i}": range(2) for i in range(3)},
        lambda a: (query_wide or sum(a.values()) <= 2)
        and all(a[f"x{i}"] == a[f"x{j}"] for i in range(3) for j in range(3) if classes[i] == classes[j]),
        lambda a: a["x0"] if query_wide else sum(row[2] * a[f"x{i}"] for i, row in enumerate(_ROWS)),
        maximize=True,
    )


def test_one_list_mixes_the_spellings(decidb_cli, oracle_solver):
    """``x BOOL, per g: y(INT), per (): z REAL``: each declarator keeps its own type and key."""
    rows, cols = decidb_cli.execute(f"""
        SELECT id, x, y, z DECIDE x BOOL, per g: y(INT), per (): z REAL {_FROM}
        SUCH THAT y <= 2.5 AND z <= 1.5
        MAXIMIZE sum(x) + sum(y) + z ORDER BY id""")
    oracle_solver.create_model("mixed_type_spellings")
    for i in range(3):
        oracle_solver.add_variable(f"x_{i}", VarType.BINARY)
        oracle_solver.add_variable(f"y_{i}", VarType.INTEGER, ub=2.5)
        oracle_solver.add_variable(f"z_{i}", VarType.CONTINUOUS, ub=1.5)
        # one z, in each row's copy
        if i:
            oracle_solver.add_constraint({f"z_{i}": 1.0, "z_0": -1.0}, "=", 0.0, name=f"one_z_{i}")
    objective = {f"{name}_{i}": 1.0 for name in "xy" for i in range(3)}
    oracle_solver.set_objective({**objective, "z_0": 1.0}, ObjSense.MAXIMIZE)
    judge_against_oracle(
        rows, cols, oracle_solver.solve(), by_template({"x": "x_{row}", "y": "y_{row}", "z": "z_{row}"})
    )


@pytest.mark.parametrize("split", [True, False], ids=["split", "single_block"])
@pytest.mark.parametrize(
    "declared, at, word",
    [
        ("x", "x", "decision 'x' has no type"),
        ("per g: x", "x", "decision 'x' has no type"),
        ("x, y INT", "x", "decision 'x' has no type"),
        ("x INTEGER", "INTEGER", "syntax error"),
        ("x(INTEGER)", "INTEGER", "syntax error"),
        ("x INT y INT", "y", "syntax error"),
        ("t.x INT", ".x", "syntax error"),
    ],
)
def test_a_declaration_with_no_type_is_refused(decidb_cli, declared, at, word, split):
    """A missing type is reported at the name; a word that is no type, and one after the type, where it stands."""
    source = f"DECIDE {declared} {_FROM}" if split else f"{_FROM} DECIDE {declared}"
    at = declared[declared.index(at) :]
    decidb_cli.assert_error_at(f"SELECT id {source} SUCH THAT x <= 1", kind="Parser Error", at=at, word=word)


def test_a_type_name_still_aliases_a_column(decidb_cli):
    """Outside a declaration ``bool`` after an expression is its alias, in the ``SELECT`` list of a DECIDE query
    too."""
    rows, cols = decidb_cli.execute(f"SELECT id bool, x {_FROM} DECIDE x BOOL SUCH THAT x >= 1 ORDER BY id")
    assert (cols, rows) == (["bool", "x"], [(1, 1), (2, 1), (3, 1)])
