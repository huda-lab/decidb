//===----------------------------------------------------------------------===//
//                         DeciDB
//
// src/decidb/formulation/ilp_linearization.cpp
//
// The lowering entry point and the global-auxiliary allocators every pass shares.
// The passes themselves live in the linearization_*.cpp siblings.
//
//===----------------------------------------------------------------------===//
#include "duckdb/decidb/formulation/ilp_linearization.hpp"
#include "duckdb/common/decide_numeric_policy.hpp"
#include "duckdb/common/exception.hpp"
#include "duckdb/decidb/formulation/ilp_linearization_internal.hpp"

namespace duckdb {

// The lowering passes live in linearization_bigm.cpp, linearization_minmax.cpp,
// linearization_not_equal.cpp and linearization_bilinear_abs.cpp; this file keeps
// the global-auxiliary allocators they share and the flat-column entry point.
using namespace decide_linearize; // NOLINT: internal DECIDE linearization helpers

// --- Global auxiliary creation ---------------------------------------------
// Every auxiliary column DeciDB introduces is created here. Both helpers exist so
// that a continuous auxiliary cannot be declared without stating the range of the
// expression it stands for: an infinite bound is reachable only through
// `AuxRange::lo_unbounded` / `hi_unbounded`, i.e. only on an end no contributing
// decision variable's box could derive. The two are separate because a range open
// on one side still boxes the other. A continuous auxiliary left free
// when its range was in fact derivable costs the root LP dearly — the simplex has
// no box to start from and crawls toward the answer one pivot at a time.

//! Append one continuous auxiliary column bounded by the family it reduces over.
//! Returns its flat column index.
idx_t decide_linearize::AddGlobalContinuousAux(SolverInput &input, const VarIndexer &indexer, const AuxRange &range) {
	idx_t aux_idx = indexer.global_block_start + input.num_global_vars;
	input.num_global_vars += 1;
	input.global_variable_types.push_back(LogicalType::DOUBLE);
	// Per side. An auxiliary over `x >= 0` with no ceiling is emitted `[0, 1e30]`,
	// not `[-1e30, 1e30]`: the floor was derived, and throwing it away because the
	// ceiling was not is a box given up for nothing.
	input.global_lower_bounds.push_back(range.lo_unbounded ? -DECIDE_SOLVER_INFINITY : range.lo);
	input.global_upper_bounds.push_back(range.hi_unbounded ? DECIDE_SOLVER_INFINITY : range.hi);
	return aux_idx;
}

//! Append one binary auxiliary column. Its [0,1] box comes from the domain, so it
//! needs no range.
idx_t decide_linearize::AddGlobalBinaryAux(SolverInput &input, const VarIndexer &indexer) {
	idx_t aux_idx = indexer.global_block_start + input.num_global_vars;
	input.num_global_vars += 1;
	input.global_variable_types.push_back(LogicalType::BOOLEAN);
	input.global_lower_bounds.push_back(0.0);
	input.global_upper_bounds.push_back(1.0);
	return aux_idx;
}

//===--------------------------------------------------------------------===//
// Lowering: constructs the chosen backend cannot state
//===--------------------------------------------------------------------===//

//! The bilinear link whose auxiliary is decision `v` (`w = b * x`), or null.
static const BilinearLinkSpec *BilinearLinkOf(const SolverInput &input, idx_t v) {
	for (const auto &link : input.bilinear_links) {
		if (link.aux_idx == v) {
			return &link;
		}
	}
	return nullptr;
}

//! The box of one flat column, in the coordinates every construct emits in. Mirrors
//! what `SolverModel::Build` will expand into `col_lower` / `col_upper`, and must:
//! a Big-M derived from a wider box than the model declares would be slack, and one
//! derived from a narrower box would cut the feasible region. The floor is the instance's
//! (`SolverInput::InstanceLower`) and a helper's box is its instance's reach, as the builder writes them.
static void FlatColumnBox(const SolverInput &input, const VarIndexer &indexer, int col, double &lo, double &hi) {
	// A `<>` row holds decision columns only: ClauseEmittedRows states them through `VarIndexer::InstanceColumn`, and
	// the indicator binary is added after this reads the row.
	idx_t c = static_cast<idx_t>(col);
	idx_t v = indexer.OwnerOf(c);
	D_ASSERT(v != DConstants::INVALID_INDEX);
	// The same asymmetry the model builder applies: the lower bound is authoritative
	// (stage 08 already resolved it, negatives included), the upper is intersected with
	// the type ceiling.
	idx_t instance = indexer.InstanceOfColumn(v, c);
	lo = input.InstanceBoxLower(v, instance, input.lower_bounds);
	hi = input.InstanceBoxUpper(v, instance, input.upper_bounds);
	if (input.variable_types[v] == LogicalType::BOOLEAN) {
		hi = MinValue<double>(hi, 1.0);
	}
	// A bilinear auxiliary's column stays open; its McCormick rows hold it to the product
	// of a 0/1 and x's box, exactly [min(0, L), max(0, U)], x's box being that of the instance this one reads.
	// U is finite: RefuseOpenProductFactors refuses a factor open above before this runs.
	if (auto link = BilinearLinkOf(input, v)) {
		idx_t other_instance = ProductFactorInstance(indexer, link->other_var_idx, link->other_instances, instance);
		double x_lo = input.InstanceBoxLower(link->other_var_idx, other_instance, input.lower_bounds);
		double x_hi = input.InstanceBoxUpper(link->other_var_idx, other_instance, input.upper_bounds);
		if (x_lo > -1e20) {
			lo = MaxValue<double>(lo, MinValue<double>(0.0, x_lo));
		}
		hi = MinValue<double>(hi, MaxValue<double>(0.0, x_hi));
	}
}

//! How far a row's left-hand side can reach, toward the end its bound is on. `hi_end`
//! asks for the maximum (a `<=` row), otherwise the minimum (a `>=` row). Returns false
//! and names the offending column when the box that end depends on is open — there is no
//! Big-M then, and the query is refused rather than given a constant.
static bool FlatRowReach(const SolverInput &input, const VarIndexer &indexer, const RowTerms &terms, bool hi_end,
                         double &reach, idx_t &blame_col) {
	reach = 0.0;
	for (idx_t k = 0; k < terms.count; k++) {
		double c = terms.coefficients[k]; // nonzero: an emitted row states only nonzero coefficients
		double lo, hi;
		FlatColumnBox(input, indexer, terms.columns[k], lo, hi);
		// A negative coefficient swaps which end of the box feeds which end of the term,
		// so the sign has to be respected before an end is blamed.
		double end = (c > 0.0) == hi_end ? hi : lo;
		if (DecideIsOpenAbove(end) || DecideIsOpenBelow(end)) {
			blame_col = static_cast<idx_t>(terms.columns[k]);
			return false;
		}
		reach += c * end;
	}
	return true;
}

void LowerDecideConstructs(SolverInput &input, const VarIndexer &indexer, const vector<string> &var_names,
                           const SolverConstructSupport &constructs) {
	if (constructs.not_equal || input.indicator_constraints.empty()) {
		return;
	}
	auto &rows = input.global_rows;
	for (auto &row : input.indicator_constraints) {
		const RowTerms terms(row.indices, row.coefficients);
		D_ASSERT(row.sense == '<' || row.sense == '>');
		// The Big-M is the distance from the row's bound to the far end of its own
		// reach: relaxed by exactly that much, the row admits everything the columns can
		// produce and cuts nothing. Derived per HALF, from that half's own row, which is
		// tighter than the single constant the two used to share.
		bool hi_end = row.sense == '<';
		double reach = 0.0;
		idx_t blame_col = DConstants::INVALID_INDEX;
		if (!FlatRowReach(input, indexer, terms, hi_end, reach, blame_col)) {
			// No finite M exists over an open box. Refuse, naming a column the user can
			// bound — which is what `OwnerOf` is for: this layer works in flat columns
			// and still has to speak the user's language. A product's auxiliary is open
			// because its factor is: name the factor.
			idx_t blame = indexer.OwnerOf(blame_col);
			if (auto link = BilinearLinkOf(input, blame)) {
				blame = link->other_var_idx;
			}
			ThrowUnboundedBigMNaming(true, blame, var_names, "<>",
			                         DecideWrittenClause(input, row.provenance.origin.source_clause_id));
		}
		double M = hi_end ? reach - row.rhs : row.rhs - reach;
		// A row already implied by its own box needs no relaxation at all. The margin is
		// the integer-step band the `<>` rewrite works on: the bound is `K±1` on an
		// integer lattice, so one unit of slack costs nothing and keeps the relaxed
		// branch clear of floating-point wobble in the solver's own row activity.
		M = MaxValue<double>(M, 0.0) + 1.0;

		// The row itself, with the term that switches it.
		//
		// `z == v` implies the row, so the row must be slackened by M exactly when `z != v`. The `<>` rewrite states
		// two halves: `z == 0 => LHS <= K-1`, slackened by `M*z`, and `z == 1 => LHS >= K+1`, slackened by `M*(1-z)`,
		// which moves the bound as well as adding the term.
		D_ASSERT((row.binary_value == 0) == hi_end);
		rows.AddTerms(terms);
		rows.AddTerm(row.binary_column, -M);
		rows.EndRow(row.sense, row.binary_value == 1 ? row.rhs - M : row.rhs,
		            rows.AddOrigin(input.diagnose, row.provenance));
	}
	input.indicator_constraints.clear();
}

} // namespace duckdb
