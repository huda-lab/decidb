//===----------------------------------------------------------------------===//
//                         DeciDB
//
// src/decidb/formulation/linearization_not_equal.cpp
//
// `<>` lowering: collapse classification and the disjunction. See ilp_linearization.cpp.
//
//===----------------------------------------------------------------------===//
#include "duckdb/decidb/formulation/ilp_linearization.hpp"
#include "duckdb/common/exception.hpp"

#include <algorithm>
#include <cmath>
#include "duckdb/decidb/formulation/ilp_linearization_internal.hpp"

namespace duckdb {

using namespace decide_linearize; // NOLINT: internal DECIDE linearization helpers

//===--------------------------------------------------------------------===//
// `<>` disjunctions
//===--------------------------------------------------------------------===//

//! The ±1 band is only semantically exact when the LHS is integer-valued, which the bind-time type gate
//! (DecideShapeCheck::CheckIntegerStep) guarantees. With
//! such an LHS and a non-integer K, `LHS <> K` is a tautology (no integer can equal K). The ±1 Big-M rewrite would
//! emit `LHS <= K-1 ∨ LHS >= K+1`, which on the integer lattice wrongly excludes
//! floor(K) and ceil(K) — both of which the original predicate accepted. Treat such
//! RHS values as a silent drop. An infinite K is the same case: no integer equals it.
static bool NEIsIntegerValuedRhs(double k) {
	return std::isfinite(k) && std::abs(k - std::round(k)) < 1e-9;
}

//! What a row's reachable range says about the point `<>` excludes.
//!
//! `LHS <> K` is a disjunction only when `K` sits strictly inside the range the LHS can
//! actually reach. When the range lies wholly on one side of `K`, one branch is dead and
//! the surviving branch is a plain inequality — no indicator, no Big-M, and an LP
//! relaxation that is tight instead of empty. The common `SUM(x) <> 0` over nonnegative
//! decisions is exactly this case: it is `SUM(x) >= 1`.
enum class NECollapse : uint8_t {
	DISJUNCTION, //!< K is interior: both branches live, keep the Big-M pair
	ALWAYS_TRUE, //!< K is unreachable: the row excludes nothing, drop it
	LOWER_ONLY,  //!< the range never exceeds K: `<> K` is exactly `<= K-1`
	UPPER_ONLY   //!< the range never falls below K: `<> K` is exactly `>= K+1`
};

//! Classify one excluded value against the interval its row's left side reaches. Only called for an integer-valued LHS
//! and an integer `K`, so a half-unit tolerance cleanly separates "can reach K" from "cannot".
static NECollapse ClassifyExclusion(double lo, double hi, double k) {
	if (hi < k - 0.5 || lo > k + 0.5) {
		return NECollapse::ALWAYS_TRUE;
	}
	if (lo > k - 0.5) {
		return NECollapse::UPPER_ONLY; // lo == K on the lattice: LHS >= K
	}
	if (hi < k + 0.5) {
		return NECollapse::LOWER_ONLY; // hi == K on the lattice: LHS <= K
	}
	return NECollapse::DISJUNCTION;
}

void LinearizeNotEqual(SolverInput &input, const VarIndexer &indexer) {
	const InstanceBox floors {input, indexer};
	auto &rows = input.global_rows;
	for (auto &clause : input.not_equals) {
		const auto &ec = clause.row;
		auto &records = ec.records;
		// The rows the clause emits: one per kept row of a per-row clause, one per group of an aggregate one.
		auto &emitted =
		    ClauseEmittedRows(ec, indexer, DecideWrittenClause(input, ec.provenance.origin.source_clause_id));
		for (idx_t e = 0; e < records.Count(); e++) {
			const auto begin = NumericCast<int64_t>(emitted.offsets[e]);
			const auto end = NumericCast<int64_t>(emitted.offsets[e + 1]);
			// What the row reaches, over the rigid box: the verdict must not turn on a bound a repair may lift. An
			// aggregate row's reach is the sum of its members', and a term beside the reducers stands in it once
			// (CountOnce). The clause is linear: stage 05 refuses a `<>` over a product (RewriteNotEqual).
			const auto range = DecideRowSignedRange(ec, e, input.rigid_lower_bounds, input.rigid_upper_bounds,
			                                        DConstants::INVALID_INDEX, &floors);
			// Every row below states the clause's origin and group, so a diagnosis drops them together.
			ConstraintProvenance provenance;
			provenance.kind = ConstraintKind::USER_MECHANISM;
			provenance.origin = ec.provenance.origin;
			ec.StampGroup(provenance, records.groups[e]);

			for (idx_t v = clause.excluded_begin[e]; v < clause.excluded_begin[e + 1]; v++) {
				// The value less the fixed (decision-free) part of the LHS.
				const double k = clause.excluded[v] - records.constants[e];
				if (!NEIsIntegerValuedRhs(k)) {
					continue;
				}
				const NECollapse collapse = ClassifyExclusion(range.Lo(), range.Hi(), k);
				if (collapse == NECollapse::ALWAYS_TRUE) {
					continue;
				}
				vector<int> indices(emitted.columns.begin() + begin, emitted.columns.begin() + end);
				vector<double> coefficients(emitted.values.begin() + begin, emitted.values.begin() + end);
				if (collapse != NECollapse::DISJUNCTION) {
					const bool lower = collapse == NECollapse::LOWER_ONLY;
					rows.AddTerms(RowTerms(indices, coefficients));
					rows.EndRow(lower ? '<' : '>', lower ? k - 1.0 : k + 1.0,
					            rows.AddOrigin(input.diagnose, provenance));
					continue;
				}
				// Both halves carry the clause's provenance ON THE ROW, which is why `<>` is stated as a conditional
				// row rather than as a general constraint: a general constraint has no row for diagnosis to reach.
				const auto z = static_cast<int>(AddGlobalBinaryAux(input, indexer));
				auto emit = [&](int binary_value, char sense, double rhs) {
					IndicatorConstraint half;
					half.binary_column = z;
					half.binary_value = binary_value;
					half.indices = indices;
					half.coefficients = coefficients;
					half.sense = sense;
					half.rhs = rhs;
					half.provenance = provenance;
					input.indicator_constraints.push_back(std::move(half));
				};
				emit(0, '<', k - 1.0); // z = 0  =>  LHS <= K - 1
				emit(1, '>', k + 1.0); // z = 1  =>  LHS >= K + 1
			}
		}
	}
	// Every `<>` is expanded: what is left of them is the rows and binaries above.
	input.not_equals.clear();
}

} // namespace duckdb
