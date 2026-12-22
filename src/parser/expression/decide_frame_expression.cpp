#include "duckdb/parser/expression/decide_frame_expression.hpp"

#include "duckdb/common/types/hash.hpp"
#include "duckdb/parser/expression/constant_expression.hpp"

namespace duckdb {

DecideFrameExpression::DecideFrameExpression()
    : ParsedExpression(ExpressionType::DECIDE_FRAME, ExpressionClass::DECIDE_FRAME) {
}

DecideFrameExpression::DecideFrameExpression(int64_t from_k, int64_t to_k, int64_t every,
                                             unique_ptr<ParsedExpression> from_offset_p,
                                             unique_ptr<ParsedExpression> to_offset_p,
                                             unique_ptr<ParsedExpression> stride_p)
    : DecideFrameExpression() {
	auto stored = [](int64_t count, unique_ptr<ParsedExpression> offset) -> unique_ptr<ParsedExpression> {
		if (count > 1) {
			return make_uniq<ConstantExpression>(Value::INTEGER(NumericCast<int32_t>(count)));
		}
		return offset;
	};
	from_offset = stored(from_k, std::move(from_offset_p));
	to_offset = stored(to_k, std::move(to_offset_p));
	stride = stored(every, std::move(stride_p));
}

string DecideFrameExpression::PositionToString(DecideFrameAnchor anchor, const unique_ptr<ParsedExpression> &offset) {
	const auto written = offset ? offset->ToString() + " " : string();
	switch (anchor) {
	case DecideFrameAnchor::FIRST:
		return "first";
	case DecideFrameAnchor::LAST:
		return "last";
	case DecideFrameAnchor::PREVIOUS:
		return written + "previous";
	case DecideFrameAnchor::NEXT:
		return written + "next";
	default:
		throw InternalException("unknown DECIDE frame anchor");
	}
}

//! As written, the defaults omitted (asc, every 1, an offset of 1, one timeline).
string DecideFrameExpression::ToString() const {
	string result;
	if (IsRange()) {
		result = reducer + "(from " + PositionToString(from, from_offset) + " to " + PositionToString(to, to_offset);
		if (stride) {
			result += " every " + stride->ToString();
		}
	} else {
		result = "at(" + PositionToString(from, from_offset);
	}
	if (fallback) {
		result += " else " + fallback->ToString();
	} else if (all) {
		result += " all";
	}
	result += ": " + payload->ToString() + ") over (" + order->ToString();
	if (descending) {
		result += " desc";
	}
	if (cyclic) {
		result += " cyclic";
	}
	for (idx_t i = 0; i < within.size(); i++) {
		result += (i == 0 ? " within " : ", ") + within[i]->ToString();
	}
	return result + ")";
}

bool DecideFrameExpression::Equal(const DecideFrameExpression &a, const DecideFrameExpression &b) {
	if (a.reducer != b.reducer || a.from != b.from || a.to != b.to || a.all != b.all || a.descending != b.descending ||
	    a.cyclic != b.cyclic) {
		return false;
	}
	if (!ParsedExpression::Equals(a.from_offset, b.from_offset) ||
	    !ParsedExpression::Equals(a.to_offset, b.to_offset) || !ParsedExpression::Equals(a.stride, b.stride)) {
		return false;
	}
	if (!ParsedExpression::Equals(a.payload, b.payload) || !ParsedExpression::Equals(a.fallback, b.fallback) ||
	    !ParsedExpression::Equals(a.order, b.order)) {
		return false;
	}
	return ParsedExpression::ListEquals(a.within, b.within);
}

hash_t DecideFrameExpression::Hash() const {
	hash_t result = ParsedExpression::Hash();
	result = CombineHash(result, duckdb::Hash(reducer.c_str()));
	result = CombineHash(result, duckdb::Hash<uint8_t>(static_cast<uint8_t>(from)));
	result = CombineHash(result, duckdb::Hash<uint8_t>(static_cast<uint8_t>(to)));
	result = CombineHash(result, duckdb::Hash<bool>(all));
	result = CombineHash(result, duckdb::Hash<bool>(descending));
	return CombineHash(result, duckdb::Hash<bool>(cyclic));
}

unique_ptr<ParsedExpression> DecideFrameExpression::Copy() const {
	auto copy = make_uniq<DecideFrameExpression>();
	copy->CopyProperties(*this);
	copy->reducer = reducer;
	copy->from = from;
	copy->from_offset = from_offset ? from_offset->Copy() : nullptr;
	copy->to = to;
	copy->to_offset = to_offset ? to_offset->Copy() : nullptr;
	copy->stride = stride ? stride->Copy() : nullptr;
	copy->all = all;
	copy->payload = payload->Copy();
	copy->fallback = fallback ? fallback->Copy() : nullptr;
	copy->order = order->Copy();
	copy->descending = descending;
	copy->cyclic = cyclic;
	for (auto &key : within) {
		copy->within.push_back(key->Copy());
	}
	return std::move(copy);
}

} // namespace duckdb
