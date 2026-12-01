//===----------------------------------------------------------------------===//
//                         DeciDB
//
// src/decidb/diagnostics/decide_diagnostic_terminals.cpp
//
// The two failure terminals of DIAGNOSE: the unbounded one and the infeasible one. Each takes what it reads as plain
// arguments, runs its engine (decide_diagnostic_engines.cpp) and returns the finding, or why there is none; the
// operator hands it off. They live apart from the engines, which stay free of the buffered rows and of the
// formulation stage: the unbounded terminal reads the rows and the infeasible one formulates the repair model.
//
//===----------------------------------------------------------------------===//

#include "duckdb/decidb/diagnostics/decide_diagnostic_terminals.hpp"
#include "duckdb/common/decide_numeric_policy.hpp"
#include "duckdb/decidb/diagnostics/decide_diagnostic_engines.hpp"
#include "duckdb/decidb/formulation/formulate_model.hpp"
#include "duckdb/decidb/formulation/ilp_linearization.hpp"
#include "duckdb/main/decide_number_warning.hpp"

#include <algorithm>
#include <cmath>

namespace duckdb {

//! Widen every column direction a diagnosis is allowed to loosen, so each is enforced
//! only by the loosenable row emitted beside it rather than by a bound that cannot move.
//!
//! The solved box carries three things (see `SolverInput::rigid_lower_bounds`): the
//! intrinsic domain, user bounds stage 05 folded, and implied tightenings
//! `DecidePropagateImpliedBounds` derived. The last two are each backed by a row the
//! elastic engine may loosen, so leaving them in place would pin the loosenable row behind
//! a bound that cannot move — the engine would report an edit that changes nothing.
//! `rigid_*` is exactly the intrinsic domain, which is what makes the test "is this
//! direction narrower than rigid?" the same as "is a loosenable row holding it?":
//! propagation only ever narrows, and stage 05's folding is re-opened in the snapshot.
//!
//! The widening is bounded, and it is bounded RELATIVE TO EACH COLUMN. Opening a direction
//! all the way is not an option: an unbounded column has no finite Big-M, so a formulation
//! against a fully open box does not lose precision, it refuses the query ("Bilinear term
//! requires a finite upper bound on variable 'x'"). But the amount to open by has to come
//! from the column itself and never from the model as a whole. One model-wide number
//! couples every column to the largest value anywhere in the query — a price-weighted row
//! drags an unrelated `x <= 5` out to 1e15, the Big-M derived from it follows, and the
//! elastic model stops being solvable for reasons that have nothing to do with `x`.
//! Scaling each column from its own bounds and row demands prevents an unrelated large
//! value elsewhere in the model from inflating its constants. A row may still require a
//! much larger widening than the column's current magnitude; that coupling is local and
//! semantic rather than model-wide.
static void OpenElasticColumnBox(SolverInput &input) {
	//! Headroom every loosenable direction gets, as a multiple of the column's own
	//! magnitude. It is the floor, not the whole answer: it covers a column whose repair
	//! target is not visible in any row — the bound behind an `ABS(x) >= 5`, where the
	//! rows are the construct's own links and carry no target of their own.
	constexpr double ELASTIC_WIDENING = 10.0;
	//! A coefficient at or below the solver's own small-value threshold is noise, and
	//! dividing by it would manufacture a demand of 1e18 from a rounding artefact.
	constexpr double NEGLIGIBLE_COEFFICIENT = 1e-9;

	// What each column would have to reach to satisfy a row on its own. `SUM(y) >= 100`
	// says a repair may need `y` out at 100, however small `y <= 2` looks beside it — and
	// that is the difference between reporting one edit the user can apply and reporting
	// two because the first could not go far enough. Divided by the coefficient, so a row
	// measured in price-weighted units states its demand in the column's units and not in
	// its own.
	vector<double> row_demand(input.num_decide_vars, 0.0);
	input.ForEachClauseRow([&](const EvaluatedConstraint &ec) {
		auto &records = ec.records;
		for (idx_t e = 0; e < records.Count(); e++) {
			double rhs = records.bounds[e];
			if (!std::isfinite(rhs) || rhs == 0.0) {
				continue;
			}
			for (idx_t t = records.term_begin[e]; t < records.term_begin[e + 1]; t++) {
				double coef = std::abs(records.coefficients[t]);
				if (coef <= NEGLIGIBLE_COEFFICIENT) {
					continue;
				}
				double demand = std::abs(rhs) / coef;
				if (std::isfinite(demand)) {
					row_demand[records.variables[t]] = std::max(row_demand[records.variables[t]], demand);
				}
			}
		}
	});

	for (idx_t var = 0; var < input.num_decide_vars; var++) {
		// A BOOLEAN's 0/1 domain is intrinsic and never widens: a "repair" that let an
		// indicator sit at 1.4 would be a repair of the encoding, not of the query. A pin
		// the user wrote on one is still loosenable — that direction is narrower than
		// rigid, so the clamp lands it back on the domain edge, exactly where the
		// re-emitted row takes over as its enforcer.
		bool is_bool = input.variable_types[var] == LogicalType::BOOLEAN;
		double rigid_lower = is_bool ? std::max(input.rigid_lower_bounds[var], 0.0) : input.rigid_lower_bounds[var];
		double rigid_upper = is_bool ? std::min(input.rigid_upper_bounds[var], 1.0) : input.rigid_upper_bounds[var];
		// The column's own magnitude, from whichever of its bounds are finite. Floored at
		// one so a column pinned at zero still has somewhere to move.
		double magnitude = 1.0;
		if (std::abs(input.lower_bounds[var]) < DECIDE_EFFECTIVE_INFINITY) {
			magnitude = std::max(magnitude, std::abs(input.lower_bounds[var]));
		}
		if (std::abs(input.upper_bounds[var]) < DECIDE_EFFECTIVE_INFINITY) {
			magnitude = std::max(magnitude, std::abs(input.upper_bounds[var]));
		}
		double room = std::max(ELASTIC_WIDENING * magnitude, row_demand[var]);
		if (input.lower_bounds[var] > rigid_lower) {
			input.lower_bounds[var] = std::max(rigid_lower, input.lower_bounds[var] - room);
		}
		if (input.upper_bounds[var] < rigid_upper) {
			input.upper_bounds[var] = std::min(rigid_upper, input.upper_bounds[var] + room);
		}
	}
}

//===--------------------------------------------------------------------===//
// The elastic model, as a formulation
//===--------------------------------------------------------------------===//

//! Formulate a second model against the widened box.
//!
//! A Big-M or a McCormick envelope is sound only for the box it was derived from, so an
//! elastic model that re-opens the box must re-derive them. That is why this runs the
//! same FormulateModel pass the solved model went through — `FormulateModel` is a pure
//! function of `SolverInput` plus a box, which is what makes running it twice
//! meaningful rather than merely possible.
//!
//! Each call starts from a fresh copy of `elastic`, so no rows or auxiliaries from the
//! solved formulation can leak into the repair formulation.
static SolverModel FormulateElasticModel(const ElasticFormulation &elastic, VarIndexer &out_var_indexer,
                                         vector<string> &out_global_labels) {
	SolverInput input = elastic.input;
	VarIndexer indexer = elastic.var_indexer;

	OpenElasticColumnBox(input);
	FormulateModel(input, FormulationBox::OfSolvedModel(input), indexer);

	// Same reconciliation the solved model gets before its build: the `<>` label channel
	// is a prefix of the global block, padded to its final length.
	D_ASSERT(input.global_variable_labels.size() <= input.num_global_vars);
	input.global_variable_labels.resize(input.num_global_vars);
	out_global_labels = input.global_variable_labels;

	// The decide-variable columns are settled by assembly and shared with the solved
	// model, so a repair reads back through the same labels. Only the global block may
	// differ, and only in length.
	D_ASSERT(indexer.global_block_start == elastic.var_indexer.global_block_start);

	SolverModel model = SolverModel::Build(input, indexer);
	out_var_indexer = std::move(indexer);
	return model;
}

//===--------------------------------------------------------------------===//
// The terminals
//===--------------------------------------------------------------------===//

DecideDiagnostic UnboundedTerminal(const SolverResult &solve_result, const VarIndexer &var_indexer,
                                   const vector<string> &var_labels, const vector<bool> &var_is_aux,
                                   const vector<string> &var_declarations, const vector<string> &var_bound_lhs) {
	UnboundedDiagnosisInput diag_input {solve_result, var_indexer,      var_labels,
	                                    var_is_aux,   var_declarations, var_bound_lhs};
	DecideDiagnostic diag = DiagnoseUnbounded(diag_input);
	// A valid diagnosis holds a finding (the builders in decide_diagnostic.cpp). Otherwise the engine named no
	// decision -- no ray, or one through a non-linear part or an auxiliary only -- and the outcome stands alone.
	if (diag.valid) {
		return diag;
	}
	return BuildOutcomeDiagnostic(solve_result.status == SolverStatus::INF_OR_UNBD ? "infeasible or unbounded"
	                                                                               : "unbounded");
}

DecideDiagnostic InfeasibleTerminal(ClientContext &context, const ElasticFormulation &elastic,
                                    const vector<string> &var_labels, const vector<bool> &var_is_aux,
                                    SolverBackend backend, const SolveModelOptions &diagnostic_solve_options,
                                    bool negate_objective) {
	auto diag_params = GetDecideDiagnosticParams(context);
	auto solve_diagnostic_model = [backend, diagnostic_solve_options](const SolverModel &m) {
		SolverResult result;
		try {
			result = SolvePreparedModel(m, backend, diagnostic_solve_options);
		} catch (const Exception &) {
			// The widened repair program is harder than the query's own. Treat a
			// backend load/solve failure as an unavailable diagnosis, but keep this
			// guard at the callback boundary: exceptions raised by our diagnosis
			// logic must still surface as bugs instead of being mislabeled as a
			// solver limitation. OTHER is a solve the backend could not finish: no
			// answer about the repair model, so the engine does not read it as "no repair".
			result.status = SolverStatus::OTHER;
		}
		return result;
	};

	// The repair model: formulated against the widened box rather than patched onto
	// the solved model's matrix, so its Big-M and McCormick constants describe the box
	// the repair actually searches instead of the narrower one the query solved in.
	DecideDiagnostic diag;
	SolverModel elastic_model;
	VarIndexer elastic_indexer;
	vector<string> elastic_global_labels;
	try {
		elastic_model = FormulateElasticModel(elastic, elastic_indexer, elastic_global_labels);
	} catch (const InvalidInputException &ex) {
		// The only thing the formulation raises by design: a construct the widened box
		// cannot express. Report it rather than turning the user's DIAGNOSE into an
		// error — or, worse, falling back to constants derived against the narrow box.
		// Deliberately NOT a catch-all: an InternalException is a bug in this pass and
		// has to surface as one.
		return BuildOutcomeDiagnostic("infeasible");
	}
	// The repair model is a solver-neutral model of this query too. The warning is said once, so this only speaks
	// for a number the solved model did not hold (a one-decision row it folded into a bound).
	if (ModelHoldsNumberOutOfRange(elastic_model)) {
		DecideNumberWarningState::Of(context).Say();
	}
	InfeasibleDiagnosisInput diag_input {
	    elastic_model, elastic_indexer,        var_labels,       var_is_aux, elastic_global_labels,
	    diag_params,   solve_diagnostic_model, negate_objective,
	};
	diag = DiagnoseInfeasible(diag_input);
	// The engine reads every status it gets: a solve it can do without (the tie-break, the
	// certificate of a printed amount) keeps the repair it already has. So a repair it
	// reports stands, whatever a solve on the way to it returned. Without one -- no loosening
	// restores feasibility, or a repair solve the backend could not finish or time out --
	// the outcome stands alone.
	if (diag.valid) {
		return diag;
	}
	return BuildOutcomeDiagnostic("infeasible");
}

} // namespace duckdb
