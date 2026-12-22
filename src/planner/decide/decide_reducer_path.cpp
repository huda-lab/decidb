//===----------------------------------------------------------------------===//
//                         DecidB
//
// src/planner/decide/decide_reducer_path.cpp
//
// The path rule (language/guide.md §5.5); see decide_reducer_path.hpp.
//
//===----------------------------------------------------------------------===//
#include "duckdb/planner/decide/decide_reducer_path.hpp"

#include "duckdb/common/enums/decide.hpp"
#include "duckdb/common/string_util.hpp"
#include "duckdb/planner/expression/bound_conjunction_expression.hpp"
#include "duckdb/planner/expression/bound_decide_null_test_expression.hpp"
#include "duckdb/planner/expression_iterator.hpp"

namespace duckdb {

bool TryGetDecideFrame(const Expression &expr, idx_t &frame) {
	if (expr.GetExpressionClass() != ExpressionClass::BOUND_DECIDE_FRAME) {
		return false;
	}
	frame = expr.Cast<BoundDecideFrameExpression>().frame;
	return true;
}

bool IsDecideCount(const Expression &expr, const BoundDecide &bound) {
	idx_t frame;
	if (TryGetDecideFrame(expr, frame)) {
		return bound.frames[frame].range && bound.frames[frame].reducer == DecideReducerKind::COUNT;
	}
	return expr.GetExpressionClass() == ExpressionClass::BOUND_DECIDE_REDUCER &&
	       expr.Cast<BoundDecideReducerExpression>().kind == DecideReducerKind::COUNT;
}

unique_ptr<Expression> DecideFrameFold(const DecideFrameSpec &spec, const BoundDecideFrameExpression &frame) {
	if (!spec.reduce) {
		return nullptr;
	}
	auto &reduce = spec.reduce->Cast<BoundAggregateExpression>();
	vector<unique_ptr<Expression>> arguments;
	for (auto &child : frame.children) {
		arguments.push_back(child->Copy());
	}
	auto fold = make_uniq<BoundAggregateExpression>(reduce.function, std::move(arguments), nullptr,
	                                                reduce.bind_info ? reduce.bind_info->Copy() : nullptr,
	                                                AggregateType::NON_DISTINCT);
	fold->return_type = reduce.return_type;
	fold->alias = frame.GetAlias();
	fold->query_location = frame.GetQueryLocation();
	return std::move(fold);
}

bool ContainsDecideFrame(const Expression &expr) {
	idx_t frame;
	if (TryGetDecideFrame(expr, frame)) {
		return true;
	}
	bool found = false;
	ExpressionIterator::EnumerateChildren(
	    expr, [&](const Expression &child) { found = found || ContainsDecideFrame(child); });
	return found;
}

//! The conjuncts of a reducer's filter that its `when` wrote. Its NULL tests (BoundDecideNullTestExpression) drop its
//! own members only: a reducer inside reads its group whole.
static void AddWrittenConditions(const Expression &filter, vector<const Expression *> &out) {
	if (filter.GetExpressionClass() == ExpressionClass::BOUND_DECIDE_NULL_TEST) {
		return;
	}
	if (filter.GetExpressionType() == ExpressionType::CONJUNCTION_AND) {
		for (auto &child : filter.Cast<BoundConjunctionExpression>().children) {
			AddWrittenConditions(*child, out);
		}
		return;
	}
	out.push_back(&filter);
}

DecideReducerPath DecideReducerPath::Below(const BoundDecideReducerExpression &reducer) const {
	auto below = *this;
	if (reducer.filter) {
		AddWrittenConditions(*reducer.filter, below.conditions);
	}
	below.keys.push_back(reducer.by);
	return below;
}

unique_ptr<Expression> DecideReducerPath::Rows() const {
	if (conditions.empty()) {
		return nullptr;
	}
	if (conditions.size() == 1) {
		return conditions[0]->Copy();
	}
	auto all = make_uniq<BoundConjunctionExpression>(ExpressionType::CONJUNCTION_AND);
	for (auto *condition : conditions) {
		all->children.push_back(condition->Copy());
	}
	return std::move(all);
}

vector<idx_t> DecideReducerPath::KeysOf(idx_t own) const {
	auto result = keys;
	result.push_back(own);
	return result;
}

idx_t FindOrCreateDecidePathKey(const vector<idx_t> &path_keys, vector<DecideKey> &keys) {
	vector<DecideKeyElement> elements;
	vector<string> texts;
	for (auto key : path_keys) {
		if (key == DConstants::INVALID_INDEX) {
			continue;
		}
		for (auto &element : DecideKeyElements(keys, key)) {
			elements.push_back(element.Copy());
		}
		texts.push_back(DecideKeyText(keys, key));
	}
	return FindOrCreateDecideKey(std::move(elements), StringUtil::Join(texts, ", "), keys);
}

} // namespace duckdb
