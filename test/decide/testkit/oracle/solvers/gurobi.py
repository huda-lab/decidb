"""The Gurobi replay: build a recorded model in gurobipy, solve it and read the result back.

It is the only module of the kit that imports gurobipy, and it does so inside its functions, so the kit imports where
gurobipy is not installed. ``REPLAY_NAME`` and ``REPLAY_DIGEST`` are the replay's part of a content key
(``testkit/oracle/model.py``). The digest is the sha256 of this file's text, so any edit to the file, a comment
included, keys every model anew and the next run solves each one again.
"""

from __future__ import annotations

import functools
import hashlib
from pathlib import Path
from typing import Final

from testkit.oracle.model import (
    Coefficients,
    Constraint,
    IndicatorConstraint,
    LinearConstraint,
    LinearObjective,
    ModelObjective,
    ObjSense,
    QuadraticCoefficients,
    QuadraticConstraint,
    QuadraticObjective,
    RecordedModel,
    SolverResult,
    SolverStatus,
    SolveSettings,
    VarType,
)

#: The replay's name in a content key: a second replay never shares an entry with this one.
REPLAY_NAME: Final = "gurobi"
#: The sha256 of this file's text, read once at import: an edit to the replay keys every model anew.
REPLAY_DIGEST: Final[str] = hashlib.sha256(Path(__file__).read_text(encoding="utf-8").encode()).hexdigest()

# Maps our VarType to Gurobi variable type constants.
_GUROBI_VTYPE = {
    VarType.BINARY: "B",
    VarType.INTEGER: "I",
    VarType.CONTINUOUS: "C",
}


@functools.cache
def _gurobipy_available() -> bool:
    """Whether gurobipy imports in this process, tried once.

    The cache sits on this module function rather than on a method, whose cache would key on each backend and keep it
    alive for the whole process.
    """
    try:
        import gurobipy  # noqa: F401
    except ImportError:
        return False
    return True


class GurobiBackend:
    """Solves a ``RecordedModel`` in gurobipy, with the calls and in the order the oracle's Gurobi wrapper made them.

    It adds every variable, then every constraint in call order, then the objective. Gurobi applies pending changes at
    ``update()``, columns in ``addVar`` order and rows in ``addConstr`` order, and keeps linear, quadratic and general
    constraints in lists of their own, so this builds the model a test's interleaved calls built.
    """

    name = REPLAY_NAME
    digest = REPLAY_DIGEST

    def available(self) -> bool:
        """Whether this process can solve a model: gurobipy imports. A licence is checked only when a solve starts."""
        return _gurobipy_available()

    def require(self) -> None:
        """Raise ImportError, saying how to install it, when gurobipy cannot be imported."""
        try:
            import gurobipy  # noqa: F401
        except ImportError as exc:
            raise ImportError(
                "gurobipy is required for the DECIDE oracle. "
                "Install it with: pip install 'gurobipy>=12.0' "
                "(requires a valid Gurobi license)."
            ) from exc

    def solve(self, model: RecordedModel, settings: SolveSettings) -> SolverResult:
        """Build ``model`` in a fresh Gurobi environment, solve it within the time limit and read the result.

        A missing or expired licence raises gurobipy's ``GurobiError`` when the environment starts.
        """
        import gurobipy as gp

        env = gp.Env(empty=True)
        env.setParam("OutputFlag", 0)
        env.start()
        grb = gp.Model(model.name, env=env)
        try:
            columns = [_add_variable(gp, grb, variable) for variable in model.variables]
            for constraint in model.constraints:
                _add_constraint(gp, grb, columns, constraint)
            if model.objective is not None:
                _set_objective(gp, grb, columns, model.objective)
            if _has_quadratic_terms(model):
                grb.Params.NonConvex = 2
            grb.setParam("TimeLimit", settings.time_limit)
            grb.update()
            status = _optimize(gp, grb)
            obj_val = None
            var_vals = {}
            if status == SolverStatus.OPTIMAL:
                # Each name's newest column, at the name's first position, as the wrapper's name map held them.
                named = {variable.name: column for variable, column in zip(model.variables, columns)}
                obj_val = grb.objVal
                var_vals = {name: column.X for name, column in named.items()}
            return SolverResult(status=status, objective_value=obj_val, variable_values=var_vals)
        finally:
            grb.dispose()
            env.dispose()


def _add_variable(gp, grb, variable):
    """Add one column, with the default upper bound when the variable has none: 1 for BINARY, infinity otherwise."""
    ub = variable.ub
    if ub is None:
        ub = 1.0 if variable.var_type == VarType.BINARY else gp.GRB.INFINITY
    return grb.addVar(lb=variable.lb, ub=ub, vtype=_GUROBI_VTYPE[variable.var_type], name=variable.name)


def _add_constraint(gp, grb, columns: list, constraint: Constraint) -> None:
    """Add one constraint, of whichever kind, with its label as the row's name."""
    match constraint:
        case LinearConstraint(terms=terms, sense=sense, rhs=rhs, label=label):
            grb.addConstr(_bound(_linear(gp, columns, terms), sense, rhs), name=label)
        case QuadraticConstraint(linear=linear, quadratic=quadratic, sense=sense, rhs=rhs, label=label):
            grb.addQConstr(_bound(_quadratic(gp, columns, linear, quadratic), sense, rhs), name=label)
        case IndicatorConstraint(indicator=indicator, value=value, terms=terms, sense=sense, rhs=rhs, label=label):
            tc = _bound(_linear(gp, columns, terms), sense, rhs)
            grb.addGenConstrIndicator(columns[indicator], value, tc, name=label)


def _set_objective(gp, grb, columns: list, objective: ModelObjective) -> None:
    """Set the objective; a quadratic one also sets its constant, when it has one, as ``ObjCon``."""
    match objective:
        case LinearObjective(terms=terms, sense=sense):
            grb.setObjective(_linear(gp, columns, terms), _grb_sense(gp, sense))
        case QuadraticObjective(linear=linear, quadratic=quadratic, sense=sense, constant=constant):
            grb.setObjective(_quadratic(gp, columns, linear, quadratic), _grb_sense(gp, sense))
            if constant:
                grb.ObjCon = constant


def _linear(gp, columns: list, terms: Coefficients):
    """The ``LinExpr`` of linear terms."""
    expr = gp.LinExpr()
    for ref, coeff in terms:
        expr.add(columns[ref], coeff)
    return expr


def _quadratic(gp, columns: list, linear: Coefficients, quadratic: QuadraticCoefficients):
    """The ``QuadExpr`` of linear and quadratic terms."""
    expr = gp.QuadExpr()
    for ref, coeff in linear:
        expr.add(columns[ref] * coeff)
    for a, b, coeff in quadratic:
        expr.add(columns[a] * columns[b] * coeff)
    return expr


def _bound(expr, sense: str, rhs: float):
    """The temporary constraint ``expr <sense> rhs``, for the three senses the recorder accepts."""
    match sense:
        case "<=":
            return expr <= rhs
        case ">=":
            return expr >= rhs
        case "=":
            return expr == rhs


def _grb_sense(gp, sense: ObjSense) -> int:
    """Gurobi's constant for an objective sense."""
    return gp.GRB.MAXIMIZE if sense == ObjSense.MAXIMIZE else gp.GRB.MINIMIZE


def _has_quadratic_terms(model: RecordedModel) -> bool:
    """Whether the objective or a constraint has a quadratic term, which makes the replay set ``NonConvex`` to 2."""
    quadratic = [constraint for constraint in model.constraints if isinstance(constraint, QuadraticConstraint)]
    if isinstance(model.objective, QuadraticObjective):
        quadratic.append(model.objective)
    return any(part.quadratic for part in quadratic)


def _optimize(gp, grb) -> SolverStatus:
    """Optimize; when presolve cannot tell infeasible from unbounded, optimize again without dual reductions."""
    grb.optimize()
    presolve_blurred = grb.status == gp.GRB.INF_OR_UNBD
    if presolve_blurred:
        # Presolve dual reductions blur infeasible vs unbounded; Gurobi's
        # documented recipe is to disable them and re-solve, which yields
        # a definitive INFEASIBLE or UNBOUNDED status.
        grb.setParam("DualReductions", 0)
        grb.optimize()

    status_map = {
        gp.GRB.OPTIMAL: SolverStatus.OPTIMAL,
        gp.GRB.INFEASIBLE: SolverStatus.INFEASIBLE,
        gp.GRB.UNBOUNDED: SolverStatus.UNBOUNDED,
        gp.GRB.TIME_LIMIT: SolverStatus.TIME_LIMIT,
    }
    solver_status = status_map.get(grb.status, SolverStatus.ERROR)
    if solver_status == SolverStatus.ERROR and presolve_blurred:
        # A quadratic constraint's barrier cannot settle the blur even with dual reductions off. Say so
        # rather than calling it an error: the caller decides what else it knows.
        solver_status = SolverStatus.INF_OR_UNBD
    return solver_status
