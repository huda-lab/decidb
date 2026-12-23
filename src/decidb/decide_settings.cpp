#include "duckdb/decidb/decide_settings.hpp"

#include "duckdb/common/exception.hpp"
#include "duckdb/common/string_util.hpp"
#include "duckdb/main/client_context.hpp"
#include "duckdb/main/config.hpp"

namespace duckdb {

//! The value of a registered setting: each has a default, and its callback refused any value out of its range.
static Value GetDecideSetting(ClientContext &context, const char *name) {
	Value value;
	bool found = context.TryGetCurrentSetting(name, value);
	D_ASSERT(found && !value.IsNull());
	(void)found;
	return value;
}

static void TimeLimitSetCallback(ClientContext &, SetScope, Value &parameter) {
	if (parameter.IsNull() || !(parameter.GetValue<double>() > 0.0)) {
		throw InvalidInputException("decide_time_limit must be > 0; got %s", parameter.ToString());
	}
}

static void OptimalityGapSetCallback(ClientContext &, SetScope, Value &parameter) {
	if (parameter.IsNull() || !(parameter.GetValue<double>() >= 0.0)) {
		throw InvalidInputException("decide_optimality_gap must be >= 0; got %s", parameter.ToString());
	}
}

static void DiagnoseDetailSetCallback(ClientContext &, SetScope, Value &parameter) {
	auto detail = StringUtil::Lower(parameter.ToString());
	if (detail != "summary" && detail != "full") {
		throw InvalidInputException("diagnose_detail must be 'summary' or 'full'; got '%s'", parameter.ToString());
	}
	parameter = Value(detail);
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

double GetDecideTimeLimit(ClientContext &context) {
	return GetDecideSetting(context, "decide_time_limit").GetValue<double>();
}

double GetDecideOptimalityGap(ClientContext &context) {
	return GetDecideSetting(context, "decide_optimality_gap").GetValue<double>();
}

DiagnoseDetail GetDiagnoseDetail(ClientContext &context) {
	return GetDecideSetting(context, "diagnose_detail").GetValue<string>() == "full" ? DiagnoseDetail::FULL
	                                                                                 : DiagnoseDetail::SUMMARY;
}

idx_t GetDecideFrameLimit(ClientContext &context) {
	return static_cast<idx_t>(GetDecideSetting(context, "decide_frame_limit").GetValue<int64_t>());
}

} // namespace duckdb
