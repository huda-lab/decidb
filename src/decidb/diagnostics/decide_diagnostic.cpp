#include "duckdb/decidb/diagnostics/decide_diagnostic.hpp"

#include "duckdb/common/exception.hpp"
#include "duckdb/common/string_util.hpp"
#include "duckdb/common/types/data_chunk.hpp"
#include "duckdb/main/client_context.hpp"
#include "duckdb/main/config.hpp"

namespace duckdb {

//===----------------------------------------------------------------------===//
// Engine tuning settings. None of these starts a diagnosis: only the DIAGNOSE
// statement prefix does that.
//===----------------------------------------------------------------------===//

static bool IsValidSlackScope(const string &scope) {
	return scope == "query" || scope == "expanded";
}

static void SlackScopeSetCallback(ClientContext &context, SetScope scope, Value &parameter) {
	string mode = StringUtil::Lower(parameter.ToString());
	if (!IsValidSlackScope(mode)) {
		throw InvalidInputException("diagnose_decide_infeasible_slack_scope must be 'query' or 'expanded'; got '" +
		                            parameter.ToString() + "'");
	}
	parameter = Value(mode); // normalize to lowercase
}

// L0 (norm(e, 0)) nonzero threshold. The reverse indicator link `ABS(e) >= tol*z`
// is violated by exactly `tol` at the boundary (e = 0, z = 1); if `tol` were at or
// below the solver feasibility tolerance (~1e-6) the solver would accept it and the
// indicator would not bite, silently reintroducing the over-count. Enforce a floor
// comfortably above it.
static constexpr double DECIDE_L0_TOLERANCE_DEFAULT = 1e-4;
static constexpr double DECIDE_L0_TOLERANCE_FLOOR = 1e-5;

static void L0ToleranceSetCallback(ClientContext &context, SetScope scope, Value &parameter) {
	double v = parameter.GetValue<double>();
	if (!(v >= DECIDE_L0_TOLERANCE_FLOOR)) {
		throw InvalidInputException("decide_l0_tolerance must be at least 1e-5; got " + parameter.ToString());
	}
}

// A range frame reads, for each window, every row of every position it selects: a frame from `first` to `last` over
// n rows of one peer each reads n values per timeline, but one relative to the anchor over n tied rows reads n per
// anchor. This caps what one frame may list, so a query whose frame would read billions of values is refused in its
// own words instead of exhausting memory.
static constexpr int64_t DECIDE_FRAME_LIMIT_DEFAULT = 10000000;

static void FrameLimitSetCallback(ClientContext &context, SetScope scope, Value &parameter) {
	if (parameter.GetValue<int64_t>() < 1) {
		throw InvalidInputException("decide_frame_limit must be >= 1; got " + parameter.ToString() + ".");
	}
}

static void MipGapSetCallback(ClientContext &context, SetScope scope, Value &parameter) {
	double v = parameter.GetValue<double>();
	if (!(v >= 0.0)) {
		throw InvalidInputException("decide_mip_gap must be >= 0; got " + parameter.ToString() + ".");
	}
}

void RegisterDecideDiagnosticOptions(DBConfig &config) {
	config.AddExtensionOption("diagnose_decide_infeasible_slack_scope",
	                          "Infeasible diagnosis: slack granularity. query (default): one edit per SQL-level knob "
	                          "— a data-backed RHS (`x <= col`) reports a virtual query offset (`x <= col + delta`) "
	                          "plus a conflict profile. expanded: one edit per emitted relaxable row/group — a "
	                          "diagnostic profile of which generated constraints are tight, not a directly pasteable "
	                          "SQL edit.",
	                          LogicalType::VARCHAR, Value("query"), SlackScopeSetCallback);
	// L0 nonzero threshold (expressivity knob, registered here with the other DECIDE
	// session options). norm(e, 0) counts a row as nonzero when |e| >= this value.
	config.AddExtensionOption("decide_l0_tolerance",
	                          "norm(expr, 0) (L0 count of nonzeros): a row counts as nonzero when |expr| is at "
	                          "least this value. Must exceed the solver feasibility tolerance (~1e-6) to be "
	                          "enforced, so >= 1e-5. Default 1e-4. Lower it toward the floor for small-magnitude "
	                          "data; raise it to treat larger residuals as zero.",
	                          LogicalType::DOUBLE, Value::DOUBLE(DECIDE_L0_TOLERANCE_DEFAULT), L0ToleranceSetCallback);
	// Frame expansion limit (expressivity knob, beside the L0 threshold).
	config.AddExtensionOption(
	    "decide_frame_limit",
	    "Range frame selectors (agg(from ... to ...: e) over (...)): the most values one frame may read across its "
	    "ranges -- every row of every selected position, and every else standing in for a missing one. A frame "
	    "reading more is refused. Must be >= 1. Default 10000000.",
	    LogicalType::BIGINT, Value::BIGINT(DECIDE_FRAME_LIMIT_DEFAULT), FrameLimitSetCallback);
	config.AddExtensionOption(
	    "decide_mip_gap",
	    "Relative gap at which a DECIDE solve may stop with a near-optimal answer. Default 0: the answer is the "
	    "optimum. 1e-4 accepts an answer within 0.01% of it.",
	    LogicalType::DOUBLE, Value::DOUBLE(0.0), MipGapSetCallback);
}

double GetDecideMipGap(ClientContext &context) {
	Value value;
	// The option is registered with a default, and its callback rejects a negative gap.
	bool found = context.TryGetCurrentSetting("decide_mip_gap", value);
	D_ASSERT(found && !value.IsNull());
	(void)found;
	return value.GetValue<double>();
}

idx_t GetDecideFrameLimit(ClientContext &context) {
	Value value;
	// The option is registered with a default, and its callback rejects a limit below 1.
	bool found = context.TryGetCurrentSetting("decide_frame_limit", value);
	D_ASSERT(found && !value.IsNull());
	(void)found;
	return static_cast<idx_t>(value.GetValue<int64_t>());
}

double GetDecideL0Tolerance(ClientContext &context) {
	Value value;
	if (context.TryGetCurrentSetting("decide_l0_tolerance", value) && !value.IsNull()) {
		double v = value.GetValue<double>();
		// The set-callback enforces the floor, but a direct settings write could bypass
		// it; clamp defensively so the indicator link always bites.
		return v < DECIDE_L0_TOLERANCE_FLOOR ? DECIDE_L0_TOLERANCE_FLOOR : v;
	}
	return DECIDE_L0_TOLERANCE_DEFAULT;
}

DecideDiagParams GetDecideDiagnosticParams(ClientContext &context) {
	DecideDiagParams params; // defaults
	Value value;
	if (context.TryGetCurrentSetting("diagnose_decide_infeasible_slack_scope", value) && !value.IsNull()) {
		// The set-callback validates/normalizes; default to "query" defensively on any
		// unrecognized value written directly to the settings.
		string scope = StringUtil::Lower(value.ToString());
		params.slack_scope = IsValidSlackScope(scope) ? scope : "query";
	}
	return params;
}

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
