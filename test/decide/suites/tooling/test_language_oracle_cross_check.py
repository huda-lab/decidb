"""The language oracle against the hand-built model of each when/var/obj case.

Each raw case of the when/var/obj family (the ``CASES`` tables of the nine modules below, oracle.md §3.10) holds the
hand-built oracle model of its query. ``READINGS`` states each case's query in the constructors of
``testkit/oracle/language.py``: the names of the data query's columns, the decisions, the clauses and the objective. A
reading states the query, not the hand-built model. The test solves both models over the case's rows and asserts that
their optima agree, so the hand-built models and the language oracle check each other. ``left_out`` is an objective
constant that a hand-built model leaves out on purpose. No DeciDB query runs.
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from suites.language.declarations import test_multiple_decisions as multiple_decisions
from suites.language.declarations import test_real_type as real_type
from suites.language.objectives import test_coefficient_arithmetic as coefficient_arithmetic
from suites.language.objectives import test_minimize as minimize
from suites.language.objectives import test_when as when_objective
from suites.language.scopes import test_when_aggregate_constraint as when_aggregate_constraint
from suites.language.scopes import test_when_compound as when_compound
from suites.language.scopes import test_when_grammar as when_grammar
from suites.language.scopes import test_when_per_row_constraint as when_per_row_constraint
from testkit.oracle.language import AnrModel, Col, Decision, Objective, Scope, Var, clause, eq, ge, le, reduce
from testkit.oracle.model import ObjSense, SolverStatus, VarType
from testkit.oracle.tolerance import ORACLE_GAP

MODULES = (
    when_compound,
    when_aggregate_constraint,
    when_grammar,
    when_per_row_constraint,
    when_objective,
    coefficient_arithmetic,
    minimize,
    multiple_decisions,
    real_type,
)
CASES = [case for module in MODULES for case in module.CASES]


@dataclass(frozen=True)
class Reading:
    """A case's query in the language oracle's constructors."""

    columns: tuple[str, ...]  # the data query's columns, in its order
    decisions: tuple[Decision, ...]
    clauses: tuple[Scope, ...]
    objective: Objective
    left_out: float = 0.0  # an objective constant the hand-built model leaves out


X, Y, Z, S, W = (Var(name) for name in "xyzsw")
BOOL = Decision("x", var_type=VarType.BINARY)
INT = Decision("x", var_type=VarType.INTEGER)
REAL = Decision("x", var_type=VarType.CONTINUOUS)

PRICE, QUANTITY, DISCOUNT = Col("l_extendedprice"), Col("l_quantity"), Col("l_discount")
LINE = ("l_orderkey", "l_linenumber", "l_extendedprice", "l_quantity")
FLAGGED = LINE + ("l_returnflag",)
VALUES = Col("val")


def total(expr, **scope):
    """``sum([when c] [per K]: expr) [by (...)]``."""
    return reduce("sum", expr, **scope)


def flag(value: str):
    """``l_returnflag = <value>``."""
    return lambda row: row["l_returnflag"] == value


MAX_PRICE = Objective(ObjSense.MAXIMIZE, total(X * PRICE))
QUANTITY_100 = clause(le(total(X * QUANTITY), 100))
AT_MOST_ONE = clause(le(total(X), 1))

READINGS = {
    # scopes/test_when_compound.py
    "test_when_compound_and_aggregate": Reading(
        FLAGGED + ("l_linestatus",),
        (BOOL,),
        (
            clause(
                le(total(X * QUANTITY), 50),
                when=lambda row: row["l_returnflag"] == "R" and row["l_linestatus"] == "F",
            ),
        ),
        MAX_PRICE,
    ),
    "test_when_compound_or_aggregate": Reading(
        FLAGGED,
        (BOOL,),
        (clause(le(total(X * QUANTITY), 100), when=lambda row: row["l_returnflag"] in ("R", "A")),),
        MAX_PRICE,
    ),
    "test_when_compound_and_perrow": Reading(
        FLAGGED,
        (BOOL,),
        (
            clause(le(X, 0), when=lambda row: row["l_returnflag"] == "N" and row["l_quantity"] > 30),
            QUANTITY_100,
        ),
        MAX_PRICE,
    ),
    "test_when_compound_and_objective": Reading(
        FLAGGED + ("l_discount",),
        (BOOL,),
        (QUANTITY_100,),
        Objective(
            ObjSense.MAXIMIZE,
            total(X * PRICE),
            when=lambda row: row["l_returnflag"] == "R" and row["l_discount"] >= 0.06,
        ),
    ),
    "test_when_compound_or_perrow": Reading(
        LINE + ("l_discount",),
        (BOOL,),
        (
            clause(eq(X, 1), when=lambda row: row["l_discount"] >= 0.09 or row["l_quantity"] < 3),
            clause(le(total(X * QUANTITY), 5000)),
        ),
        MAX_PRICE,
    ),
    # scopes/test_when_aggregate_constraint.py
    "test_when_aggregate_string_equality": Reading(
        FLAGGED, (BOOL,), (clause(le(total(X * QUANTITY), 100), when=flag("R")),), MAX_PRICE
    ),
    "test_when_multiple_categories": Reading(
        FLAGGED,
        (BOOL,),
        (clause(le(total(X * QUANTITY), 50), when=flag("R")), clause(le(total(X * QUANTITY), 80), when=flag("A"))),
        MAX_PRICE,
    ),
    "test_when_all_rows_match": Reading(
        LINE, (BOOL,), (clause(le(total(X * QUANTITY), 100), when=lambda row: row["l_quantity"] > 0),), MAX_PRICE
    ),
    "test_when_mixed_conditional_and_unconditional": Reading(
        FLAGGED,
        (BOOL,),
        (clause(le(total(X * QUANTITY), 50), when=flag("R")), clause(le(total(X), 20))),
        MAX_PRICE,
    ),
    "test_when_aggregate_constant_coeff": Reading(
        ("c_custkey", "c_acctbal", "c_mktsegment"),
        (BOOL,),
        (clause(le(total(X * 10), 200), when=lambda row: row["c_mktsegment"] == "AUTOMOBILE"),),
        Objective(ObjSense.MAXIMIZE, total(X * Col("c_acctbal"))),
    ),
    # scopes/test_when_grammar.py
    "test_when_paren_not_constraint": Reading(
        ("id", "val", "w"),
        (BOOL,),
        (clause(le(total(X * VALUES, when=lambda row: not row["w"]), 8)),),
        Objective(ObjSense.MAXIMIZE, total(X * VALUES)),
    ),
    "test_when_paren_eq_constraint": Reading(
        ("id", "val", "tier"),
        (BOOL,),
        (clause(le(total(X * VALUES, when=lambda row: row["tier"] == "high"), 8)),),
        Objective(ObjSense.MAXIMIZE, total(X * VALUES)),
    ),
    "test_when_paren_arith_constraint": Reading(
        ("id", "val", "a", "b"),
        (BOOL,),
        (clause(le(total(X * VALUES, when=lambda row: row["a"] + row["b"] > 5), 8)),),
        Objective(ObjSense.MAXIMIZE, total(X * VALUES)),
    ),
    "test_when_paren_not_objective": Reading(
        ("id", "val", "w"),
        (BOOL,),
        (AT_MOST_ONE,),
        Objective(ObjSense.MAXIMIZE, total(X * VALUES), when=lambda row: not row["w"]),
    ),
    "test_when_paren_eq_objective": Reading(
        ("id", "val", "tier"),
        (BOOL,),
        (AT_MOST_ONE,),
        Objective(ObjSense.MAXIMIZE, total(X * VALUES), when=lambda row: row["tier"] == "high"),
    ),
    "test_when_paren_arith_objective": Reading(
        ("id", "val", "a", "b"),
        (BOOL,),
        (AT_MOST_ONE,),
        Objective(ObjSense.MAXIMIZE, total(X * VALUES), when=lambda row: row["a"] + row["b"] > 5),
    ),
    # scopes/test_when_per_row_constraint.py
    "test_when_row_force_zero": Reading(FLAGGED, (BOOL,), (clause(le(X, 0), when=flag("N")), QUANTITY_100), MAX_PRICE),
    "test_when_row_force_select": Reading(
        LINE + ("l_discount",),
        (BOOL,),
        (clause(eq(X, 1), when=lambda row: row["l_discount"] >= 0.09), clause(le(total(X * QUANTITY), 5000))),
        MAX_PRICE,
    ),
    "test_when_row_all_match": Reading(
        ("ps_partkey", "ps_availqty"),
        (INT,),
        (clause(le(X, 3), when=lambda row: row["ps_availqty"] > 0), clause(le(total(X), 50))),
        Objective(ObjSense.MAXIMIZE, total(X * Col("ps_availqty"))),
    ),
    "test_when_row_real": Reading(
        ("l_orderkey", "l_linenumber", "l_returnflag", "l_extendedprice"),
        (REAL,),
        (clause(le(X, 10), when=flag("N")), clause(le(total(X), 30))),
        MAX_PRICE,
    ),
    # objectives/test_when.py
    "test_when_objective_maximize": Reading(
        FLAGGED, (BOOL,), (QUANTITY_100,), Objective(ObjSense.MAXIMIZE, total(X * PRICE), when=flag("R"))
    ),
    "test_when_objective_minimize": Reading(
        FLAGGED,
        (BOOL,),
        (clause(ge(total(X), 50)),),
        Objective(ObjSense.MINIMIZE, total(X * QUANTITY), when=flag("A")),
    ),
    "test_when_objective_all_match": Reading(
        LINE,
        (BOOL,),
        (QUANTITY_100,),
        Objective(ObjSense.MAXIMIZE, total(X * PRICE), when=lambda row: row["l_quantity"] > 0),
    ),
    "test_when_constraint_and_objective_same_condition": Reading(
        FLAGGED,
        (BOOL,),
        (clause(le(total(X * QUANTITY), 50), when=flag("R")),),
        Objective(ObjSense.MAXIMIZE, total(X * PRICE), when=flag("R")),
    ),
    "test_when_constraint_and_objective_different_conditions": Reading(
        FLAGGED,
        (BOOL,),
        (clause(le(total(X * QUANTITY), 100), when=flag("A")),),
        Objective(ObjSense.MAXIMIZE, total(X * PRICE), when=flag("R")),
    ),
    "test_when_objective_with_unconditional_constraint": Reading(
        FLAGGED,
        (BOOL,),
        (QUANTITY_100, clause(le(X, 1))),
        Objective(ObjSense.MAXIMIZE, total(X * PRICE), when=flag("R")),
    ),
    # objectives/test_coefficient_arithmetic.py
    "test_q03_complex_coeffs": Reading(
        ("l_orderkey", "l_extendedprice", "l_discount", "l_tax"),
        (BOOL,),
        (clause(le(total(X * (PRICE * (1 - DISCOUNT) * (1 + Col("l_tax")))), 50000)),),
        Objective(ObjSense.MAXIMIZE, total(X)),
    ),
    "test_objective_with_constant_offset": Reading(
        ("c_custkey", "c_acctbal"),
        (BOOL,),
        (clause(le(total(X), 5)),),
        Objective(ObjSense.MAXIMIZE, total(X * Col("c_acctbal")) + 100),
        left_out=100.0,
    ),
    "test_objective_with_scalar_multiplier": Reading(
        ("c_custkey", "c_acctbal"),
        (BOOL,),
        (clause(le(total(X), 5)),),
        Objective(ObjSense.MAXIMIZE, 2 * total(X * Col("c_acctbal"))),
    ),
    # objectives/test_minimize.py
    "test_q09_minimize_cost": Reading(
        ("s_suppkey", "s_acctbal"),
        (BOOL,),
        (clause(ge(total(X), 10)),),
        Objective(ObjSense.MINIMIZE, total(X * Col("s_acctbal"))),
    ),
    "test_min_cost_supplier": Reading(
        ("ps_partkey", "ps_suppkey", "ps_supplycost", "ps_availqty"),
        (BOOL,),
        (clause(ge(total(X * Col("ps_availqty")), 1000)),),
        Objective(ObjSense.MINIMIZE, total(X * Col("ps_supplycost"))),
    ),
    "test_minimize_count": Reading(
        LINE, (BOOL,), (clause(ge(total(X * PRICE), 50000)),), Objective(ObjSense.MINIMIZE, total(X))
    ),
    # declarations/test_multiple_decisions.py
    "test_two_variables_separate_constraints": Reading(
        LINE,
        (BOOL, Decision("y", var_type=VarType.INTEGER)),
        (QUANTITY_100, clause(le(Y, 5)), clause(le(total(Y), 20))),
        MAX_PRICE,
    ),
    "test_two_boolean_variables": Reading(
        LINE,
        (BOOL, Decision("y", var_type=VarType.BINARY)),
        (QUANTITY_100, clause(le(total(Y * QUANTITY), 200))),
        Objective(ObjSense.MAXIMIZE, total(X * PRICE + Y * QUANTITY)),
    ),
    "test_integer_real_paired": Reading(
        ("id", "val_a", "val_b"),
        (INT, Decision("y", var_type=VarType.CONTINUOUS)),
        (clause(le(X, 5)), clause(le(Y, 10)), clause(le(total(X + Y), 20))),
        Objective(ObjSense.MAXIMIZE, total(X * Col("val_a") + Y * Col("val_b"))),
    ),
    "test_three_decide_variables": Reading(
        ("id", "a", "b", "c", "val_a", "val_b", "val_c"),
        (BOOL, Decision("y", var_type=VarType.INTEGER), Decision("z", var_type=VarType.CONTINUOUS)),
        (
            clause(le(total(X), 3)),
            clause(le(Y, 5)),
            clause(le(Z, 10.0)),
            clause(le(total(X * Col("a") + Y * Col("b") + Z * Col("c")), 100)),
        ),
        Objective(ObjSense.MAXIMIZE, total(X * Col("val_a") + Y * Col("val_b") + Z * Col("val_c"))),
    ),
    "test_mixed_types_same_aggregate_term": Reading(
        ("id", "col_a", "col_b", "val_x", "val_y"),
        (BOOL, Decision("y", var_type=VarType.CONTINUOUS)),
        (clause(le(Y, 10)), clause(le(total(X * Col("col_a") + Y * Col("col_b")), 50))),
        Objective(ObjSense.MAXIMIZE, total(X * Col("val_x") + Y * Col("val_y"))),
    ),
    # declarations/test_real_type.py
    "test_real_basic": Reading(LINE, (REAL,), (clause(le(total(X * QUANTITY), 500)),), MAX_PRICE),
    "test_real_with_bounds": Reading(
        ("l_orderkey", "l_linenumber", "l_extendedprice"),
        (REAL,),
        (clause(le(X, 5)), clause(le(total(X * PRICE), 50000))),
        MAX_PRICE,
    ),
    "test_real_mixed": Reading(
        LINE,
        (Decision("s", var_type=VarType.BINARY), Decision("w", var_type=VarType.CONTINUOUS)),
        (clause(le(total(S * QUANTITY), 50)), clause(le(W, 10))),
        Objective(ObjSense.MAXIMIZE, total(S * PRICE + W * QUANTITY)),
    ),
    "test_real_with_when": Reading(
        FLAGGED, (REAL,), (clause(le(total(X * QUANTITY), 100), when=flag("R")), clause(le(X, 10))), MAX_PRICE
    ),
    "test_real_minimize": Reading(
        LINE,
        (REAL,),
        (clause(le(X, 100)), clause(ge(total(X), 10))),
        Objective(ObjSense.MINIMIZE, total(X * PRICE)),
    ),
    "test_real_with_per": Reading(
        LINE,
        (REAL,),
        (clause(le(total(X * QUANTITY, by=("l_orderkey",)), 50), per=("l_orderkey",)),),
        MAX_PRICE,
    ),
}


def test_every_reading_names_a_case():
    assert sorted(READINGS) == sorted(case.id for case in CASES)


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.id)
def test_the_language_oracle_finds_the_hand_built_optimum(case, duckdb_conn, oracle_solver, record_property):
    reading = READINGS[case.id]
    data = duckdb_conn.execute(case.data_sql).fetchall()
    oracle_solver.create_model(case.label)
    case.model(oracle_solver, data)
    hand = oracle_solver.solve()
    rows = [dict(zip(reading.columns, row)) for row in data]
    language = AnrModel(rows, reading.decisions).solve(oracle_solver, reading.clauses, reading.objective)
    record_property("identical", hand.objective_value == language.objective)
    assert (hand.status, language.status) == (SolverStatus.OPTIMAL, SolverStatus.OPTIMAL)
    gap = hand.objective_value + reading.left_out - language.objective
    assert abs(gap) <= ORACLE_GAP, f"hand {hand.objective_value} + {reading.left_out}, language {language.objective}"
