#include "duckdb/optimizer/decide/direct/direct_monge_pairs.hpp"

#include <algorithm>

#include "duckdb/optimizer/decide/direct/direct_expression.hpp"
#include "duckdb/optimizer/decide/direct/direct_runtime_checks.hpp"
#include "duckdb/optimizer/decide/direct/direct_source_reader.hpp"
#include "duckdb/optimizer/optimizer.hpp"
#include "duckdb/planner/binder.hpp"
#include "duckdb/planner/decide/decide_source_provenance.hpp"
#include "duckdb/planner/expression/bound_cast_expression.hpp"
#include "duckdb/planner/expression/bound_columnref_expression.hpp"
#include "duckdb/planner/expression/bound_function_expression.hpp"
#include "duckdb/planner/operator/logical_cross_product.hpp"
#include "duckdb/planner/operator/logical_window.hpp"

namespace duckdb {

//! The constant `expression` folds to; false for a value a row can change or a constant that is not finite.
static bool DirectPairFoldsTo(ClientContext &context, const Expression &expression, double &value) {
	return TryEvaluateFoldableDouble(context, expression, value, DIRECT_FINITE_CONSTANT);
}

static int DirectPairSignOf(double value) {
	return (value > 0) - (value < 0);
}

//! Whether a cast from the numeric type `from` to `to` keeps every value: a DECIMAL widened in both digits, or any
//! number taken to the DOUBLE the solver reads it as.
static bool DirectPairPreservesValues(const LogicalType &from, const LogicalType &to) {
	if (to.id() == LogicalTypeId::DOUBLE) {
		return from.IsNumeric();
	}
	if (to.id() != LogicalTypeId::DECIMAL || from.id() != LogicalTypeId::DECIMAL) {
		return false;
	}
	auto from_whole = DecimalType::GetWidth(from) - DecimalType::GetScale(from);
	auto to_whole = DecimalType::GetWidth(to) - DecimalType::GetScale(to);
	return DecimalType::GetScale(to) >= DecimalType::GetScale(from) && to_whole >= from_whole;
}

//! Looks through the casts of `expression` that keep every value, or with `to_any_type` through any cast that cannot
//! fail to NULL.
static const Expression &DirectPairSkipCasts(const Expression &expression, bool to_any_type) {
	auto node = &expression;
	while (node->GetExpressionClass() == ExpressionClass::BOUND_CAST) {
		auto &cast = node->Cast<BoundCastExpression>();
		if (cast.try_cast || (!to_any_type && !DirectPairPreservesValues(cast.child->return_type, cast.return_type))) {
			break;
		}
		node = cast.child.get();
	}
	return *node;
}

//! The numeric column `expression` names, looking through the casts the binder puts on a column to bring two columns
//! to a common type. A cast of a column maps its values in order, so the order of the column's values is the order of
//! the values the cost reads. Null for anything else.
const BoundColumnRefExpression *DirectPairColumnOf(const Expression &expression) {
	auto &node = DirectPairSkipCasts(expression, true);
	if (node.GetExpressionClass() != ExpressionClass::BOUND_COLUMN_REF || !node.return_type.IsNumeric()) {
		return nullptr;
	}
	return &node.Cast<BoundColumnRefExpression>();
}

//! The function `name` that `expression` applies to `arity` arguments, looking through the casts that keep every value;
//! null when it applies another.
static const BoundFunctionExpression *DirectPairCallOf(const Expression &expression, const char *name, idx_t arity) {
	auto &node = DirectPairSkipCasts(expression, false);
	if (node.GetExpressionClass() != ExpressionClass::BOUND_FUNCTION) {
		return nullptr;
	}
	auto &call = node.Cast<BoundFunctionExpression>();
	return call.function.name == name && call.children.size() == arity ? &call : nullptr;
}

//! A written coefficient `k * core`: the sign of the constant factors, and the factors that are not constant.
struct DirectPairFactors {
	int sign = 1;
	vector<const Expression *> cores;
};

//! Splits a product into its constant factors and the others, in whatever order and grouping it was written.
static void DirectPairSplitFactors(ClientContext &context, const Expression &expression, DirectPairFactors &factors) {
	auto &value = DirectPairSkipCasts(DecideUnguarded(expression), false);
	double constant;
	if (DirectPairFoldsTo(context, value, constant)) {
		factors.sign *= DirectPairSignOf(constant);
	} else if (auto product = DirectPairCallOf(value, "*", 2)) {
		DirectPairSplitFactors(context, *product->children[0], factors);
		DirectPairSplitFactors(context, *product->children[1], factors);
	} else if (auto negation = DirectPairCallOf(value, "-", 1)) {
		factors.sign = -factors.sign;
		DirectPairSplitFactors(context, *negation->children[0], factors);
	} else {
		factors.cores.push_back(&value);
	}
}

//! `a - b` of two numeric columns.
static bool DirectPairReadDifference(const Expression &expression, const BoundColumnRefExpression *&a,
                                     const BoundColumnRefExpression *&b) {
	auto difference = DirectPairCallOf(expression, "-", 2);
	if (!difference) {
		return false;
	}
	a = DirectPairColumnOf(*difference->children[0]);
	b = DirectPairColumnOf(*difference->children[1]);
	return a && b;
}

//! The cost the factors make, as two numeric columns: `ABS(a - b)` or `POWER(a - b, 2)` (a distance), or `a * b`.
static bool DirectPairReadCost(ClientContext &context, const DirectPairFactors &factors,
                               const BoundColumnRefExpression *&a, const BoundColumnRefExpression *&b, bool &distance) {
	distance = factors.cores.size() == 1;
	if (!distance) {
		if (factors.cores.size() != 2) {
			return false;
		}
		a = DirectPairColumnOf(*factors.cores[0]);
		b = DirectPairColumnOf(*factors.cores[1]);
		return a && b;
	}
	double exponent;
	if (auto absolute = DirectPairCallOf(*factors.cores[0], "@", 1)) {
		return DirectPairReadDifference(*absolute->children[0], a, b);
	}
	auto square = DirectPairCallOf(*factors.cores[0], "**", 2);
	return square && DirectPairFoldsTo(context, *square->children[1], exponent) && exponent == 2.0 &&
	       DirectPairReadDifference(*square->children[0], a, b);
}

static bool DirectPairIsIn(const vector<ColumnBinding> &columns, ColumnBinding binding) {
	return std::find(columns.begin(), columns.end(), binding) != columns.end();
}

bool DirectPairDetermines(const DirectSourceFacts &source, const DirectPairSide &side, ColumnBinding column) {
	if (DirectPairIsIn(side.key, column)) {
		return true;
	}
	for (auto &table_key : source.keys) {
		if (table_key[0].table_index == column.table_index &&
		    std::all_of(table_key.begin(), table_key.end(),
		                [&](ColumnBinding at) { return DirectPairIsIn(side.key, at); })) {
			return true;
		}
	}
	return false;
}

//! A clause `per K: SUM(x) by (K) = <right side>`, where K is a relation key (a NULL is a value of its own) whose
//! columns all come from one side of the cross product. `on_left` says which.
static bool DirectPairReadClause(const DirectSourceFacts &source, ClientContext &context, const DirectClause &clause,
                                 DirectPairSide &side, bool &on_left) {
	bool plain_sum;
	auto when = clause.Membership(plain_sum);
	if (!clause.PerClass() || clause.classes.empty() || clause.Comparison() != ExpressionType::COMPARE_EQUAL ||
	    !plain_sum || when) {
		return false;
	}
	auto &sum = clause.lhs[0];
	double coefficient;
	if (!DirectSameKey(sum.by, clause.classes) || sum.terms.size() != 1 || !sum.terms[0].IsLinear() ||
	    sum.terms[0].sign != 1 || !DirectPairFoldsTo(context, *sum.terms[0].coefficient, coefficient) ||
	    coefficient != 1.0) {
		return false;
	}
	for (idx_t i = 0; i < clause.classes.size(); i++) {
		auto &element = clause.classes[i];
		if (element.grouping->GetExpressionClass() != ExpressionClass::BOUND_COLUMN_REF) {
			return false;
		}
		auto binding = element.grouping->Cast<BoundColumnRefExpression>().binding;
		// A column of the key that may be NULL puts a row in no class, which the plan does not model.
		if (element.no_group && !DirectPairIsIn(source.not_null, binding)) {
			return false;
		}
		auto in_left = DirectPairIsIn(source.left, binding);
		if (i > 0 && in_left != on_left) {
			return false;
		}
		on_left = in_left;
		side.key.push_back(binding);
	}
	side.class_key = DirectClassKeyOf(clause.classes, false);
	return true;
}

//! The objective: one `SUM(k * cost * x)`, with the cost a distance or a product of one position of each side.
//! Records the position columns, the kind of cost and the sign of its constant factors.
static bool DirectPairReadObjective(const LogicalDecide &decide, const DirectSourceFacts &source,
                                    const DirectObjective &objective, ClientContext &context, DirectPairs &pairs) {
	if (objective.parts.size() != 1 || decide.bound.objective.scope.when) {
		return false;
	}
	auto &part = objective.parts[0];
	if (!part.IsPlainSum() || part.filter || part.terms.size() != 1 || !part.terms[0].IsLinear() ||
	    !DirectReadLinearPart(decide, context, part, objective.written, pairs.cost)) {
		return false;
	}
	auto &cost = pairs.cost;
	DirectPairFactors factors;
	factors.sign = cost.sign * cost.terms[0].sign * DirectPairSignOf(cost.factor.value);
	DirectPairSplitFactors(context, *cost.terms[0].coefficient, factors);
	const BoundColumnRefExpression *a, *b;
	if (!DirectPairReadCost(context, factors, a, b, pairs.distance)) {
		return false;
	}
	pairs.sign = factors.sign;
	// The positions: one column of each side, in either order, which that side's key determines.
	auto place = [&](const BoundColumnRefExpression &of_left, const BoundColumnRefExpression &of_right) {
		auto &left = pairs.left;
		auto &right = pairs.right;
		left.position = of_left.binding;
		left.position_type = of_left.return_type;
		right.position = of_right.binding;
		right.position_type = of_right.return_type;
		return DirectPairDetermines(source, left, left.position) && DirectPairDetermines(source, right, right.position);
	};
	if (!place(*a, *b) && !place(*b, *a)) {
		return false;
	}
	// A NULL position costs nothing against any partner, which the order of the positions cannot place: the plan must
	// know that no position is NULL.
	return DirectPairIsIn(source.not_null, pairs.left.position) &&
	       DirectPairIsIn(source.not_null, pairs.right.position);
}

bool DirectReadPairs(ClientContext &context, const LogicalDecide &decide, const DirectSourceFacts &source,
                     vector<DirectClause> &clauses, DirectPairs &pairs) {
	DirectObjective objective;
	if (source.left.empty() || decide.bound.clauses.size() != 2 || !DirectReadClauses(context, decide, clauses) ||
	    !DirectReadObjective(context, decide, objective)) {
		return false;
	}
	DirectPairSide first, second;
	bool first_on_left, second_on_left;
	if (!DirectPairReadClause(source, context, clauses[0], first, first_on_left) ||
	    !DirectPairReadClause(source, context, clauses[1], second, second_on_left) || first_on_left == second_on_left) {
		return false;
	}
	second.clause = 1;
	pairs.left = std::move(first_on_left ? first : second);
	pairs.right = std::move(first_on_left ? second : first);
	return DirectPairReadObjective(decide, source, objective, context, pairs);
}

//! The verdict on every pair (DirectSourceReader::Gate): true when the row checks hold and the written coefficient is
//! a valid number on each of them, and otherwise the error of a pair that raises it. `left` and `right` are one read
//! of each side; their pairs are the source's rows, whose columns are `source_bindings`, the first `left_width` of them
//! the left side's.
static unique_ptr<LogicalOperator> DirectCheckPairs(Optimizer &optimizer, const DirectPairs &problem,
                                                    const vector<ColumnBinding> &source_bindings,
                                                    const vector<LogicalType> &source_types, idx_t left_width,
                                                    DirectSourceReader::Read left, DirectSourceReader::Read right) {
	ExpressionBuilder calc(optimizer.context);
	// The source's columns as the two reads have them.
	vector<ColumnBinding> read_columns;
	vector<unique_ptr<Expression>> as_read;
	for (idx_t i = 0; i < source_bindings.size(); i++) {
		auto on_left = i < left_width;
		read_columns.emplace_back(on_left ? left.table_index : right.table_index, on_left ? i : i - left_width);
		as_read.push_back(calc.Out(calc.Col(source_types[i], read_columns.back())));
	}
	DirectProjectionStage p1(optimizer.binder.GenerateTableIndex());
	p1.Forward(read_columns, source_types);
	// The row checks on every pair, in the solver's order, first: each raises where it is computed.
	vector<unique_ptr<Expression>> checks;
	for (auto &check : problem.checks) {
		auto on_pair = check->Copy();
		DirectReplaceColumns(on_pair, source_bindings, as_read);
		checks.push_back(calc.Out(calc.Col(LogicalType::BOOLEAN, p1.Add(std::move(on_pair)))));
	}
	// The written coefficient on every pair, as the solver reads it.
	auto &cost = problem.cost;
	auto &term = cost.terms[0];
	auto written = term.coefficient->Copy();
	DirectReplaceColumns(written, source_bindings, as_read);
	auto coefficient = p1.Add(DirectScaledTerm(optimizer, std::move(written), cost.sign * term.sign, cost.factor));
	if (auto valid = DirectCheckNumber(optimizer, coefficient, cost.names[0], DirectValuesOn(cost, 0), cost.factor)) {
		checks.push_back(std::move(valid));
	} else {
		// No value can make it past the DOUBLE range, but DuckDB's own evaluation of it can still raise, and only a
		// check that reads the number keeps it computed.
		checks.push_back(calc.Out(
		    calc.Coalesce({calc.Fn("isfinite", calc.Col(LogicalType::DOUBLE, coefficient)), calc.Bool(true)})));
	}
	auto pairs = LogicalCrossProduct::Create(std::move(left.plan), std::move(right.plan));
	return DirectAllRowsValid(optimizer, p1.Finish(std::move(pairs)), DirectAllHold(calc, std::move(checks)));
}

unique_ptr<LogicalOperator> DirectPairClassOrder(Optimizer &optimizer, const DirectPairSide &side, bool descending,
                                                 const vector<ExpressionType> &types, unique_ptr<LogicalOperator> rows,
                                                 idx_t index) {
	ExpressionBuilder calc(optimizer.context);
	auto window = make_uniq<LogicalWindow>(index);
	for (auto type : types) {
		// Hand-built: a window is an operator-specific node, which the builder (scalar expressions) has no operation
		// for.
		auto ranking = make_uniq<BoundWindowExpression>(type, LogicalType::BIGINT, nullptr, nullptr);
		ranking->start = WindowBoundary::UNBOUNDED_PRECEDING;
		ranking->end = WindowBoundary::UNBOUNDED_FOLLOWING;
		auto order = [&](const LogicalType &column_type, ColumnBinding column, OrderType direction) {
			ranking->orders.emplace_back(direction, OrderByNullType::NULLS_LAST,
			                             calc.Out(calc.Col(column_type, column)));
		};
		order(side.position_type, side.position, descending ? OrderType::DESCENDING : OrderType::ASCENDING);
		for (idx_t i = 0; i < side.key.size(); i++) {
			if (side.key[i] != side.position) {
				order(side.class_key.types[i], side.key[i], OrderType::ASCENDING);
			}
		}
		window->expressions.push_back(std::move(ranking));
	}
	window->children.push_back(std::move(rows));
	return std::move(window);
}

DirectSubstitute DirectBuildPairs(DirectSourceReader &reader, Optimizer &optimizer, const DirectPairs &problem,
                                  const DirectPairSidePlan &side, const DirectPairAssign &assign) {
	// The source is read once, so the reader hands back DECIDE's own cross product. The shape has no bound table, and
	// its row checks are made on the pairs here, not as reads of their own and a gate on the source. The node stays in
	// the plan as the cross product of the two sides: the rule driver keeps a reference to it.
	auto pairs = reader.TakeRecomputedSource();
	D_ASSERT(pairs && pairs->type == LogicalOperatorType::LOGICAL_CROSS_PRODUCT && pairs->children.size() == 2);
	// One reader for each side: it reads the side's rows twice, once for the checks on the pairs and once for the
	// side's plan, and makes the choice between a rescan and a copy of n rows for each side.
	DirectSourceReader left(optimizer, std::move(pairs->children[0]), 2, vector<idx_t>());
	DirectSourceReader right(optimizer, std::move(pairs->children[1]), 2, vector<idx_t>());
	auto left_width = left.SourceBindings().size();
	// Verify, then stream: the left side's plan runs once every pair is known to be valid.
	left.Gate(DirectCheckPairs(optimizer, problem, reader.SourceBindings(), reader.SourceTypes(), left_width,
	                           left.ReadSource(), right.ReadSource()));
	auto plan_side = [&](DirectSourceReader &side_reader, bool is_left, idx_t index) {
		return DirectBuildOverRead(side_reader, side_reader.ReadSource(), [&](unique_ptr<LogicalOperator> rows) {
			return side(std::move(rows), is_left, side_reader.SourceBindings(), side_reader.SourceTypes(), index);
		});
	};
	auto left_index = optimizer.binder.GenerateTableIndex();
	auto right_index = optimizer.binder.GenerateTableIndex();
	pairs->children[0] = plan_side(left, true, left_index);
	pairs->children[1] = plan_side(right, false, right_index);
	pairs->ResolveOperatorTypes();
	auto substitute = assign(std::move(pairs), left_index, right_index, left_width);
	// The check reads the right side's copy, so that is outermost.
	substitute.child = right.Finish(left.Finish(std::move(substitute.child)));
	return substitute;
}

} // namespace duckdb
