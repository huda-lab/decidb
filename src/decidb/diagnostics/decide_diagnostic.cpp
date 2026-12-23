#include "duckdb/decidb/diagnostics/decide_diagnostic.hpp"

#include "duckdb/common/exception.hpp"
#include "duckdb/common/string_util.hpp"
#include "duckdb/common/types/data_chunk.hpp"
#include "duckdb/main/client_context.hpp"
#include "duckdb/main/config.hpp"

namespace duckdb {

//===----------------------------------------------------------------------===//
// Diagnosis construction + statement-scoped handoff
//===----------------------------------------------------------------------===//

DecideDiagnostic BuildUnboundedDiagnostic(const vector<VarEscape> &escapes) {
	// Precondition: at least one named escaping variable. The caller reports the outcome alone when the ray names
	// nothing (a quadratic model attaches no ray, or only internal auxiliaries escaped).
	D_ASSERT(!escapes.empty());
	DecideDiagnostic diag;
	diag.valid = true;
	diag.outcome = "unbounded";
	for (const auto &ve : escapes) {
		// Name what to add, never the bound: DeciDB knows the decision needs a ceiling (a floor, when it falls);
		// only the user knows where.
		DiagnosticFinding f;
		f.clause = ve.declaration;
		f.repair = ve.bound_lhs + (ve.direction == EscapeDirection::NEGATIVE ? " >= <floor>" : " <= <cap>");
		f.kind = "add bound";
		f.applies_to = ve.applies_to;
		diag.findings.push_back(std::move(f));
	}
	return diag;
}

DecideDiagnostic BuildInfeasibleDiagnostic(const vector<ClauseEdit> &edits, bool has_objective, double objective) {
	// Precondition: at least one edit. The engine returns an invalid diagnosis (so the caller reports the outcome
	// alone) when nothing is loosenable or every slack came back zero, so this never builds a content-free edit list.
	D_ASSERT(!edits.empty());
	DecideDiagnostic diag;
	diag.valid = true;
	diag.outcome = "infeasible";
	for (const auto &e : edits) {
		DiagnosticFinding f;
		f.clause = e.label;
		f.repair = e.suggestion;
		f.kind = e.kind;
		f.applies_to = e.applies_to;
		diag.findings.push_back(std::move(f));
	}
	// What the objective reaches once the edits above are applied. A fact of the whole edited query, so it names no
	// clause.
	if (has_objective) {
		DiagnosticFinding f;
		f.has_objective = true;
		f.objective = objective;
		diag.findings.push_back(std::move(f));
	}
	return diag;
}

DecideDiagnostic BuildOutcomeDiagnostic(const string &outcome) {
	DecideDiagnostic diag;
	diag.valid = true;
	diag.outcome = outcome;
	diag.findings.push_back(DiagnosticFinding());
	return diag;
}

void GetDecideDiagnoseSchema(vector<string> &names, vector<LogicalType> &types) {
	names = {"outcome", "clause", "repair", "kind", "applies_to", "objective"};
	types = {LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::VARCHAR,
	         LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::DOUBLE};
}

void RenderDecideDiagnostic(const DecideDiagnostic &diag, idx_t &offset, DataChunk &output) {
	idx_t count = 0;
	auto text = [](const string &v) {
		return v.empty() ? Value() : Value(v);
	};
	while (offset < diag.findings.size() && count < STANDARD_VECTOR_SIZE) {
		const auto &f = diag.findings[offset++];
		idx_t col = 0;
		output.SetValue(col++, count, Value(diag.outcome));
		output.SetValue(col++, count, text(f.clause));
		output.SetValue(col++, count, text(f.repair));
		output.SetValue(col++, count, text(f.kind));
		// A key value may be the empty string, so applies_to is NULL only on a row that names no clause.
		output.SetValue(col++, count, f.clause.empty() ? Value() : Value(f.applies_to));
		output.SetValue(col, count, f.has_objective ? Value::DOUBLE(f.objective) : Value());
		count++;
	}
	output.SetCardinality(count);
}

void StashDecideDiagnostic(ClientContext &context, DecideDiagnostic diag) {
	auto state = context.registered_state->GetOrCreate<DecideDiagnosticState>(DECIDE_DIAGNOSTIC_STATE_KEY);
	state->latest = std::move(diag);
}

void ClearDecideDiagnostic(ClientContext &context) {
	// Only clear if the handoff exists — a solve that never diagnosed anything has nothing
	// to invalidate, and no reason to create the state.
	auto state = context.registered_state->Get<DecideDiagnosticState>(DECIDE_DIAGNOSTIC_STATE_KEY);
	if (state) {
		state->latest = DecideDiagnostic();
	}
}

DecideDiagnostic TakeDecideDiagnostic(ClientContext &context) {
	auto state = context.registered_state->Get<DecideDiagnosticState>(DECIDE_DIAGNOSTIC_STATE_KEY);
	if (!state) {
		return DecideDiagnostic();
	}
	// Consume it: the handoff exists only to cross from the DECIDE operator to the
	// DIAGNOSE operator above it within one statement, so nothing may read it twice.
	DecideDiagnostic taken = std::move(state->latest);
	state->latest = DecideDiagnostic();
	return taken;
}

} // namespace duckdb
