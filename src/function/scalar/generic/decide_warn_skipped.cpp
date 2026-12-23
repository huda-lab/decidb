#include "duckdb/common/decide_value_messages.hpp"
#include "duckdb/function/scalar/generic_functions.hpp"

#include <cstdio>

namespace duckdb {

//! The arguments alternate: a clause as written, then how many of its instances are skipped for missing data.
static void DecideWarnSkippedFunction(DataChunk &args, ExpressionState &state, Vector &result) {
	for (idx_t row = 0; row < args.size(); row++) {
		vector<pair<string, idx_t>> clauses;
		for (idx_t i = 0; i + 1 < args.ColumnCount(); i += 2) {
			clauses.emplace_back(StringValue::Get(args.data[i].GetValue(row)),
			                     NumericCast<idx_t>(BigIntValue::Get(args.data[i + 1].GetValue(row))));
		}
		fputs(DecideSkippedInstancesWarning(clauses).c_str(), stderr);
	}
	result.SetVectorType(VectorType::CONSTANT_VECTOR);
	ConstantVector::GetData<bool>(result)[0] = true;
}

ScalarFunction InternalDecideWarnSkippedFun::GetFunction() {
	ScalarFunction fun("__internal_decide_warn_skipped", {}, LogicalType::BOOLEAN, DecideWarnSkippedFunction);
	fun.varargs = LogicalType::ANY;
	// It has a side effect, so no plan may fold it.
	fun.stability = FunctionStability::VOLATILE;
	return fun;
}

} // namespace duckdb
