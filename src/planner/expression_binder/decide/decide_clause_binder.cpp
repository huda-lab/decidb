#include "duckdb/common/enums/expression_type.hpp"
#include "duckdb/parser/expression/between_expression.hpp"
#include "duckdb/parser/expression/comparison_expression.hpp"
#include "duckdb/parser/expression/conjunction_expression.hpp"
#include "duckdb/parser/expression/operator_expression.hpp"
#include "duckdb/planner/expression_binder/decide/decide_binder.hpp"

namespace duckdb {

static bool IsSupportedComparison(ExpressionType type) {
	switch (type) {
	case ExpressionType::COMPARE_EQUAL:
	case ExpressionType::COMPARE_LESSTHAN:
	case ExpressionType::COMPARE_GREATERTHAN:
	case ExpressionType::COMPARE_LESSTHANOREQUALTO:
	case ExpressionType::COMPARE_GREATERTHANOREQUALTO:
	case ExpressionType::COMPARE_NOTEQUAL:
		return true;
	default:
		return false;
	}
}

namespace {

//! One row of a written clause: a comparison or an IN, as parsed, and which half of a BETWEEN it is.
struct WrittenRow {
	unique_ptr<ParsedExpression> body;
	DecideBetweenHalf between;
};

//! The rows `body` writes: an AND is its operands' rows, `input BETWEEN lower AND upper` the two comparisons
//! `input >= lower` and `input <= upper`, and anything else one row. Both halves of a BETWEEN take its location,
//! where the parser kept the text of the clause.
void CollectWrittenRows(unique_ptr<ParsedExpression> body, vector<WrittenRow> &rows) {
	if (body->GetExpressionType() == ExpressionType::CONJUNCTION_AND) {
		for (auto &child : body->Cast<ConjunctionExpression>().children) {
			CollectWrittenRows(std::move(child), rows);
		}
		return;
	}
	if (body->GetExpressionClass() != ExpressionClass::BETWEEN) {
		rows.push_back({std::move(body), DecideBetweenHalf::NONE});
		return;
	}
	auto &between = body->Cast<BetweenExpression>();
	auto lower_bound = make_uniq<ComparisonExpression>(ExpressionType::COMPARE_GREATERTHANOREQUALTO,
	                                                   between.input->Copy(), between.lower->Copy());
	auto upper_bound = make_uniq<ComparisonExpression>(ExpressionType::COMPARE_LESSTHANOREQUALTO, between.input->Copy(),
	                                                   between.upper->Copy());
	lower_bound->query_location = between.query_location;
	upper_bound->query_location = between.query_location;
	rows.push_back({std::move(lower_bound), DecideBetweenHalf::LOWER});
	rows.push_back({std::move(upper_bound), DecideBetweenHalf::UPPER});
}

} // namespace

unique_ptr<Expression> DecideBinder::BindRow(unique_ptr<ParsedExpression> &row) {
	auto &expr = *row;
	auto &text = decide.source_text;
	// Which side a term belongs on and whether the comparison reads a decision at all are judged on the bound tree,
	// after canonicalization (DecideShapeCheck).
	bool supported = false;
	switch (expr.GetExpressionClass()) {
	case ExpressionClass::COMPARISON:
		supported = IsSupportedComparison(expr.GetExpressionType());
		break;
	case ExpressionClass::OPERATOR: {
		if (expr.GetExpressionType() != ExpressionType::COMPARE_IN) {
			break;
		}
		// The bound operator is an optimizer marker: DuckDB binds its normal coercions here, and DecideOptimizer
		// expands it into indicators.
		auto &operands = expr.Cast<OperatorExpression>().children;
		if (!IsVariableExpression(*operands.front(), variables)) {
			throw NotImplementedException(expr, "IN on '%s' is not supported",
			                              DecideWrittenSql(*operands.front(), text));
		}
		for (idx_t i = 1; i < operands.size(); i++) {
			if (ExpressionContainsDecideVariable(*operands[i], variables)) {
				throw BinderException(expr, "an IN list reads a decision");
			}
		}
		supported = true;
		break;
	}
	case ExpressionClass::COLUMN_REF:
	case ExpressionClass::DECIDE_FRAME:
		// A bare decision or a frame alone says nothing to hold.
		throw BinderException(expr, "'%s' is not a comparison", DecideWrittenSql(expr, text));
	case ExpressionClass::CONJUNCTION:
		// Constraints are joined with AND (CollectWrittenRows). An OR between them would need an indicator per
		// alternative, which no layer builds.
		throw NotImplementedException(expr, "OR between SUCH THAT constraints is not supported");
	default:
		break;
	}
	if (!supported) {
		throw NotImplementedException(expr, "'%s' is not supported", DecideWrittenSql(expr, text));
	}
	auto location = expr.GetQueryLocation();
	auto result = ExpressionBinder::BindExpression(row, 0);
	if (result.HasError()) {
		result.error.Throw();
	}
	result.expression->SetQueryLocation(location);
	return std::move(result.expression);
}

void DecideBinder::BindClause(DecideClause &clause) {
	// `[when c] [per K]: body`. Constraints are joined with AND, and a BETWEEN is two of them: each row is a clause of
	// its own, with the whole scope.
	auto &scope = clause.scope;
	vector<WrittenRow> rows;
	CollectWrittenRows(std::move(clause.body), rows);
	for (auto &row : rows) {
		BoundDecideClause result;
		result.body = BindRow(row.body);
		result.between = row.between;
		if (scope.when) {
			// Bound afresh for each row: a bound subquery cannot be copied.
			auto when = scope.when->Copy();
			result.scope.when = BindCondition(when);
		}
		// `per row`, the default written out, adds no class key: one constraint per kept row.
		if (scope.per == DecidePer::ALL || scope.per == DecidePer::KEY) {
			result.scope.per = DecideClauseScope::PerRole::NAMES_CLASSES;
			result.scope.class_key = BindKey(scope.key, DecideKeyToString(scope.key));
			// The `per` stands where the parser kept the key as written.
			result.per_location = scope.location;
		}
		decide.clauses.push_back(std::move(result));
	}
}

void DecideBinder::BindConstraints(vector<DecideClause> &constraints) {
	for (auto &clause : constraints) {
		BindClause(clause);
	}
}

void DecideBinder::BindObjective(DecideClause &objective) {
	auto &bound = decide.objective;
	bound.origin = DecideRowOrigin::OfObjective();
	bound.body = BindOperand(objective.body);
	if (objective.scope.when) {
		bound.scope.when = BindCondition(objective.scope.when);
	}
}

} // namespace duckdb
