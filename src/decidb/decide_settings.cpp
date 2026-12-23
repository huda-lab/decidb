#include "duckdb/decidb/decide_settings.hpp"

#include "duckdb/common/exception.hpp"
#include "duckdb/common/string_util.hpp"
#include "duckdb/main/client_context.hpp"
#include "duckdb/main/config.hpp"

namespace duckdb {

// Each setting has one reader of its value, which refuses a value out of its range. SET reads a value through it before
// the value is stored, and a query reads the stored one through it again: DuckDB stores a value given when the database
// opens (`connect(config=...)`) without running the setting's callback.

static double ReadTimeLimit(const Value &value) {
	if (value.IsNull() || !(value.GetValue<double>() > 0.0)) {
		throw InvalidInputException("decide_time_limit must be > 0; got %s", value.ToString());
	}
	return value.GetValue<double>();
}

static double ReadOptimalityGap(const Value &value) {
	if (value.IsNull() || !(value.GetValue<double>() >= 0.0)) {
		throw InvalidInputException("decide_optimality_gap must be >= 0; got %s", value.ToString());
	}
	return value.GetValue<double>();
}

static DiagnoseDetail ReadDiagnoseDetail(const Value &value) {
	auto detail = StringUtil::Lower(value.ToString());
	if (detail == "summary") {
		return DiagnoseDetail::SUMMARY;
	}
	if (detail == "full") {
		return DiagnoseDetail::FULL;
	}
	throw InvalidInputException("diagnose_detail must be 'summary' or 'full'; got '%s'", value.ToString());
}

static SolverBackend ReadSolver(const Value &value) {
	auto name = value.ToString();
	if (StringUtil::CIEquals(name, "auto")) {
		return SolverBackend();
	}
	auto solver = SolverRegistry::Find(name);
	if (!solver.IsValid()) {
		string names = "'auto'";
		for (auto &backend : SolverRegistry::Backends()) {
			names += string(", '") + backend.Name() + "'";
		}
		throw InvalidInputException("decide_solver must be one of %s; got '%s'", names, name);
	}
	if (!solver.IsAvailable()) {
		throw InvalidInputException("decide_solver '%s' is not available on this installation", solver.Name());
	}
	return solver;
}

static void TimeLimitSetCallback(ClientContext &, SetScope, Value &parameter) {
	ReadTimeLimit(parameter);
}

static void OptimalityGapSetCallback(ClientContext &, SetScope, Value &parameter) {
	ReadOptimalityGap(parameter);
}

static void DiagnoseDetailSetCallback(ClientContext &, SetScope, Value &parameter) {
	ReadDiagnoseDetail(parameter);
	parameter = Value(StringUtil::Lower(parameter.ToString()));
}

static void SolverSetCallback(ClientContext &, SetScope, Value &parameter) {
	ReadSolver(parameter);
	parameter = Value(StringUtil::Lower(parameter.ToString()));
}

// A range frame reads, for each window, every row of every position it selects: a frame from `first` to `last` over
// n rows of one peer each reads n values per timeline, but one relative to the anchor over n tied rows reads n per
// anchor. This caps what one frame may list, so a query whose frame would read billions of values is refused in its
// own words instead of exhausting memory.
static constexpr int64_t DECIDE_FRAME_LIMIT_DEFAULT = 10000000;

static void FrameLimitSetCallback(ClientContext &, SetScope, Value &parameter) {
	if (parameter.GetValue<int64_t>() < 1) {
		throw InvalidInputException("decide_frame_limit must be >= 1; got " + parameter.ToString() + ".");
	}
}

void RegisterDecideSettings(DBConfig &config) {
	config.AddExtensionOption("decide_solver",
	                          "How a DECIDE query is answered: auto (default) computes the answer without a solver where "
	                          "it can, and otherwise uses Gurobi if it is installed, else HiGHS; gurobi or highs always "
	                          "uses that solver.",
	                          LogicalType::VARCHAR, Value("auto"), SolverSetCallback);
	config.AddExtensionOption("decide_time_limit",
	                          "The seconds one solve of a DECIDE query may run. A solve that reaches it stops.",
	                          LogicalType::DOUBLE, Value::DOUBLE(DECIDE_DEFAULT_TIME_LIMIT_SECONDS),
	                          TimeLimitSetCallback);
	config.AddExtensionOption("decide_optimality_gap",
	                          "How far from the best possible the answer of a DECIDE query may be, as a fraction of it. "
	                          "0 (default) returns the best; 1e-4 accepts an answer within 0.01% of it.",
	                          LogicalType::DOUBLE, Value::DOUBLE(0.0), OptimalityGapSetCallback);
	config.AddExtensionOption("diagnose_detail",
	                          "What DIAGNOSE reports for a query with no solution: summary (default) gives one repair "
	                          "per clause, full gives one per row or group that needs it.",
	                          LogicalType::VARCHAR, Value("summary"), DiagnoseDetailSetCallback);
	// Frame expansion limit (expressivity knob, beside the L0 threshold).
	config.AddExtensionOption(
	    "decide_frame_limit",
	    "Range frame selectors (agg(from ... to ...: e) over (...)): the most values one frame may read across its "
	    "ranges -- every row of every selected position, and every else standing in for a missing one. A frame "
	    "reading more is refused. Must be >= 1. Default 10000000.",
	    LogicalType::BIGINT, Value::BIGINT(DECIDE_FRAME_LIMIT_DEFAULT), FrameLimitSetCallback);
}

static Value GetDecideSetting(ClientContext &context, const char *name) {
	Value value;
	bool found = context.TryGetCurrentSetting(name, value);
	D_ASSERT(found);
	(void)found;
	return value;
}

SolverBackend GetDecideSolver(ClientContext &context) {
	return ReadSolver(GetDecideSetting(context, "decide_solver"));
}

double GetDecideTimeLimit(ClientContext &context) {
	return ReadTimeLimit(GetDecideSetting(context, "decide_time_limit"));
}

double GetDecideOptimalityGap(ClientContext &context) {
	return ReadOptimalityGap(GetDecideSetting(context, "decide_optimality_gap"));
}

DiagnoseDetail GetDiagnoseDetail(ClientContext &context) {
	return ReadDiagnoseDetail(GetDecideSetting(context, "diagnose_detail"));
}

idx_t GetDecideFrameLimit(ClientContext &context) {
	return static_cast<idx_t>(GetDecideSetting(context, "decide_frame_limit").GetValue<int64_t>());
}

} // namespace duckdb
