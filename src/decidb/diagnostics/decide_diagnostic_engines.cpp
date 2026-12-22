#include "duckdb/decidb/diagnostics/decide_diagnostic_engines.hpp"
#include "duckdb/common/decide_numeric_policy.hpp"

#include "duckdb/common/assert.hpp"
#include "duckdb/common/enums/decide.hpp"
#include "duckdb/decidb/diagnostics/decide_diagnostic_render.hpp"
#include "duckdb/decidb/diagnostics/diagnostic_constants.hpp"
#include "duckdb/decidb/solver/probe_models.hpp"

#include <cmath>
#include <cstdio>
#include <limits>
#include <map>
#include <set>

namespace duckdb {

// Clause rendering lives in decide_diagnostic_render.cpp; the engines below
// call it unqualified.
using namespace decide_render; // NOLINT: internal diagnostics helpers

namespace {

//! One user decision the ray moves: the direction of its first moved column, and the instances it moves.
struct VarAgg {
	EscapeDirection direction = EscapeDirection::POSITIVE;
	std::set<idx_t> instances;
};

//! The instances of decision `var` an escape moves, as `applies_to` lists them: `all` when it moves every instance
//! with a column, else each one in instance order, a keyed decision's by its key values and a decision per row by
//! its row counted from 1.
string EscapingInstances(const VarIndexer &indexer, idx_t var, const std::set<idx_t> &instances) {
	idx_t with_column = 0;
	for (idx_t inst = 0; inst < indexer.NumInstances(var); inst++) {
		with_column += indexer.HasColumn(var, inst) ? 1 : 0;
	}
	if (instances.size() >= with_column) {
		return "all";
	}
	bool keyed = indexer.var_scope[var] == DecideVarScope::KEYED;
	vector<string> texts;
	for (auto inst : instances) {
		texts.push_back(
		    keyed ? KeyValuesText(indexer.keyed_mappings[indexer.var_keyed_mapping_idx[var]].class_values[inst])
		          : std::to_string(inst + 1));
	}
	return StringUtil::Join(texts, ", ");
}

} // namespace

DecideDiagnostic DiagnoseUnbounded(const UnboundedDiagnosisInput &input) {
	if (input.result.ray.empty()) {
		return DecideDiagnostic();
	}

	vector<ColumnProvenance> columns = BuildColumnProvenance(input.indexer, input.var_labels, input.var_is_aux);

	// Only a decision the user declared has a declaration to quote; an auxiliary is bounded by what it computes.
	std::map<idx_t, VarAgg> by_var;
	for (idx_t col = 0; col < input.result.ray.size() && col < columns.size(); col++) {
		double rv = input.result.ray[col];
		if (std::fabs(rv) <= DIAGNOSTIC_RAY_EPSILON) {
			continue;
		}
		const ColumnProvenance &prov = columns[col];
		if (prov.kind != ColumnKind::USER || prov.decide_var_idx == DConstants::INVALID_INDEX) {
			continue;
		}
		auto found = by_var.find(prov.decide_var_idx);
		if (found == by_var.end()) {
			found = by_var.emplace(prov.decide_var_idx, VarAgg()).first;
			found->second.direction = rv > 0 ? EscapeDirection::POSITIVE : EscapeDirection::NEGATIVE;
		}
		found->second.instances.insert(prov.instance);
	}
	if (by_var.empty()) {
		return DecideDiagnostic();
	}

	vector<VarEscape> escapes;
	for (auto &kv : by_var) {
		VarEscape ve;
		ve.declaration = input.var_declarations[kv.first];
		ve.bound_lhs = input.var_bound_lhs[kv.first];
		ve.direction = kv.second.direction;
		ve.applies_to = EscapingInstances(input.indexer, kv.first, kv.second.instances);
		escapes.push_back(std::move(ve));
	}
	return BuildUnboundedDiagnostic(escapes);
}

static const DecideRowOrigin &OriginOf(const GeneralConstraint &construct) {
	return construct.origin;
}

template <class ROW>
static const DecideRowOrigin &OriginOf(const ROW &row) {
	return row.provenance.origin;
}

static bool IsDropped(const DecideRowOrigin &origin, const std::set<idx_t> &dropped) {
	auto group_id = origin.removal_group_id;
	return group_id != DConstants::INVALID_INDEX && dropped.find(group_id) != dropped.end();
}

template <class T>
static void DropTaggedEntries(vector<T> &entries, const std::set<idx_t> &dropped) {
	vector<T> retained;
	retained.reserve(entries.size());
	for (auto &entry : entries) {
		if (!IsDropped(OriginOf(entry), dropped)) {
			retained.push_back(std::move(entry));
		}
	}
	entries = std::move(retained);
}

SolverModel DropRemovalGroups(const SolverModel &base, const std::set<idx_t> &removal_group_ids) {
	SolverModel result = base;
	ModelRows retained;
	retained.origins = base.rows.origins;
	for (idx_t r = 0; r < base.rows.Count(); r++) {
		const auto row = base.rows[r];
		if (!IsDropped(OriginOf(row), removal_group_ids)) {
			retained.AddTerms(row.terms);
			retained.KeepRow(row.sense, row.rhs, base.rows.origin_of[r]);
		}
	}
	result.rows = std::move(retained);
	DropTaggedEntries(result.quadratic_constraints, removal_group_ids);
	DropTaggedEntries(result.indicator_constraints, removal_group_ids);
	DropTaggedEntries(result.general_constraints, removal_group_ids);
	return result;
}

ElasticModel BuildElasticModel(const SolverModel &base, const string &slack_scope) {
	ElasticModel out;
	out.model = base;
	SolverModel &elastic = out.model;
	// query mode (default) folds a data-backed clause's rows into one shared slack (one
	// virtual offset `x <= col + delta`); expanded mode keeps them independent so the
	// readback can expose the per-row profile. SHARED_SCALAR knobs fold in both modes.
	bool fold_data = slack_scope != "expanded";

	// Rebuild the objective as an empty repair objective: zero the user's objective over
	// the existing columns first (slack/removal columns are appended with 0 here), and
	// drop any quadratic objective. DiagnoseInfeasible sets one tier objective per
	// lexicographic pass.
	elastic.ClearObjective();

	// Append a REAL, non-negative, uncapped slack column (sᵢ≥0 REAL even for integer
	// RHS — decision 4). No ceiling is needed: what a repair can actually reach is
	// bounded by the widened COLUMN box, which is a hard constraint the solver cannot
	// exceed, so a slack has nothing to gain by running past it. The repair objective
	// coefficient is attached later by the active lexicographic tier.
	auto add_slack = [&]() -> idx_t {
		idx_t c = elastic.num_vars;
		elastic.col_lower.push_back(0.0);
		elastic.col_upper.push_back(DECIDE_SOLVER_INFINITY);
		elastic.is_integer.push_back(false);
		elastic.is_binary.push_back(false);
		elastic.obj_coeffs.push_back(0.0);
		elastic.num_vars++;
		return c;
	};

	// A relaxable row whose RHS is per-row data (`x <= col`) cannot be edited by the
	// user; loosening it is a conflict, not a source-literal edit. It gets its own
	// lexicographic tier. Shared/aggregate/literal knobs are editable.
	auto has_explicit_shape = [](const ConstraintProvenance &p) {
		return p.shape == ElasticShape::PER_ROW_DATA || p.shape == ElasticShape::SHARED_SCALAR;
	};
	// Everything a blamable row must carry. A relaxable row is one the diagnosis may
	// tell the user to edit, so besides an explicit shape it has to be able to name
	// WHICH clause of theirs it is: without a source_clause_id, SourceAwareLhs falls
	// back to FormatTerms and rebuilds the clause from the row's own coefficients, so the
	// user is shown a lowering's Big-M as though they had typed it. A row that encodes
	// a construct's mechanism rather than its bound is USER_MECHANISM and never gets
	// here -- which is also the honest answer when no editable form exists, since
	// "relax the definition of MIN" is not a change anyone can make to their SQL.
	auto assert_blamable_row = [&](const ConstraintProvenance &p) {
		if (IsRelaxableForElastic(p.kind) && p.origin.repair_group_id != DConstants::INVALID_INDEX) {
			D_ASSERT(has_explicit_shape(p));
			D_ASSERT(p.origin.source_clause_id != DConstants::INVALID_INDEX);
		}
	};
	auto is_data_offset = [](const ConstraintProvenance &p) {
		return p.shape == ElasticShape::PER_ROW_DATA && p.origin.repair_group_id != DConstants::INVALID_INDEX;
	};

	// Scale-normalized editable slack weights (T1). The stage-1 objective sums slacks
	// across constraints in incomparable units (`SUM(buy) >= 30` count-units vs
	// `SUM(buy*price) <= 100` dollar-units); with uniform weights the small-magnitude
	// row is gutted rather than the genuinely-tight one ("require nothing" edit). Weight
	// each editable knob by `ref / rms(Aᵢ)`, where `rms(Aᵢ) = √(Σcⱼ²/nnz)` is the row's
	// root-mean-square coefficient — its *typical* magnitude, invariant to how many terms
	// it spans. (A plain ‖Aᵢ‖₂ would make a many-variable aggregate floor `x+y ≥ 10`
	// numerically cheaper to loosen than a single-variable cap purely because it has more
	// terms, gutting the floor to a degenerate objective-0 fix — RMS removes that
	// term-count bias while still capturing the data-magnitude mismatch that E needs.)
	// `ref` = the smallest editable RMS — a common factor (so it never changes *which* row
	// is chosen, only conditioning) that keeps every editable weight in (0,1], and leaves
	// all-equal-coefficient models (the usual case, RMS=1) at weight 1. Only the EDITABLE
	// tier is normalized; data offsets and removals are separate lexicographic tiers. RMS
	// is over the ORIGINAL row coefficients (before slack columns). A slack shared by several
	// rows is one knob over all of them, so its RMS pools every coefficient of every row.
	auto rms_norm = [](const RowTerms &terms) {
		if (terms.count == 0) {
			return 0.0;
		}
		double s = 0.0;
		for (idx_t i = 0; i < terms.count; i++) {
			s += terms.coefficients[i] * terms.coefficients[i];
		}
		return std::sqrt(s / static_cast<double>(terms.count));
	};
	const auto &rows = base.rows;
	vector<double> lin_norm(rows.Count(), 0.0);
	vector<double> qc_norm(elastic.quadratic_constraints.size(), 0.0);
	vector<idx_t> lin_terms(rows.Count(), 0);
	vector<idx_t> qc_terms(elastic.quadratic_constraints.size(), 0);
	double ref_norm = 0.0;
	bool have_ref = false;
	auto consider_ref = [&](double n) {
		if (n > 0.0 && (!have_ref || n < ref_norm)) {
			ref_norm = n;
			have_ref = true;
		}
	};
	for (idx_t r = 0; r < rows.Count(); r++) {
		const auto row = rows[r];
		assert_blamable_row(row.provenance);
		lin_norm[r] = rms_norm(row.terms);
		lin_terms[r] = row.terms.count;
		if (row.provenance.origin.removal_group_id == DConstants::INVALID_INDEX &&
		    IsRelaxableForElastic(row.provenance.kind) && !is_data_offset(row.provenance)) {
			consider_ref(lin_norm[r]);
		}
	}
	for (idx_t qr = 0; qr < elastic.quadratic_constraints.size(); qr++) {
		const auto &qc = elastic.quadratic_constraints[qr];
		assert_blamable_row(qc.provenance);
		qc_norm[qr] = rms_norm(RowTerms(qc.linear_indices, qc.linear_coefficients));
		qc_terms[qr] = qc.linear_coefficients.size();
		if (qc.provenance.origin.removal_group_id == DConstants::INVALID_INDEX &&
		    IsRelaxableForElastic(qc.provenance.kind)) {
			consider_ref(qc_norm[qr]);
		}
	}
	if (!have_ref) {
		ref_norm = 1.0;
	}
	// ref / rms(Aᵢ), guarding a degenerate all-zero row.
	auto editable_weight = [&](double norm) {
		return norm > 0.0 ? ref_norm / norm : 1.0;
	};

	// The slack columns of each linear row, wired as the rows are written again at the end.
	vector<std::pair<idx_t, idx_t>> row_slacks(rows.Count(), {DConstants::INVALID_INDEX, DConstants::INVALID_INDEX});

	// Slack only the relaxable rows (USER_PARAMETER), linear and quadratic. STRUCTURAL /
	// USER_MECHANISM rows stay rigid (ABS pin rows are already USER_PARAMETER and are
	// picked up here, their envelopes are STRUCTURAL and stay rigid). A quadratic row
	// takes its slack on the linear RHS only, never on Q (I2.d). One slack per row for
	// `<` / `>`; two for `=` (decision 3) so it can be violated in either direction
	// while staying linear.
	//
	// T3 folding policy. A user knob fans into N rows; the minimal loosening is the max
	// overshoot (a single `s` with `eᵢ − s ≤ K` is driven to the max), not the sum.
	//   - SHARED_SCALAR (a query-wide cap, an aggregate group row): always folds.
	//   - PER_ROW_DATA (a data-backed RHS `x <= col`): folds only in query mode, into one
	//     virtual offset `x <= col + delta`; in expanded mode its rows stay independent so
	//     the readback exposes the per-row profile.
	// Rows without a clause id always stay independent.
	//   - A row that stands for its group's classes (D28: an easy MIN/MAX's member rows,
	//     bound by the group's tightest value): folds within its group in both modes, so
	//     the group's bound moves once and the readback reports it per class.
	//   - A row of a scoped clause with no `per` key (per row): each kept row is a class
	//     of its own (D28), so in expanded mode it keeps its own slack whatever its shape.
	auto folds = [&](const ConstraintProvenance &p) {
		if (p.origin.repair_group_id == DConstants::INVALID_INDEX) {
			return false;
		}
		if (p.class_set != DConstants::INVALID_INDEX) {
			return true;
		}
		if (p.per_kept_row && !fold_data) {
			return false;
		}
		if (p.shape == ElasticShape::SHARED_SCALAR) {
			return true;
		}
		return fold_data && p.shape == ElasticShape::PER_ROW_DATA;
	};
	// The block key decides how far a knob folds. In query mode a grouped clause is ONE SQL
	// literal the user edits, so all its groups fold into a single slack (key ignores
	// group_key). In expanded mode each group is its own slack (key includes it), so
	// the profile breaks out per group.
	auto block_key = [&](const ConstraintProvenance &p) -> std::pair<idx_t, idx_t> {
		return fold_data ? std::make_pair(p.origin.repair_group_id, static_cast<idx_t>(0))
		                 : std::make_pair(p.origin.repair_group_id, p.group_key);
	};
	// Linear rows come first, then quadratic ones, each in row order: a slack's position is its repair rank.
	for (bool quadratic : {false, true}) {
		auto row_count = quadratic ? elastic.quadratic_constraints.size() : rows.Count();
		auto provenance_of = [&](idx_t r) -> const ConstraintProvenance & {
			return quadratic ? elastic.quadratic_constraints[r].provenance : rows[r].provenance;
		};
		auto sense_of = [&](idx_t r) {
			return quadratic ? elastic.quadratic_constraints[r].sense : rows.senses[r];
		};
		// The pooled RMS of a block's rows: each row's sum of squares is its RMS² times its
		// coefficient count.
		auto norm_of = [&](const vector<idx_t> &members) {
			double squares = 0.0;
			idx_t count = 0;
			for (idx_t member : members) {
				double norm = quadratic ? qc_norm[member] : lin_norm[member];
				idx_t terms = quadratic ? qc_terms[member] : lin_terms[member];
				squares += norm * norm * static_cast<double>(terms);
				count += terms;
			}
			return count ? std::sqrt(squares / static_cast<double>(count)) : 0.0;
		};
		auto wire_row = [&](idx_t r, idx_t pos_col, idx_t neg_col) {
			if (!quadratic) {
				row_slacks[r] = {pos_col, neg_col};
				return;
			}
			auto &qc = elastic.quadratic_constraints[r];
			qc.linear_indices.push_back(static_cast<int>(pos_col));
			qc.linear_coefficients.push_back(qc.sense == '>' ? 1.0 : -1.0);
			if (qc.sense == '=') {
				qc.linear_indices.push_back(static_cast<int>(neg_col));
				qc.linear_coefficients.push_back(1.0);
			}
		};
		auto relaxable = [&](idx_t r) {
			const auto &p = provenance_of(r);
			return p.origin.removal_group_id == DConstants::INVALID_INDEX && IsRelaxableForElastic(p.kind);
		};
		// A quadratic clause is always an editable literal, never a data offset: the conflict summary covers
		// linear data-RHS rows only.
		auto data_offset_of = [&](idx_t r) {
			return !quadratic && is_data_offset(provenance_of(r));
		};

		std::map<std::pair<idx_t, idx_t>, vector<idx_t>> blocks;
		for (idx_t r = 0; r < row_count; r++) {
			if (!relaxable(r) || !folds(provenance_of(r))) {
				continue;
			}
			auto &block = blocks[block_key(provenance_of(r))];
			// Rows that share a slack are one clause's: a repair id two clauses hold welds them
			// into one edit.
			D_ASSERT(block.empty() ||
			         provenance_of(block.front()).origin.source_clause_id == provenance_of(r).origin.source_clause_id);
			block.push_back(r);
		}

		// Emit in row order: a shared block is emitted once, at its first row (its rows
		// are collected in ascending order, so `front()` is the first we reach); every
		// other relaxable row gets its own size-1 block.
		for (idx_t r = 0; r < row_count; r++) {
			if (!relaxable(r)) {
				continue;
			}
			vector<idx_t> members {r};
			if (folds(provenance_of(r))) {
				members = blocks[block_key(provenance_of(r))];
				if (members.front() != r) {
					continue; // already emitted at the block's first row
				}
			}
			// A shared block is one editable literal knob, scale-normalized by the pooled RMS
			// of all its rows (so the weight does not depend on which row comes first), or one
			// folded data offset in query mode.
			char sense = sense_of(r);
			bool data_offset = data_offset_of(r);
			ElasticRepairTier tier = data_offset ? ElasticRepairTier::DATA_OFFSET : ElasticRepairTier::EDITABLE_LOOSEN;
			double w = data_offset ? 1.0 : editable_weight(norm_of(members));
			idx_t pos_col = add_slack();
			idx_t neg_col = (sense == '=') ? add_slack() : DConstants::INVALID_INDEX;
			for (idx_t member : members) {
				wire_row(member, pos_col, neg_col);
			}
			out.slacks.push_back({members, pos_col, neg_col, sense, tier, w, quadratic});
		}
	}

	// Each (possibly shared) slack enters its row by the row's sense. `<` loosens upward
	// (Ax − s ≤ b), `>` downward (Ax + s ≥ b), `=` both ways (Ax − s⁺ + s⁻ = b).
	ModelRows relaxed;
	relaxed.origins = rows.origins;
	relaxed.Reserve(rows.Count(), rows.columns.size() + elastic.num_vars - base.num_vars);
	for (idx_t r = 0; r < rows.Count(); r++) {
		const auto row = rows[r];
		relaxed.AddTerms(row.terms);
		if (row_slacks[r].first != DConstants::INVALID_INDEX) {
			relaxed.AddTerm(static_cast<int>(row_slacks[r].first), row.sense == '>' ? 1.0 : -1.0);
		}
		if (row_slacks[r].second != DConstants::INVALID_INDEX) {
			relaxed.AddTerm(static_cast<int>(row_slacks[r].second), 1.0);
		}
		relaxed.KeepRow(row.sense, row.rhs, rows.origin_of[r]);
	}
	elastic.rows = std::move(relaxed);

	return out;
}

//! One way to read a repair's amounts off the solver's point: the direction each rounds in,
//! and whether an amount at or below the noise floor is dropped.
struct AmountReading {
	RoundDirection direction;
	bool floored;
};

//! The readings a repair can print, tidiest first (certify-then-report): each one rounds no
//! amount closer to zero than the one before, and the last, at least the solver's own
//! amounts, repairs whenever the solver's point did. The candidate solve keeps the distinct
//! ones; the report prints the first that a solve certifies.
static constexpr AmountReading AMOUNT_READINGS[] = {
    {RoundDirection::NEAREST, true}, {RoundDirection::OUTWARD, true}, {RoundDirection::OUTWARD, false}};

//! The amount each slack's edit prints under `reading`; zero for a slack that is no edit.
//! The amount is the slack value (`=` reports the net s⁺ − s⁻), each slack column read
//! within its bound of 0: a negative value is the backend's tolerance past that bound.
static vector<double> PrintedAmounts(const vector<BlockSlackRef> &slacks, const vector<double> &solution,
                                     AmountReading reading) {
	auto slack = [&](idx_t col) {
		return std::max(solution[col], 0.0);
	};
	vector<double> amounts;
	for (const auto &sl : slacks) {
		double amount = sl.sense == '=' ? slack(sl.pos_col) - slack(sl.neg_col) : slack(sl.pos_col);
		// What counts as an edit rather than a backend's own rounding. A widened box is
		// worse conditioned than the model it came from, so a solver can return its
		// feasibility tolerance as a slack and turn it into a straight-faced
		// `x <= 1` → `x <= 1.000001`. A floored reading drops an amount at or below an
		// ABSOLUTE floor of a few multiples of the backend tolerance, never one relative to
		// the model's scale or to the other edits: either erases a needed small edit beside
		// a large one. The last reading keeps every amount, so a needed edit below the floor
		// is printed whenever no floored reading repairs the query.
		double edit_floor = 1e-5;
		bool noise = reading.floored && std::fabs(amount) <= edit_floor;
		amounts.push_back(noise ? 0.0 : SnapToPrecision(amount, reading.direction));
	}
	return amounts;
}

//! The repaired query: the elastic model with every slack fixed at its printed amount (an
//! `=` pair at the amount's positive and negative parts) and no objective. Feasible exactly
//! when the edits as printed repair the query.
static SolverModel ApplyEdits(const SolverModel &elastic_model, const vector<BlockSlackRef> &slacks,
                              const vector<double> &amounts) {
	SolverModel repaired = MakeZeroObjectiveProbeModel(elastic_model);
	for (idx_t i = 0; i < slacks.size(); i++) {
		const auto &sl = slacks[i];
		double pos = sl.neg_col == DConstants::INVALID_INDEX ? amounts[i] : std::max(amounts[i], 0.0);
		repaired.col_lower[sl.pos_col] = repaired.col_upper[sl.pos_col] = pos;
		if (sl.neg_col != DConstants::INVALID_INDEX) {
			repaired.col_lower[sl.neg_col] = repaired.col_upper[sl.neg_col] = std::max(-amounts[i], 0.0);
		}
	}
	return repaired;
}

//! Read the slack support of a solved elastic model into the user-facing edit list.
//! Every block with a nonzero printed amount (PrintedAmounts) is an edit of the clause as written: a bound the query
//! holds as a constant re-quoted at its new value (`change literal`), a bound computed from data, or one
//! canonicalization moved a term across, offset as written (`add offset`, `x <= col + delta`). The `slack_scope`
//! policy (T3) decides only which instances each edit applies to: "query" folds a clause into one edit applying to
//! `all`; "expanded" reports a row-wise clause per kept row and a grouped one per class (FanOutByClass). Clauses are
//! labelled from the ORIGINAL row (`orig`, before slacks were appended).
static vector<ClauseEdit> ReadElasticEdits(const vector<BlockSlackRef> &slacks, const vector<double> &amounts,
                                           const SolverModel &orig_model, const vector<ColumnProvenance> &columns,
                                           const string &slack_scope) {
	bool expanded = slack_scope == "expanded";
	vector<ClauseEdit> edits;
	for (idx_t i = 0; i < slacks.size(); i++) {
		const auto &sl = slacks[i];
		double amount = amounts[i];
		if (amount == 0.0) {
			continue;
		}
		// Label the clause from the block's representative ORIGINAL row (orig_model,
		// before slacks were appended). For a shared-slack block all rows render the
		// same LHS/RHS, so the first row is canonical.
		if (sl.quadratic) {
			// A quadratic clause's bound is always a literal it edits.
			const auto &orig = orig_model.quadratic_constraints[sl.rows.front()];
			ClauseEdit e =
			    MakeLoosenEdit(orig.provenance, FindConstraintSource(orig_model, orig.provenance),
			                   SourceAwareQuadraticLhs(orig_model, orig, columns), orig.rhs, sl.sense, amount);
			for (auto &finding : FanOutByClass(std::move(e), orig.provenance, orig_model, expanded)) {
				edits.push_back(std::move(finding));
			}
			continue;
		}
		const auto orig = orig_model.rows[sl.rows.front()];
		const ConstraintProvenance &prov = orig.provenance;
		const ConstraintSourceInfo *source = FindConstraintSource(orig_model, prov);
		string display_lhs = SourceAwareLhs(orig_model, orig, columns);
		// Non-empty only when canonicalization moved a term across the comparison, in
		// which case it pairs with the written LHS that SourceAwareLhs just returned.
		string written_rhs = SourceWrittenRhs(orig_model, prov);
		bool data_rhs =
		    prov.shape == ElasticShape::PER_ROW_DATA && prov.origin.repair_group_id != DConstants::INVALID_INDEX;
		ClauseEdit e;
		if (!written_rhs.empty()) {
			// Canonicalization moved a term across this comparison, so the bound the model carries is a literal the
			// query does not contain. Offset the bound the user actually wrote instead — the same relaxation, named
			// where they can apply it.
			e = MakeVirtualOffsetEdit(prov, source, display_lhs, written_rhs, sl.sense, amount);
		} else if (data_rhs) {
			// A data-derived bound has no number in the query to edit: one offset over the data column
			// (`x <= col + delta`). rhs_label names the column; fall back to the numeric representative RHS when it
			// is unavailable.
			e = MakeVirtualOffsetEdit(prov, source, display_lhs, SourceAwareRhs(orig_model, prov, orig.rhs), sl.sense,
			                          amount);
		} else {
			e = MakeLoosenEdit(prov, source, display_lhs, orig.rhs, sl.sense, amount);
		}
		// In the expanded scope a row that stands for its own data row applies to that row: an unreduced clause's
		// data-derived bound, or any row of a scoped clause with no `per` key. A reduced constraint emits one elastic
		// row per *group*, and a row that stands for classes (a `per K:` clause's, an easy MIN/MAX member) carries
		// them, so a bound on one of those applies to its classes (FanOutByClass).
		if (expanded && ((data_rhs && !prov.is_aggregate) || prov.per_kept_row) &&
		    prov.class_set == DConstants::INVALID_INDEX) {
			e.applies_to = std::to_string(prov.data_row + 1);
			edits.push_back(std::move(e));
			continue;
		}
		for (auto &finding : FanOutByClass(std::move(e), prov, orig_model, expanded)) {
			edits.push_back(std::move(finding));
		}
	}

	return SpellRangeEdits(std::move(edits), orig_model);
}

//! True iff the model carries a real objective to re-solve. With no objective there is
//! no "achievable objective" to report, so the I3 stage-2 re-solve is skipped (and the
//! stage-1 edit is reported unchanged). Also avoids perturbing objective-less models with
//! the budget-cushion re-solve.
static bool HasObjective(const SolverModel &model) {
	if (model.has_quadratic_obj) {
		return true;
	}
	for (double c : model.obj_coeffs) {
		if (c != 0.0) {
			return true;
		}
	}
	return false;
}

struct TierBudget {
	ElasticRepairTier tier;
	double value = 0.0;
	bool active = false;
};

static double SlackTierCoefficient(const BlockSlackRef &sl, ElasticRepairTier tier) {
	if (sl.tier != tier) {
		return 0.0;
	}
	if (tier == ElasticRepairTier::EDITABLE_LOOSEN) {
		return sl.weight;
	}
	return 1.0;
}

//! True iff `tier` owns at least one repair knob. An empty tier contributes nothing to the
//! lexicographic ladder, so its pass is skipped entirely (no solve, no budget row).
static bool TierHasTerms(const vector<BlockSlackRef> &slacks, ElasticRepairTier tier) {
	for (const auto &sl : slacks) {
		if (sl.tier == tier) {
			return true;
		}
	}
	return false;
}

static void SetTierObjective(SolverModel &model, const vector<BlockSlackRef> &slacks, ElasticRepairTier tier) {
	model.ClearObjective();
	for (const auto &sl : slacks) {
		double coeff = SlackTierCoefficient(sl, tier);
		model.obj_coeffs[sl.pos_col] = coeff;
		if (sl.neg_col != DConstants::INVALID_INDEX) {
			model.obj_coeffs[sl.neg_col] = coeff;
		}
	}
}

static double ComputeTierValue(const vector<double> &solution, const vector<BlockSlackRef> &slacks,
                               ElasticRepairTier tier) {
	double value = 0.0;
	for (const auto &sl : slacks) {
		double coeff = SlackTierCoefficient(sl, tier);
		if (coeff == 0.0) {
			continue;
		}
		value += coeff * solution[sl.pos_col];
		if (sl.neg_col != DConstants::INVALID_INDEX) {
			value += coeff * solution[sl.neg_col];
		}
	}
	return std::max(0.0, value);
}

static TierBudget MakeTierBudget(const vector<double> &solution, const vector<BlockSlackRef> &slacks,
                                 ElasticRepairTier tier) {
	return {tier, ComputeTierValue(solution, slacks, tier), TierHasTerms(slacks, tier)};
}

static void AddTierBudgetRow(SolverModel &model, const vector<BlockSlackRef> &slacks, const TierBudget &budget) {
	if (!budget.active) {
		return;
	}
	for (const auto &sl : slacks) {
		double coeff = SlackTierCoefficient(sl, budget.tier);
		if (coeff == 0.0) {
			continue;
		}
		model.rows.AddTerm(static_cast<int>(sl.pos_col), coeff);
		if (sl.neg_col != DConstants::INVALID_INDEX) {
			model.rows.AddTerm(static_cast<int>(sl.neg_col), coeff);
		}
	}
	// rigid: never slacked or edited
	model.rows.EndRow('<', budget.value, model.rows.AddOrigin(true, ConstraintProvenance::Structural()));
}

//! Stage-2 freeze-budget model (I3): start from the elastic model (repair knobs already
//! wired), cap each solved lexicographic repair tier at its optimum, and restore the
//! user's original objective so the re-solve optimizes among all minimal repairs.
static SolverModel BuildStage2Model(const SolverModel &elastic, const vector<BlockSlackRef> &slacks,
                                    const SolverModel &original, const vector<TierBudget> &budgets) {
	SolverModel stage2 = elastic;

	// Freeze the lexicographic repair budgets, not individual repair variables.
	// For remove-only `<>` clauses this keeps R <= R* while letting stage 2 choose
	// the objective-best equally minimal DROP set.
	for (const auto &budget : budgets) {
		AddTierBudgetRow(stage2, slacks, budget);
	}

	// Restore the user's original objective. The slack columns (appended past the
	// original variables) get zero objective weight, so the achievable objective the
	// solver reports is exactly the objective as written over the user's variables.
	stage2.obj_coeffs = original.obj_coeffs;
	stage2.obj_coeffs.resize(stage2.num_vars, 0.0);
	stage2.obj_constant = original.obj_constant;
	stage2.q_rows = original.q_rows;
	stage2.q_cols = original.q_cols;
	stage2.q_vals = original.q_vals;
	stage2.has_quadratic_obj = original.has_quadratic_obj;
	stage2.nonconvex_quadratic = original.nonconvex_quadratic;

	return stage2;
}

//! Stage-2b source-order tie-break (solver-agnostic determinism). The lexicographic repair
//! objective can be *indifferent* between two equally-minimal repairs — two DROP sets, or
//! an LP that can put the same loosening on either of two clauses (or split it fractionally
//! across both where one edit suffices). The solver then picks arbitrarily, so Gurobi and
//! HiGHS can name different clauses. This pass removes that ambiguity: freeze the user
//! objective at its stage-2a optimum (when there is one), then, among all repairs that
//! still hit it under the frozen tier budgets, minimize a rank-weighted repair sum — every
//! knob keeps its tier coefficient (editable slacks: the T1 scale weight) scaled by its
//! 1-based rank in emission order (`removals` ascend by indicator column and `slacks` by
//! row: matrix rows in declaration order, then re-emitted singleton-row bounds, whose original
//! declaration position is not recorded). Under a pinned tier budget, concentrating the
//! repair on the lowest-ranked clause is then the unique optimum, so both backends report
//! the same edit.
//!
//! Only meaningful when some tier owns >= 2 knobs (the budget rows pin each tier's total,
//! so cross-tier reshuffling is impossible), and the freeze only applies to linear
//! objectives — a quadratic objective would need a quadratic freeze row, and an exact tie
//! there is rarer still, so it keeps the stage-2a result. Returns false (skip the extra
//! solve) otherwise. `frozen_point` is the stage-2a solution, null on the no-objective path,
//! where there is nothing to preserve but a repair tie is just as solver-arbitrary.
static bool BuildTieBreakModel(SolverModel &tiebreak, const vector<BlockSlackRef> &slacks,
                               const vector<double> *frozen_point) {
	idx_t editable_knobs = 0;
	idx_t data_knobs = 0;
	for (const auto &sl : slacks) {
		(sl.tier == ElasticRepairTier::DATA_OFFSET ? data_knobs : editable_knobs)++;
	}
	if (editable_knobs < 2 && data_knobs < 2) {
		return false;
	}
	if (frozen_point) {
		if (tiebreak.has_quadratic_obj) {
			return false;
		}
		// Freeze the objective at its stage-2a optimum with a one-sided row. The rhs is
		// EXACT — no tolerance cushion: any eps of objective room is monetized by the
		// rank objective, which would shave eps of repair onto a lower-ranked slack and
		// split the edit (`x <= 9.999989` plus a phantom second clause). So the rhs is the
		// row itself evaluated at the stage-2a point, never the solver's reported objective
		// value, which carries the objective's constant and the backend's own arithmetic: the
		// point attains it to machine precision, well inside both backends' feasibility
		// tolerance; if a rounding pathology ever makes the row unattainable the pass just
		// returns non-optimal and the caller keeps the stage-2a repair.
		auto &rows = tiebreak.rows;
		double rhs = 0.0;
		bool has_objective = false;
		for (idx_t j = 0; j < tiebreak.obj_coeffs.size(); j++) {
			if (tiebreak.obj_coeffs[j] != 0.0) {
				rows.AddTerm(static_cast<int>(j), tiebreak.obj_coeffs[j]);
				has_objective = true;
				rhs += tiebreak.obj_coeffs[j] * (*frozen_point)[j];
			}
		}
		if (!has_objective) {
			return false; // constant objective: nothing to preserve, nothing to tie-break against
		}
		// rigid: never slacked or edited
		rows.EndRow('<', rhs, rows.AddOrigin(true, ConstraintProvenance::Structural()));
	}

	// New objective: minimize the rank-weighted repair sum. Each tier's total is already
	// pinned at its stage-1 optimum by the budget rows carried into this model, so this
	// only reselects *which* clauses carry the repair — preferring the earliest.
	for (auto &c : tiebreak.obj_coeffs) {
		c = 0.0;
	}
	for (idx_t i = 0; i < slacks.size(); i++) {
		const auto &sl = slacks[i];
		double coeff = SlackTierCoefficient(sl, sl.tier) * static_cast<double>(i + 1);
		tiebreak.obj_coeffs[sl.pos_col] = coeff;
		if (sl.neg_col != DConstants::INVALID_INDEX) {
			tiebreak.obj_coeffs[sl.neg_col] = coeff;
		}
	}
	return true;
}

namespace {

struct RemovalGroupInfo {
	idx_t id = DConstants::INVALID_INDEX;
	idx_t source_clause_id = DConstants::INVALID_INDEX;
};

static vector<RemovalGroupInfo> CollectRemovalGroups(const SolverModel &model) {
	std::map<idx_t, RemovalGroupInfo> by_group;
	auto record = [&](const DecideRowOrigin &origin) {
		if (origin.removal_group_id == DConstants::INVALID_INDEX) {
			return;
		}
		auto entry = by_group.emplace(origin.removal_group_id,
		                              RemovalGroupInfo {origin.removal_group_id, origin.source_clause_id});
		if (!entry.second && entry.first->second.source_clause_id == DConstants::INVALID_INDEX) {
			entry.first->second.source_clause_id = origin.source_clause_id;
		}
	};
	for (idx_t r = 0; r < model.rows.Count(); r++)
		record(OriginOf(model.rows[r]));
	for (const auto &row : model.quadratic_constraints)
		record(OriginOf(row));
	for (const auto &row : model.indicator_constraints)
		record(OriginOf(row));
	for (const auto &row : model.general_constraints)
		record(OriginOf(row));
	vector<RemovalGroupInfo> result;
	for (const auto &entry : by_group) {
		result.push_back(entry.second);
	}
	return result;
}

static ClauseEdit MakeDropEdit(const SolverModel &model, const RemovalGroupInfo &group) {
	ClauseEdit edit;
	edit.kind = REPAIR_REMOVE_RULE;
	if (group.source_clause_id < model.constraint_sources.size()) {
		edit.label = QuoteWrittenClause(model.constraint_sources, group.source_clause_id, model.source_text);
	} else {
		edit.label = "constraint " + to_string(group.id);
	}
	return edit;
}

enum class CandidateStatus : uint8_t { FEASIBLE, INFEASIBLE, ABORT };

//! A repair's edits under one amount reading.
struct PrintedRepair {
	vector<ClauseEdit> edits;
	//! The query repaired by `edits` (ApplyEdits), solved only for the reported candidate;
	//! empty for the last reading, which needs no certificate.
	SolverModel certificate;
};

struct RemovalCandidate {
	CandidateStatus status = CandidateStatus::ABORT;
	//! The repair under each distinct reading (AMOUNT_READINGS), tidiest first.
	vector<PrintedRepair> readings;
	double data_cost = 0.0;
	double editable_cost = 0.0;
	bool objective_unbounded = false;
	bool has_objective = false;
	double objective_value = 0.0;
	vector<idx_t> signature;
};

static double BudgetValue(const vector<TierBudget> &budgets, ElasticRepairTier tier) {
	for (const auto &budget : budgets) {
		if (budget.tier == tier) {
			return budget.value;
		}
	}
	return 0.0;
}

static RemovalCandidate SolveRemovalCandidate(const InfeasibleDiagnosisInput &input,
                                              const vector<ColumnProvenance> &columns,
                                              const vector<RemovalGroupInfo> &all_groups,
                                              const vector<idx_t> &selected_indices) {
	RemovalCandidate result;
	std::set<idx_t> dropped_ids;
	for (idx_t index : selected_indices) {
		dropped_ids.insert(all_groups[index].id);
		result.signature.push_back(all_groups[index].id);
	}
	SolverModel candidate_model = DropRemovalGroups(input.model, dropped_ids);
	ElasticModel elastic = BuildElasticModel(candidate_model, input.params.slack_scope);
	const auto &slacks = elastic.slacks;

	SolverModel stage1_model = elastic.model;
	vector<TierBudget> budgets;
	SolverResult stage1;
	// A pass that does not solve ends the candidate: an INFEASIBLE one rules the selection out, any other aborts the
	// search.
	auto solve_pass = [&](const SolverModel &model, SolverResult &pass) {
		pass = input.solve_model(model);
		if (pass.status == SolverStatus::INFEASIBLE) {
			result.status = CandidateStatus::INFEASIBLE;
			return false;
		}
		return pass.status == SolverStatus::OPTIMAL && !pass.solution.empty();
	};
	bool solved = false;
	const ElasticRepairTier tier_order[] = {
	    ElasticRepairTier::DATA_OFFSET,
	    ElasticRepairTier::EDITABLE_LOOSEN,
	};
	for (auto tier : tier_order) {
		if (!TierHasTerms(slacks, tier)) {
			continue;
		}
		SetTierObjective(stage1_model, slacks, tier);
		SolverResult pass;
		if (!solve_pass(stage1_model, pass)) {
			return result;
		}
		TierBudget budget = MakeTierBudget(pass.solution, slacks, tier);
		AddTierBudgetRow(stage1_model, slacks, budget);
		budgets.push_back(budget);
		stage1 = std::move(pass);
		solved = true;
	}
	if (!solved && !solve_pass(stage1_model, stage1)) {
		return result;
	}

	result.data_cost = BudgetValue(budgets, ElasticRepairTier::DATA_OFFSET);
	result.editable_cost = BudgetValue(budgets, ElasticRepairTier::EDITABLE_LOOSEN);
	vector<double> repair_solution = stage1.solution;
	// The source-order tie-break over the stage-1 repair; false when its solve gives no repair.
	auto tie_break_stage1 = [&]() {
		SolverModel tiebreak_model = stage1_model;
		if (!BuildTieBreakModel(tiebreak_model, slacks, /*frozen_point=*/nullptr)) {
			return true;
		}
		SolverResult tiebreak = input.solve_model(tiebreak_model);
		if (tiebreak.status != SolverStatus::OPTIMAL || tiebreak.solution.empty()) {
			return false;
		}
		repair_solution = std::move(tiebreak.solution);
		return true;
	};
	result.has_objective = HasObjective(candidate_model);
	if (result.has_objective) {
		SolverModel stage2_model = BuildStage2Model(elastic.model, slacks, candidate_model, budgets);
		SolverResult stage2 = input.solve_model(stage2_model);
		if (stage2.status == SolverStatus::OPTIMAL && !stage2.solution.empty()) {
			result.objective_value = stage2.objective_value;
			repair_solution = std::move(stage2.solution);
			SolverModel tiebreak_model = stage2_model;
			if (BuildTieBreakModel(tiebreak_model, slacks, &repair_solution)) {
				// The tie-break only chooses among repairs that cost the same; stage 2a's is already one of
				// them, so a pass the solver cannot finish (the frozen objective row is exact, and a barrier
				// QCP can stop short of it) keeps it.
				SolverResult tiebreak = input.solve_model(tiebreak_model);
				if (tiebreak.status == SolverStatus::OPTIMAL && !tiebreak.solution.empty()) {
					repair_solution = std::move(tiebreak.solution);
				}
			}
		} else if (stage2.status == SolverStatus::UNBOUNDED) {
			result.objective_unbounded = true;
			if (!tie_break_stage1()) {
				return result;
			}
		} else {
			// INF_OR_UNBD, timeout, suboptimal, and backend errors are not comparable
			// candidates. Never return a partial diagnosis from a partially searched layer.
			return result;
		}
	} else if (!tie_break_stage1()) {
		return result;
	}

	// Certify-then-report: the tidiest reading (to nearest, noise dropped) reads as the user
	// would write it but can fall short of a repair; the last (outward, every amount) repairs
	// whenever the solver's point did. A reading equal to the one before adds nothing, so one
	// that needs no rounding costs no solve. The caller certifies the readings in order, for
	// the candidate it reports only, and prints the first the query accepts.
	vector<vector<double>> distinct;
	for (const auto &reading : AMOUNT_READINGS) {
		vector<double> amounts = PrintedAmounts(slacks, repair_solution, reading);
		if (distinct.empty() || amounts != distinct.back()) {
			distinct.push_back(std::move(amounts));
		}
	}
	for (idx_t i = 0; i < distinct.size(); i++) {
		PrintedRepair printed;
		printed.edits = ReadElasticEdits(slacks, distinct[i], candidate_model, columns, input.params.slack_scope);
		for (idx_t index : selected_indices) {
			printed.edits.push_back(MakeDropEdit(input.model, all_groups[index]));
		}
		if (i + 1 < distinct.size()) {
			printed.certificate = ApplyEdits(elastic.model, slacks, distinct[i]);
		}
		result.readings.push_back(std::move(printed));
	}
	result.status = CandidateStatus::FEASIBLE;
	return result;
}

static int CompareDisplayed(double lhs, double rhs) {
	double a = SnapDiagnosticValue(lhs);
	double b = SnapDiagnosticValue(rhs);
	return a < b ? -1 : (a > b ? 1 : 0);
}

static bool BetterCandidate(const RemovalCandidate &lhs, const RemovalCandidate &rhs) {
	int cmp = CompareDisplayed(lhs.data_cost, rhs.data_cost);
	if (cmp != 0)
		return cmp < 0;
	cmp = CompareDisplayed(lhs.editable_cost, rhs.editable_cost);
	if (cmp != 0)
		return cmp < 0;
	if (lhs.objective_unbounded != rhs.objective_unbounded)
		return lhs.objective_unbounded;
	if (!lhs.objective_unbounded && lhs.has_objective && rhs.has_objective) {
		cmp = CompareDisplayed(lhs.objective_value, rhs.objective_value);
		if (cmp != 0)
			return cmp < 0;
	}
	return std::lexicographical_compare(lhs.signature.begin(), lhs.signature.end(), rhs.signature.begin(),
	                                    rhs.signature.end());
}

static bool EnumerateCombinations(idx_t n, idx_t choose, idx_t start, vector<idx_t> &current,
                                  const std::function<bool(const vector<idx_t> &)> &visit) {
	if (current.size() == choose) {
		return visit(current);
	}
	idx_t needed = choose - current.size();
	for (idx_t i = start; i + needed <= n; i++) {
		current.push_back(i);
		if (!EnumerateCombinations(n, choose, i + 1, current, visit)) {
			return false;
		}
		current.pop_back();
	}
	return true;
}

} // namespace

DecideDiagnostic DiagnoseInfeasible(const InfeasibleDiagnosisInput &input) {
	if (!input.solve_model) {
		return DecideDiagnostic();
	}
	vector<ColumnProvenance> columns =
	    BuildColumnProvenance(input.indexer, input.var_labels, input.var_is_aux, input.global_variable_labels);
	// A bound no assignment can reach has no edit to read off a solve; its finding leaves the bound to the user, so
	// no objective follows it.
	auto unreachable = CollectUnreachableClauses(input.model, columns, input.params.slack_scope == "expanded");
	if (!unreachable.empty()) {
		return BuildInfeasibleDiagnostic(unreachable);
	}

	vector<RemovalGroupInfo> groups = CollectRemovalGroups(input.model);
	if (groups.empty() && BuildElasticModel(input.model, input.params.slack_scope).slacks.empty()) {
		return DecideDiagnostic();
	}
	for (idx_t cardinality = 0; cardinality <= groups.size(); cardinality++) {
		vector<idx_t> current;
		bool found = false;
		bool aborted = false;
		RemovalCandidate best;
		EnumerateCombinations(groups.size(), cardinality, 0, current, [&](const vector<idx_t> &selection) {
			RemovalCandidate candidate = SolveRemovalCandidate(input, columns, groups, selection);
			if (candidate.status == CandidateStatus::ABORT) {
				aborted = true;
				return false;
			}
			if (candidate.status == CandidateStatus::INFEASIBLE) {
				return true;
			}
			if (!found || BetterCandidate(candidate, best)) {
				best = std::move(candidate);
				found = true;
			}
			return true;
		});
		if (aborted) {
			return DecideDiagnostic();
		}
		if (!found) {
			continue;
		}
		// The first reading a solve certifies prints. A certificate that is infeasible, out of
		// time or unsolved moves on; the last reading repairs by construction.
		idx_t printed = 0;
		while (printed + 1 < best.readings.size() &&
		       input.solve_model(best.readings[printed].certificate).status != SolverStatus::OPTIMAL) {
			printed++;
		}
		const auto &edits = best.readings[printed].edits;
		if (edits.empty()) {
			return DecideDiagnostic();
		}
		// The model minimizes, so an edited query with no finite optimum reads -inf; a MAXIMIZE query shows the value
		// as it wrote it.
		const double minimized =
		    best.objective_unbounded ? -std::numeric_limits<double>::infinity() : best.objective_value;
		const double shown = input.negate_shown_objective ? 0.0 - minimized : minimized;
		return BuildInfeasibleDiagnostic(edits, best.has_objective, SnapDiagnosticValue(shown));
	}
	// No set of removals and loosenings of the clauses the user wrote restores feasibility: the conflict reaches a
	// fixed part of the query, and the caller reports the outcome alone.
	return DecideDiagnostic();
}

} // namespace duckdb
