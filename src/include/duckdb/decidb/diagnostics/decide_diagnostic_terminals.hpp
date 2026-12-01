//===----------------------------------------------------------------------===//
//                         DeciDB
//
// duckdb/decidb/diagnostics/decide_diagnostic_terminals.hpp
//
// The two failure terminals of DIAGNOSE, one function each. The router (decide_router.hpp) names the terminal; the
// operator calls it and hands the finding off.
//
//===----------------------------------------------------------------------===//

#pragma once

#include "duckdb/decidb/diagnostics/decide_diagnostic.hpp"
#include "duckdb/decidb/solver/ilp_solver.hpp"

namespace duckdb {

//! The model input and column space as assembly left them — before a single Big-M or McCormick constant was derived
//! — plus the scoped bounds the column box enforces, whose rows only a repair model carries. Retained only under
//! `DIAGNOSE`, so the infeasible terminal can formulate a *second* model against the widened box a repair searches
//! in, instead of re-using constants that were derived against the narrower box the solved model declares.
struct ElasticFormulation {
	SolverInput input;
	VarIndexer var_indexer;
};

//! The unbounded terminal: the diagnosis of an unbounded `result` from its ray; the outcome alone when the engine names
//! no decision. `var_labels` and `var_is_aux` name each decision, `var_declarations` and `var_bound_lhs` quote a user
//! decision's declaration and the left side of a bound on it.
DecideDiagnostic UnboundedTerminal(const SolverResult &solve_result, const VarIndexer &var_indexer,
                                   const vector<string> &var_labels, const vector<bool> &var_is_aux,
                                   const vector<string> &var_declarations, const vector<string> &var_bound_lhs);

//! The infeasible terminal: formulate the repair model from `elastic` against the widened box, solve it on `backend`
//! under `diagnostic_solve_options`, and read the least-change repair off it; the outcome alone when there is none.
//! `backend` is the one the primary solve ran on, named at plan time. `negate_objective`: the query says MAXIMIZE.
DecideDiagnostic InfeasibleTerminal(ClientContext &context, const ElasticFormulation &elastic,
                                    const vector<string> &var_labels, const vector<bool> &var_is_aux,
                                    SolverBackend backend, const SolveModelOptions &diagnostic_solve_options,
                                    bool negate_objective);

} // namespace duckdb
