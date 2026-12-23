#include "duckdb/optimizer/decide/direct/direct_plan_fragments.hpp"

#include <cmath>
#include <limits>

#include "duckdb/common/decide_numeric_policy.hpp"
#include "duckdb/common/decide_value_messages.hpp"
#include "duckdb/common/enums/cte_materialize.hpp"
#include "duckdb/common/enums/decide.hpp"
#include "duckdb/common/string_util.hpp"
#include "duckdb/function/aggregate/distributive_functions.hpp"
#include "duckdb/optimizer/decide/direct/direct_expression.hpp"
#include "duckdb/optimizer/decide/direct/direct_runtime_checks.hpp"
#include "duckdb/optimizer/optimizer.hpp"
#include "duckdb/planner/binder.hpp"
#include "duckdb/planner/decide/decide_term_split.hpp"
#include "duckdb/planner/expression/bound_aggregate_expression.hpp"
#include "duckdb/planner/expression/bound_case_expression.hpp"
#include "duckdb/planner/expression/bound_columnref_expression.hpp"
#include "duckdb/planner/expression/bound_constant_expression.hpp"
#include "duckdb/planner/operator/logical_aggregate.hpp"
#include "duckdb/planner/operator/logical_comparison_join.hpp"
#include "duckdb/planner/operator/logical_cross_product.hpp"
#include "duckdb/planner/operator/logical_cteref.hpp"
#include "duckdb/planner/operator/logical_dummy_scan.hpp"
#include "duckdb/planner/operator/logical_expression_get.hpp"
#include "duckdb/planner/operator/logical_filter.hpp"
#include "duckdb/planner/operator/logical_materialized_cte.hpp"
#include "duckdb/planner/operator/logical_projection.hpp"
#include "duckdb/planner/operator/logical_window.hpp"

namespace duckdb {

unique_ptr<BoundWindowExpression> DirectWindowMatchingCount(const ExpressionBuilder &calc,
                                                            unique_ptr<Expression> predicate) {
	// Hand-built: a window is an operator-specific node, which the builder (scalar expressions) has no operation for.
	auto count = make_uniq<BoundWindowExpression>(
	    ExpressionType::WINDOW_AGGREGATE, LogicalType::BIGINT,
	    make_uniq<AggregateFunction>(CountFun::GetFunctions().GetFunctionByOffset(0)), nullptr);
	count->start = WindowBoundary::UNBOUNDED_PRECEDING;
	count->end = WindowBoundary::UNBOUNDED_FOLLOWING;
	count->children.push_back(calc.Out(calc.If(calc.Wrap(std::move(predicate)), calc.Constant(Value::INTEGER(1)),
	                                           calc.Constant(Value(LogicalType::INTEGER)))));
	return count;
}

unique_ptr<Expression> DirectScaledTerm(Optimizer &optimizer, unique_ptr<Expression> value, int sign,
                                        const DirectFactor &factor) {
	ExpressionBuilder calc(optimizer.context);
	auto term = calc.Cast(calc.Wrap(std::move(value)), LogicalType::DOUBLE);
	if (sign < 0) {
		term = calc.Neg(term);
	}
	if (factor.present) {
		term = factor.divides ? calc.Div(term, calc.Num(factor.value)) : calc.Mul(term, calc.Num(factor.value));
	}
	return calc.Out(term);
}

ColumnBinding DirectProjectionStage::Add(unique_ptr<Expression> expression) {
	ColumnBinding binding(index, expressions.size());
	expressions.push_back(std::move(expression));
	return binding;
}

ColumnBinding DirectProjectionStage::Add(const ExprPtr &expression) {
	return Add(expression->Copy());
}

static unique_ptr<Expression> ColumnOf(const LogicalType &type, ColumnBinding binding) {
	return make_uniq<BoundColumnRefExpression>(type, binding);
}

vector<ColumnBinding> DirectProjectionStage::Forward(const vector<ColumnBinding> &columns,
                                                     const vector<LogicalType> &types) {
	vector<ColumnBinding> forwarded;
	for (idx_t i = 0; i < columns.size(); i++) {
		forwarded.push_back(Add(ColumnOf(types[i], columns[i])));
	}
	return forwarded;
}

DirectScopeColumns DirectProjectionStage::Forward(const DirectScopeColumns &from, bool scoped) {
	DirectScopeColumns to;
	if (scoped) {
		to.eligible = Add(ColumnOf(LogicalType::BOOLEAN, from.eligible));
	}
	to.keys = Forward(from.keys, from.key.types);
	to.key = from.key;
	return to;
}

DirectCarried DirectProjectionStage::Forward(const DirectCarried &from, const vector<LogicalType> &source_types,
                                             bool scoped) {
	DirectCarried to;
	to.source = Forward(from.source, source_types);
	static_cast<DirectScopeColumns &>(to) = Forward(static_cast<const DirectScopeColumns &>(from), scoped);
	return to;
}

unique_ptr<LogicalOperator> DirectProjectionStage::Finish(unique_ptr<LogicalOperator> child) {
	auto projection = make_uniq<LogicalProjection>(index, std::move(expressions));
	projection->children.push_back(std::move(child));
	return std::move(projection);
}

unique_ptr<Expression> DirectSumOf(Optimizer &optimizer, const vector<DirectSignedValue> &values,
                                   const std::function<unique_ptr<Expression>(const Expression &)> &over, int sign) {
	ExpressionBuilder calc(optimizer.context);
	unique_ptr<Expression> total;
	for (auto &value : values) {
		auto term = DirectScaledTerm(optimizer, over ? over(*value.expr) : value.expr->Copy(), value.sign * sign);
		total = total ? calc.Out(calc.Add(calc.Wrap(std::move(total)), calc.Wrap(std::move(term)))) : std::move(term);
	}
	return total;
}

DirectQuadraticColumns DirectLayoutQuadraticPart(Optimizer &optimizer, const ExpressionBuilder &calc,
                                                 DirectProjectionStage &p1, const DirectQuadraticPart &part,
                                                 idx_t decision_count, const vector<ColumnBinding> &source_bindings,
                                                 const std::function<unique_ptr<Expression>(const Expression &)> &over,
                                                 vector<unique_ptr<Expression>> &checks, int constant_sign) {
	DirectQuadraticColumns columns;
	// A value is computed and checked only on the rows the part reads.
	ExprPtr kept;
	if (part.kept) {
		columns.has_mask = true;
		kept = calc.Wrap(DecideActiveWhen(calc, over ? over(*part.kept).get() : part.kept.get()));
		columns.mask = p1.Add(calc.Out(kept));
	}
	auto on_kept = [&](const ExprPtr &value) {
		return p1.Add(calc.Out(DecideOnKeptRows(calc, kept, value)));
	};
	auto check_number = [&](ColumnBinding number, const DecideNumberNames &names,
	                        const vector<DirectSignedValue> &values, const DirectFactor &factor = DirectFactor()) {
		if (auto check = DirectCheckNumber(optimizer, number, names, values, factor)) {
			checks.push_back(std::move(check));
		}
	};
	for (auto &square : part.squares) {
		DirectQuadraticColumns::Square laid;
		auto &inner = square.inner;
		laid.decision = inner.decision;
		laid.k = on_kept(calc.Wrap(DirectSumOf(optimizer, square.weight, over)));
		check_number(laid.k, square.weight_names, square.weight);
		laid.w = on_kept(calc.Wrap(DirectSumOf(optimizer, inner.linear, over)));
		check_number(laid.w, inner.linear_names, inner.linear);
		if (inner.constant.empty()) {
			laid.t = p1.Add(calc.Out(calc.Num(0.0)));
		} else {
			laid.t = on_kept(calc.Wrap(DirectSumOf(optimizer, inner.constant, over, constant_sign)));
			check_number(laid.t, inner.constant_names, inner.constant);
		}
		columns.squares.push_back(laid);
	}
	// Linear coefficients add up per decision.
	for (idx_t d = 0; d < decision_count; d++) {
		auto values = DirectValuesOn(part.linear, d);
		if (values.empty()) {
			continue;
		}
		auto binding = on_kept(calc.Wrap(DirectSumOf(optimizer, values, over)));
		check_number(binding, part.linear.names[d], values);
		columns.linear_decision.push_back(d);
		columns.linear.push_back(binding);
	}
	// A constant adds nothing to the answer, so like the solver path it is read one term at a time, with the part's
	// factor applied, and never added up; each must still be valid.
	for (auto &term : part.constants) {
		auto value = calc.Wrap(
		    DirectScaledTerm(optimizer, over ? over(*term.value) : term.value->Copy(), term.sign, part.linear.factor));
		vector<DirectSignedValue> read;
		read.push_back({term.sign, term.value->Copy()});
		check_number(on_kept(value), term.value_names, read, part.linear.factor);
	}
	return columns;
}

vector<DirectBoundColumns>
DirectLayoutBoundClauses(Optimizer &optimizer, const ExpressionBuilder &calc, DirectProjectionStage &p1,
                         const vector<DirectBoundClause> &clauses, const vector<ColumnBinding> &source_bindings,
                         const std::function<unique_ptr<Expression>(const Expression &)> &over,
                         vector<unique_ptr<Expression>> &checks) {
	auto into = [&](const Expression &value) {
		return calc.Wrap(over ? over(value) : value.Copy());
	};
	vector<DirectBoundColumns> result;
	for (auto &clause : clauses) {
		DirectBoundColumns columns;
		ExprPtr kept;
		if (clause.when) {
			kept = calc.Wrap(DecideActiveWhen(calc, over ? over(*clause.when).get() : clause.when.get()));
		}
		auto on_kept = [&](const ExprPtr &value) {
			return DecideOnKeptRows(calc, kept, value);
		};
		auto coefficient = p1.Add(calc.Out(on_kept(calc.Wrap(DirectSumOf(optimizer, clause.coefficient, over)))));
		auto rhs = p1.Add(calc.Out(on_kept(calc.Cast(into(*clause.rhs), LogicalType::DOUBLE))));
		columns.rhs = rhs;
		columns.lower = p1.Add(calc.Out(on_kept(into(*clause.lower))));
		columns.upper = p1.Add(calc.Out(on_kept(into(*clause.upper))));
		if (clause.when) {
			columns.has_when = true;
			columns.when = p1.Add(calc.Out(kept));
		}
		if (auto check = DirectCheckNumber(optimizer, coefficient, clause.coefficient_names, clause.coefficient)) {
			checks.push_back(std::move(check));
		}
		// A right side of an exact type is never NaN.
		if (!std::isfinite(DirectMagnitudeBound(optimizer.context, *clause.rhs))) {
			checks.push_back(DirectValidBoundPredicate(optimizer, rhs, clause.rhs_text, clause.rhs_place));
		}
		result.push_back(columns);
	}
	return result;
}

//! The sum of `terms` added in order, with no 0.0 to start from: 0.0 + x is x except for x = -0.0, and a plan that adds
//! a constant to every row computes it on every row. 0.0 for no terms.
static ExprPtr SumOfTerms(const ExpressionBuilder &calc, const vector<ExprPtr> &terms) {
	if (terms.empty()) {
		return calc.Num(0.0);
	}
	auto total = terms[0];
	for (idx_t i = 1; i < terms.size(); i++) {
		total = calc.Add(total, terms[i]);
	}
	return total;
}

DirectQuadraticSum DirectFoldQuadratic(Optimizer &optimizer, const ExpressionBuilder &calc,
                                       const vector<DirectQuadraticPart> &parts,
                                       const vector<DirectQuadraticColumns> &columns, idx_t decision) {
	D_ASSERT(parts.size() == columns.size());
	vector<ExprPtr> a_terms, b_terms, linear_terms;
	for (idx_t p = 0; p < parts.size(); p++) {
		auto &part = parts[p];
		auto &laid = columns[p];
		vector<ExprPtr> linear_part, a_part, cross_part;
		for (idx_t i = 0; i < laid.linear.size(); i++) {
			if (laid.linear_decision[i] == decision) {
				linear_part.push_back(calc.Col(LogicalType::DOUBLE, laid.linear[i]));
			}
		}
		for (auto &square : laid.squares) {
			if (square.decision != decision) {
				continue;
			}
			auto k = calc.Col(LogicalType::DOUBLE, square.k);
			auto w = calc.Col(LogicalType::DOUBLE, square.w);
			auto t = calc.Col(LogicalType::DOUBLE, square.t);
			a_part.push_back(calc.Mul(k, calc.Mul(w, w)));
			cross_part.push_back(calc.Mul(calc.Num(2.0), calc.Mul(k, calc.Mul(w, t))));
		}
		if (linear_part.empty() && a_part.empty()) {
			continue;
		}
		auto scaled = [&](ExprPtr value) {
			auto result = calc.Wrap(DirectScaledTerm(optimizer, calc.Out(value), part.linear.sign, part.linear.factor));
			return laid.has_mask ? calc.If(calc.Col(LogicalType::BOOLEAN, laid.mask), result, calc.Num(0.0)) : result;
		};
		vector<ExprPtr> b_part;
		if (!linear_part.empty()) {
			linear_terms.push_back(scaled(SumOfTerms(calc, linear_part)));
			b_part.push_back(linear_terms.back());
		}
		if (!a_part.empty()) {
			a_terms.push_back(scaled(SumOfTerms(calc, a_part)));
			b_part.push_back(scaled(SumOfTerms(calc, cross_part)));
		}
		b_terms.push_back(SumOfTerms(calc, b_part));
	}
	DirectQuadraticSum sum;
	sum.a = SumOfTerms(calc, a_terms);
	sum.b = SumOfTerms(calc, b_terms);
	sum.linear = linear_terms.empty() ? nullptr : SumOfTerms(calc, linear_terms);
	return sum;
}

DirectSquareTarget DirectTurningPoint(const ExpressionBuilder &calc, const ExprPtr &a, const ExprPtr &b, bool whole) {
	// The halves are taken before the division: 2*a passes a DOUBLE for |a| above 9e307, and -0.5*b cannot.
	auto half_down = calc.Mul(calc.Num(-0.5), b);
	DirectSquareTarget result;
	result.target =
	    whole ? calc.Fn("ceil", calc.Div(calc.Sub(half_down, calc.Mul(calc.Num(0.5), a)), a)) : calc.Div(half_down, a);
	auto zero = calc.Num(0.0);
	auto has_square = calc.Cmp(ExpressionType::COMPARE_NOTEQUAL, a, zero);
	auto has_linear = calc.Cmp(ExpressionType::COMPARE_NOTEQUAL, b, zero);
	auto small_linear = calc.If(has_linear, DirectBelowNormalRange(calc, b), calc.Bool(false));
	result.loses_precision =
	    calc.If(has_square, calc.Any({DirectBelowNormalRange(calc, a), small_linear}), calc.Bool(false));
	return result;
}

DirectIntervalMinimum DirectMinimizeOnInterval(const ExpressionBuilder &calc, const ExprPtr &a, const ExprPtr &b,
                                               const ExprPtr &lower, const ExprPtr &upper, bool whole) {
	auto turning = DirectTurningPoint(calc, a, b, whole);
	auto zero = calc.Num(0.0);
	auto nearest_zero = calc.Min({calc.Max({zero, lower}), upper});
	auto convex = calc.Cmp(ExpressionType::COMPARE_GREATERTHAN, a, zero);
	auto flat = calc.Cmp(ExpressionType::COMPARE_EQUAL, a, zero);
	auto upper_gain = calc.If(flat, b, calc.Add(calc.Mul(a, calc.Add(lower, upper)), b));
	auto nearer_lower =
	    calc.Cmp(ExpressionType::COMPARE_LESSTHANOREQUALTO, calc.Fn("abs", lower), calc.Fn("abs", upper));
	auto tie = calc.If(flat, nearest_zero, calc.If(nearer_lower, lower, upper));
	auto end = calc.If(calc.Cmp(ExpressionType::COMPARE_LESSTHAN, upper_gain, zero), upper,
	                   calc.If(calc.Cmp(ExpressionType::COMPARE_GREATERTHAN, upper_gain, zero), lower, tie));
	DirectIntervalMinimum result;
	result.value = calc.If(convex, calc.Min({calc.Max({turning.target, lower}), upper}), end);
	result.loses_precision = std::move(turning.loses_precision);
	return result;
}

DirectAggregateStage::DirectAggregateStage(Binder &binder)
    : group_index(binder.GenerateTableIndex()), aggregate_index(binder.GenerateTableIndex()) {
}

ColumnBinding DirectAggregateStage::Group(unique_ptr<Expression> expression) {
	groups.push_back(std::move(expression));
	return ColumnBinding(group_index, groups.size() - 1);
}

ColumnBinding DirectAggregateStage::Add(unique_ptr<Expression> aggregate) {
	aggregates.push_back(std::move(aggregate));
	return ColumnBinding(aggregate_index, aggregates.size() - 1);
}

unique_ptr<LogicalAggregate> DirectAggregateStage::Finish(unique_ptr<LogicalOperator> child) {
	auto aggregate = make_uniq<LogicalAggregate>(group_index, aggregate_index, std::move(aggregates));
	aggregate->groups = std::move(groups);
	aggregate->children.push_back(std::move(child));
	return aggregate;
}

unique_ptr<LogicalAggregate> DirectAggregateOver(Optimizer &optimizer, unique_ptr<LogicalOperator> child,
                                                 const vector<ExprPtr> &groups,
                                                 vector<unique_ptr<Expression>> aggregates) {
	ExpressionBuilder calc(optimizer.context);
	DirectAggregateStage stage(optimizer.binder);
	for (auto &group : groups) {
		stage.Group(calc.Out(group));
	}
	for (auto &aggregate : aggregates) {
		stage.Add(std::move(aggregate));
	}
	return stage.Finish(std::move(child));
}

unique_ptr<LogicalOperator> DirectJoinGroupRow(unique_ptr<LogicalOperator> rows, unique_ptr<LogicalOperator> groups,
                                               vector<unique_ptr<Expression>> row_keys,
                                               vector<unique_ptr<Expression>> group_keys, const vector<bool> &equal) {
	D_ASSERT(row_keys.size() == group_keys.size() && row_keys.size() == equal.size());
	if (row_keys.empty()) {
		return LogicalCrossProduct::Create(std::move(rows), std::move(groups));
	}
	// A SINGLE join, the form DuckDB uses to give each row of a scalar subquery its one matching row: the key is
	// unique in the group plan and every row's group is in it. A SINGLE join has no inverse, so BuildProbeSideOptimizer
	// keeps the group plan the build side, and JOIN_ORDER estimates it as its row child, whereas an inner join is
	// estimated from the aggregates' child/2 cardinalities as far larger than either side and gets flipped to build on
	// the rows.
	auto join = make_uniq<LogicalComparisonJoin>(JoinType::SINGLE);
	for (idx_t i = 0; i < row_keys.size(); i++) {
		JoinCondition on_key;
		on_key.comparison = equal[i] ? ExpressionType::COMPARE_EQUAL : ExpressionType::COMPARE_NOT_DISTINCT_FROM;
		on_key.left = std::move(row_keys[i]);
		on_key.right = std::move(group_keys[i]);
		join->conditions.push_back(std::move(on_key));
	}
	join->children.push_back(std::move(rows));
	join->children.push_back(std::move(groups));
	return std::move(join);
}

DirectJoinedAnswers DirectJoinClassAnswers(Binder &binder, unique_ptr<LogicalOperator> rows,
                                           const vector<ColumnBinding> &row_keys, const DirectClassKey &key,
                                           unique_ptr<LogicalOperator> classes) {
	D_ASSERT(row_keys.size() == key.types.size());
	ExpressionBuilder calc(binder.context);
	auto class_bindings = classes->GetColumnBindings();
	D_ASSERT(class_bindings.size() >= key.types.size());
	vector<unique_ptr<Expression>> on_rows, on_classes;
	for (idx_t i = 0; i < key.types.size(); i++) {
		on_rows.push_back(calc.Out(calc.Col(key.types[i], row_keys[i])));
		on_classes.push_back(calc.Out(calc.Col(key.types[i], class_bindings[i])));
	}
	DirectJoinedAnswers result;
	result.answers.assign(class_bindings.begin() + NumericCast<int64_t>(key.types.size()), class_bindings.end());
	result.plan =
	    DirectJoinGroupRow(std::move(rows), std::move(classes), std::move(on_rows), std::move(on_classes), key.equal);
	return result;
}

unique_ptr<LogicalOperator> DirectAllRowsValid(Optimizer &optimizer, unique_ptr<LogicalOperator> rows,
                                               unique_ptr<Expression> valid) {
	ExpressionBuilder calc(optimizer.context);
	vector<unique_ptr<Expression>> aggregates;
	aggregates.push_back(DirectHashAggregate(optimizer, calc, "bool_and", calc.Wrap(std::move(valid))));
	return DirectAggregateOver(optimizer, std::move(rows), {}, std::move(aggregates));
}

unique_ptr<Expression> DirectOverProjection(const Expression &value, const vector<ColumnBinding> &source_bindings,
                                            idx_t projection_index) {
	auto copy = value.Copy();
	if (!DirectRemapSourceReferences(*copy, source_bindings, projection_index)) {
		throw InternalException("Direct solve could not re-point a value at the projection that carries the source");
	}
	return copy;
}

DirectHeldRows::DirectHeldRows(Binder &binder_p, string name_p, const vector<ColumnBinding> &columns_p,
                               const vector<LogicalType> &types)
    : binder(binder_p), name(std::move(name_p)), cte_index(binder_p.GenerateTableIndex()), columns(columns_p),
      held_types(types), names(binder_p.GenerateTableIndex()) {
	D_ASSERT(columns.size() == types.size());
	names.Forward(columns, types);
}

ColumnBinding DirectHeldRows::Add(unique_ptr<Expression> expression) {
	held_types.push_back(expression->return_type);
	return names.Add(std::move(expression));
}

DirectHeldRows::Reference DirectHeldRows::Read() const {
	// A CTE's columns are named by position.
	vector<string> column_names;
	for (idx_t i = 0; i < held_types.size(); i++) {
		column_names.push_back("c" + std::to_string(i));
	}
	auto index = binder.GenerateTableIndex();
	Reference reference;
	reference.plan = make_uniq<LogicalCTERef>(index, cte_index, held_types, std::move(column_names),
	                                          CTEMaterialize::CTE_MATERIALIZE_ALWAYS);
	for (idx_t i = 0; i < held_types.size(); i++) {
		auto held = i < columns.size() ? columns[i] : ColumnBinding(names.index, i);
		reference.replacer.replacement_bindings.emplace_back(held, ColumnBinding(index, i));
	}
	reference.replacer.stop_operator = reference.plan.get();
	return reference;
}

unique_ptr<LogicalOperator> DirectHeldRows::Close(unique_ptr<LogicalOperator> definition,
                                                  unique_ptr<LogicalOperator> consumer) {
	return make_uniq<LogicalMaterializedCTE>(name, cte_index, held_types.size(), names.Finish(std::move(definition)),
	                                         std::move(consumer));
}

//===--------------------------------------------------------------------===//
// DECIDE semantics every aggregate rule shares
//===--------------------------------------------------------------------===//

unique_ptr<Expression> DirectAggregateOf(const Expression &function, vector<unique_ptr<Expression>> arguments,
                                         unique_ptr<Expression> reads) {
	auto result = function.Cast<BoundDecideReducerExpression>().ToAggregate();
	auto &aggregate = result->Cast<BoundAggregateExpression>();
	D_ASSERT(aggregate.children.empty() && !aggregate.filter);
	// `function` is a copy of the reducer; the plan's aggregate takes no alias from it.
	aggregate.ClearAlias();
	aggregate.children = std::move(arguments);
	aggregate.filter = std::move(reads);
	return result;
}

unique_ptr<BoundWindowExpression> DirectWindowExtremum(Optimizer &optimizer, const char *name,
                                                       unique_ptr<Expression> value) {
	vector<unique_ptr<Expression>> children;
	children.push_back(std::move(value));
	auto bound = optimizer.BindAggregateFunction(name, std::move(children));
	auto &aggregate = bound->Cast<BoundAggregateExpression>();
	// Hand-built: a window is an operator-specific node, which the builder (scalar expressions) has no operation for.
	auto result = make_uniq<BoundWindowExpression>(ExpressionType::WINDOW_AGGREGATE, aggregate.return_type,
	                                               make_uniq<AggregateFunction>(aggregate.function),
	                                               std::move(aggregate.bind_info));
	result->children = std::move(aggregate.children);
	result->start = WindowBoundary::UNBOUNDED_PRECEDING;
	result->end = WindowBoundary::UNBOUNDED_FOLLOWING;
	return result;
}

unique_ptr<Expression> DirectHashAggregate(Optimizer &optimizer, const ExpressionBuilder &calc, const char *name,
                                           const ExprPtr &argument, const ExprPtr &parameter) {
	vector<unique_ptr<Expression>> children;
	if (argument) {
		children.push_back(calc.Out(argument));
	}
	if (parameter) {
		children.push_back(calc.Out(parameter));
	}
	return optimizer.BindAggregateFunction(name, std::move(children));
}

unique_ptr<BoundWindowExpression> DirectRunningSum(Optimizer &optimizer, const ExpressionBuilder &calc,
                                                   const ExprPtr &value, const ExprPtr &order, OrderType direction,
                                                   const vector<ExprPtr> &partitions) {
	auto sum = DirectWindowExtremum(optimizer, "sum", calc.Out(value));
	sum->end = WindowBoundary::CURRENT_ROW_ROWS;
	for (auto &partition : partitions) {
		sum->partitions.push_back(calc.Out(partition));
	}
	sum->orders.emplace_back(direction, OrderByNullType::NULLS_LAST, calc.Out(order));
	return sum;
}

bool DirectReadScope(const LogicalDecide &decide, const DirectClause &clause, DirectSharedScope &scope) {
	bool ok;
	auto when = clause.Membership(ok);
	if (!ok) {
		return false;
	}
	if (when) {
		if (!DirectIsSourceOnlyPredicate(*when, decide.decide_index, decide.SourceBindings())) {
			return false;
		}
		scope.when = std::move(when);
	}
	// A `by` key holds expressions, which can be volatile. A `per` key holds columns and relations only.
	for (auto &key : clause.PlainSum()->by) {
		if (!DirectIsDecisionFreeDeterministic(*key.grouping, decide.decide_index)) {
			return false;
		}
		scope.keys.push_back(key.Copy());
	}
	scope.per = clause.PerClass();
	for (auto &key : clause.classes) {
		scope.classes.push_back(key.Copy());
		scope.gated = scope.gated || key.no_group;
	}
	return true;
}

bool DirectSameScope(const DirectSharedScope &a, const DirectSharedScope &b) {
	return Expression::Equals(a.when, b.when) && DirectSameKey(a.keys, b.keys) && a.per == b.per &&
	       DirectSameKey(a.classes, b.classes);
}

bool DirectProveSharedScope(const LogicalDecide &decide, const vector<const DirectClause *> &clauses,
                            DirectSharedScope &scope) {
	D_ASSERT(!clauses.empty());
	if (!DirectReadScope(decide, *clauses[0], scope)) {
		return false;
	}
	for (idx_t i = 1; i < clauses.size(); i++) {
		DirectSharedScope other;
		if (!DirectReadScope(decide, *clauses[i], other) || !DirectSameScope(scope, other)) {
			return false;
		}
	}
	return true;
}

//! The same linear terms, in the same order: a `BETWEEN`, or two comparisons written apart, are one budget.
static bool DirectSameBudgetTerms(const DirectLinearPart &a, const DirectLinearPart &b) {
	if (a.terms.size() != b.terms.size()) {
		return false;
	}
	for (idx_t i = 0; i < a.terms.size(); i++) {
		if (a.terms[i].decision != b.terms[i].decision || a.terms[i].sign != b.terms[i].sign ||
		    !a.terms[i].coefficient->Equals(*b.terms[i].coefficient)) {
			return false;
		}
	}
	return true;
}

//! The limit of one clause: a constant the solver reads as a number, folded into the budget's interval, or a value of
//! the source row, kept for the plan to reduce per group.
static bool DirectReadBudgetLimit(const LogicalDecide &decide, ClientContext &context, const DirectClause &clause,
                                  DirectBudget &budget) {
	auto comparison = clause.Comparison();
	bool upper = DecideIsUpperBound(comparison);
	bool lower = DecideIsLowerBound(comparison);
	DirectLimit limit;
	if ((!upper && !lower) || !DirectReadLimit(decide, context, clause, limit)) {
		return false;
	}
	if (!limit.constant) {
		budget.data_limits.push_back(std::move(limit.data));
		return true;
	}
	bool strict = comparison == ExpressionType::COMPARE_LESSTHAN || comparison == ExpressionType::COMPARE_GREATERTHAN;
	// The tighter of two limits on a side, and of two equal ones the strict.
	auto tighten = [&](double &side, bool &side_strict, bool tighter) {
		if (tighter || (limit.number == side && strict)) {
			side = limit.number;
			side_strict = strict;
		}
	};
	if (upper) {
		tighten(budget.upper, budget.upper_strict, limit.number < budget.upper);
	}
	if (lower) {
		tighten(budget.lower, budget.lower_strict, limit.number > budget.lower);
	}
	return true;
}

//! One clause of the budget: `SUM(w*x)`, a plain SUM of linear terms (DirectProveSharedScope has proved it plain),
//! against its limit. The first clause sets the weights; each later one must have the same.
static bool DirectReadBudgetClause(const LogicalDecide &decide, ClientContext &context, const DirectClause &clause,
                                   bool first, DirectBudget &budget) {
	auto sum = clause.PlainSum();
	DirectLinearPart weights;
	if (!DirectOnlyLinearTerms(sum->terms) || !DirectReadLinearPart(decide, context, *sum, clause.written, weights)) {
		return false;
	}
	if (first) {
		budget.weights = std::move(weights);
	} else if (!DirectSameBudgetTerms(budget.weights, weights)) {
		return false;
	}
	return DirectReadBudgetLimit(decide, context, clause, budget);
}

bool DirectReadBudget(const LogicalDecide &decide, ClientContext &context, const vector<DirectClause> &clauses,
                      DirectBudget &budget) {
	vector<const DirectClause *> aggregates;
	for (auto &clause : clauses) {
		if (clause.Aggregate()) {
			aggregates.push_back(&clause);
		} else if (!clause.singleton_row) {
			return false;
		}
	}
	if (aggregates.empty() || !DirectProveSharedScope(decide, aggregates, budget.scope)) {
		return false;
	}
	budget.written = aggregates[0]->written;
	for (idx_t i = 0; i < aggregates.size(); i++) {
		if (!DirectReadBudgetClause(decide, context, *aggregates[i], i == 0, budget)) {
			return false;
		}
	}
	return true;
}

vector<ColumnBinding> DirectLayoutDataLimits(const ExpressionBuilder &calc, DirectProjectionStage &stage,
                                             const DirectBudget &budget, const ExprPtr &eligible,
                                             const std::function<unique_ptr<Expression>(const Expression &)> &over) {
	vector<ColumnBinding> limits;
	for (auto &limit : budget.data_limits) {
		auto value = calc.Cast(calc.Wrap(over(*limit.value)), LogicalType::DOUBLE);
		limits.push_back(stage.Add(calc.Out(DecideOnKeptRows(calc, eligible, value))));
	}
	return limits;
}

//! A limit on a whole sum as the whole number on its feasible side, and a strict one as the next past it:
//! `SUM(x) < 10` is `SUM(x) <= 9`, and `SUM(x) < 9.5` is too. An infinite limit stays infinite.
static ExprPtr WholeLimit(const ExpressionBuilder &calc, const ExprPtr &limit, bool upper, bool strict) {
	auto rounded = calc.Fn(upper == strict ? "ceil" : "floor", limit);
	return strict ? calc.Add(rounded, calc.Num(upper ? -1.0 : 1.0)) : rounded;
}

ExprPtr DirectBudgetLimit(const ExpressionBuilder &calc, const DirectBudget &budget, bool upper,
                          const vector<ExprPtr> &limits, bool whole) {
	auto side = [&](ExprPtr limit, bool strict) {
		return whole ? WholeLimit(calc, limit, upper, strict) : limit;
	};
	vector<ExprPtr> sides {
	    side(calc.Num(upper ? budget.upper : budget.lower), upper ? budget.upper_strict : budget.lower_strict)};
	auto strict = upper ? ExpressionType::COMPARE_LESSTHAN : ExpressionType::COMPARE_GREATERTHAN;
	for (idx_t j = 0; j < limits.size(); j++) {
		auto comparison = budget.data_limits[j].comparison;
		if (upper ? DecideIsUpperBound(comparison) : DecideIsLowerBound(comparison)) {
			sides.push_back(side(limits[j], comparison == strict));
		}
	}
	return upper ? calc.Min(sides) : calc.Max(sides);
}

unique_ptr<LogicalOperator> DirectAddInstanceFlag(Optimizer &optimizer, unique_ptr<LogicalOperator> input,
                                                  const Expression *when, const vector<DirectKeyElement> &classes,
                                                  const vector<DirectKeyElement> &groups, ColumnBinding &flag) {
	ExpressionBuilder calc(optimizer.context);
	auto active = calc.Wrap(DecideActiveWhen(calc, when));
	auto in_class = active;
	for (auto &key : classes) {
		if (key.no_group) {
			auto value = DecideOnKeptRows(calc, active, calc.Of(*key.grouping));
			in_class = calc.If(calc.IsNull(value), calc.Bool(false), in_class);
		}
	}
	// One flag per `by` group: a class's reducers read its group, so a group no class reaches has no instance.
	auto any_class = DirectWindowExtremum(optimizer, "bool_or", calc.Out(in_class));
	for (auto &group : groups) {
		any_class->partitions.push_back(calc.Out(DecideOnKeptRows(calc, active, calc.Of(*group.grouping))));
	}
	auto index = optimizer.binder.GenerateTableIndex();
	auto window = make_uniq<LogicalWindow>(index);
	window->expressions.push_back(std::move(any_class));
	window->children.push_back(std::move(input));
	flag = ColumnBinding(index, 0);
	return std::move(window);
}

DirectCarried DirectCarriedOf(const DirectScopeState &state, idx_t source_width) {
	DirectCarried carried;
	carried.source.assign(state.input_bindings.begin(),
	                      state.input_bindings.begin() + NumericCast<int64_t>(source_width));
	static_cast<DirectScopeColumns &>(carried) = state.scopes.at(0);
	return carried;
}

DirectClassKey DirectClassKeyOf(const vector<DirectKeyElement> &keys, bool drops_rows) {
	DirectClassKey key;
	bool has_no_class_element = false;
	for (auto &element : keys) {
		key.types.push_back(element.grouping->return_type);
		key.equal.push_back(element.no_group);
		has_no_class_element = has_no_class_element || element.no_group;
	}
	if (drops_rows && !has_no_class_element) {
		key.types.push_back(LogicalType::UTINYINT);
		key.equal.push_back(true);
	}
	return key;
}

ExprPtr DirectClassPresent(const ExpressionBuilder &calc, const DirectClassKey &key, const vector<ExprPtr> &columns) {
	D_ASSERT(columns.size() == key.types.size());
	ExprPtr present;
	for (idx_t i = 0; i < columns.size(); i++) {
		if (key.equal[i]) {
			auto has_value = calc.Not(calc.IsNull(columns[i]));
			present = present ? calc.And(present, has_value) : has_value;
		}
	}
	return present ? present : calc.Bool(true);
}

//! The columns of one scope in the scope projection: whether the row is eligible and its class key, added to
//! `expressions`, the projection `state_index`'s.
static DirectScopeColumns ProjectOneScope(const ExpressionBuilder &calc, DirectScopeInput &scope, idx_t state_index,
                                          vector<unique_ptr<Expression>> &expressions) {
	DirectScopeColumns columns;
	auto active = calc.Wrap(DecideActiveWhen(calc, scope.when));
	auto eligible = active;
	vector<ExprPtr> key_values;
	for (auto &key : *scope.keys) {
		auto value = calc.Of(*key.grouping);
		key_values.push_back(scope.when ? DecideOnKeptRows(calc, active, value) : value);
		if (key.no_group) {
			eligible = calc.If(calc.IsNull(key_values.back()), calc.Bool(false), eligible);
		}
	}
	columns.key = DirectClassKeyOf(*scope.keys, scope.when != nullptr || scope.instance != nullptr);
	if (scope.instance) {
		eligible = calc.If(calc.Wrap(std::move(scope.instance)), eligible, calc.Bool(false));
		// The instance is the second reason a row is in no class, after a `when`, which has put NULL in every
		// column of the key already: it does the same, so no join finds a class for the row.
		for (auto &value : key_values) {
			value = calc.If(eligible, value, calc.Constant(Value(value->return_type)));
		}
	}
	if (key_values.size() < columns.key.types.size()) {
		// No element can say a row is in no class, and a `when` or an instance can: the marker does.
		key_values.push_back(
		    calc.If(eligible, calc.Constant(Value::UTINYINT(0)), calc.Constant(Value(LogicalType::UTINYINT))));
	}
	columns.eligible = ColumnBinding(state_index, expressions.size());
	expressions.push_back(calc.Out(eligible));
	for (auto &value : key_values) {
		columns.keys.emplace_back(state_index, expressions.size());
		expressions.push_back(calc.Out(value));
	}
	return columns;
}

DirectScopeState DirectProjectScopes(Binder &binder, unique_ptr<LogicalOperator> input, vector<DirectScopeInput> scopes,
                                     vector<unique_ptr<Expression>> extra) {
	ExpressionBuilder calc(binder.context);
	input->ResolveOperatorTypes();
	auto bindings = input->GetColumnBindings();
	auto &types = input->types;
	DirectScopeState state;
	state.input_bindings = bindings;
	state.scopes.resize(scopes.size());
	bool scoped = false;
	for (auto &scope : scopes) {
		scoped = scoped || scope.scoped;
	}
	if (!scoped && extra.empty()) {
		state.plan = std::move(input);
		return state;
	}
	state.state_index = binder.GenerateTableIndex();
	vector<unique_ptr<Expression>> expressions;
	for (idx_t i = 0; i < bindings.size(); i++) {
		expressions.push_back(calc.Out(calc.Col(types[i], bindings[i])));
		state.input_bindings[i] = ColumnBinding(state.state_index, i);
	}
	for (idx_t i = 0; i < scopes.size(); i++) {
		if (scopes[i].scoped) {
			state.scopes[i] = ProjectOneScope(calc, scopes[i], state.state_index, expressions);
		}
	}
	for (auto &column : extra) {
		state.extra.emplace_back(state.state_index, expressions.size());
		expressions.push_back(std::move(column));
	}
	auto projection = make_uniq<LogicalProjection>(state.state_index, std::move(expressions));
	projection->children.push_back(std::move(input));
	state.plan = std::move(projection);
	return state;
}

unique_ptr<Expression> DirectGateInstance(Optimizer &optimizer, const ExpressionBuilder &calc,
                                          unique_ptr<LogicalOperator> &input, bool gated, const Expression *when,
                                          const vector<DirectKeyElement> &classes,
                                          const vector<DirectKeyElement> &groups) {
	if (!gated) {
		return nullptr;
	}
	ColumnBinding flag;
	input = DirectAddInstanceFlag(optimizer, std::move(input), when, classes, groups, flag);
	return calc.Out(calc.Col(LogicalType::BOOLEAN, flag));
}

DirectNumberedRows DirectCrossWithNumbers(Binder &binder, const ExpressionBuilder &calc,
                                          unique_ptr<LogicalOperator> input, idx_t count) {
	vector<vector<unique_ptr<Expression>>> numbers;
	for (idx_t n = 0; n < count; n++) {
		vector<unique_ptr<Expression>> row;
		row.push_back(calc.Out(calc.Constant(Value::BIGINT(NumericCast<int64_t>(n)))));
		numbers.push_back(std::move(row));
	}
	auto numbers_index = binder.GenerateTableIndex();
	auto numbers_get =
	    make_uniq<LogicalExpressionGet>(numbers_index, vector<LogicalType> {LogicalType::BIGINT}, std::move(numbers));
	numbers_get->children.push_back(make_uniq<LogicalDummyScan>(binder.GenerateTableIndex()));
	DirectNumberedRows result;
	result.plan = LogicalCrossProduct::Create(std::move(input), std::move(numbers_get));
	result.number = calc.Col(LogicalType::BIGINT, ColumnBinding(numbers_index, 0));
	return result;
}

ExprPtr DirectPick(const ExpressionBuilder &calc, const ExprPtr &number, const vector<ExprPtr> &choices) {
	D_ASSERT(!choices.empty());
	auto chosen = choices.back();
	for (idx_t n = choices.size() - 1; n-- > 0;) {
		auto named =
		    calc.Cmp(ExpressionType::COMPARE_EQUAL, number, calc.Constant(Value::BIGINT(NumericCast<int64_t>(n))));
		chosen = calc.If(named, choices[n], chosen);
	}
	return chosen;
}

DirectScopeState DirectProjectScope(Binder &binder, unique_ptr<LogicalOperator> input, bool scoped,
                                    const Expression *when, const vector<DirectKeyElement> &keys,
                                    vector<unique_ptr<Expression>> extra, unique_ptr<Expression> instance) {
	vector<DirectScopeInput> scopes;
	scopes.push_back({scoped, when, &keys, std::move(instance)});
	return DirectProjectScopes(binder, std::move(input), std::move(scopes), std::move(extra));
}

ExprPtr DirectRowBoundCheck(ClientContext &context, const ExpressionBuilder &calc, const DirectRowBound &bound) {
	auto passes = calc.Bool(true);
	auto check = passes;
	auto as_double = calc.Cast(calc.Of(*bound.value), LogicalType::DOUBLE);
	if (std::isfinite(DirectMagnitudeBound(context, *bound.value))) {
		// A value of an exact type is never NaN or infinite, so the row raises nothing.
		return passes;
	}
	if (bound.coefficient) {
		check = calc.If(calc.Fn("isfinite", as_double), passes,
		                calc.RaiseInvalidValue(DecideValueRole::COEFFICIENT, bound.written, bound.place));
	} else if (bound.reject_nan) {
		check = calc.If(calc.Fn("isnan", as_double),
		                calc.RaiseInvalidValue(DecideValueRole::BOUND, bound.written, bound.place), passes);
	}
	// A NULL value skips the instance it reaches.
	check = calc.If(calc.IsNull(calc.Of(*bound.value)), passes, check);
	if (bound.kept) {
		check = calc.If(calc.Of(*bound.kept), check, passes);
	}
	return check;
}

ExprPtr DirectFixedValueCheck(ClientContext &context, const ExpressionBuilder &calc,
                              const DirectSourceFixedValue &fixed,
                              const std::function<unique_ptr<Expression>(const Expression &)> &over) {
	DirectRowBound bound;
	bound.value = over(*fixed.value);
	if (fixed.when) {
		bound.kept = DecideActiveWhen(calc, over(*fixed.when).get());
	}
	bound.reject_nan = fixed.reject_nan;
	bound.coefficient = fixed.coefficient;
	bound.written = fixed.written;
	bound.place = fixed.place;
	return DirectRowBoundCheck(context, calc, bound);
}

//===--------------------------------------------------------------------===//
// Group bounds
//===--------------------------------------------------------------------===//

bool DirectInclusiveRows(double limit, ExpressionType comparison, bool upper, idx_t &rows, bool &impossible) {
	bool strict = comparison == (upper ? ExpressionType::COMPARE_LESSTHAN : ExpressionType::COMPARE_GREATERTHAN);
	// Past 2^53 a whole number cannot step by one: floor(limit) + 1 would round back onto the limit.
	if (strict && !upper && limit >= DECIDE_MAX_EXACT_INTEGER) {
		return false;
	}
	double inclusive = strict ? DecideStrictBound(!upper, limit) : (upper ? std::floor(limit) : std::ceil(limit));
	rows = 0;
	if (upper ? inclusive < 0.0 : inclusive <= 0.0) {
		impossible |= upper;
		return true;
	}
	if (!DecideIsWithinExactRange(inclusive)) {
		return false;
	}
	rows = static_cast<idx_t>(inclusive);
	return true;
}

ExprPtr DirectInclusiveRowsExpr(const ExpressionBuilder &calc, ExpressionType comparison, bool upper,
                                const std::function<ExprPtr()> &value) {
	bool strict = comparison == (upper ? ExpressionType::COMPARE_LESSTHAN : ExpressionType::COMPARE_GREATERTHAN);
	auto inclusive = calc.Cast(calc.Fn(upper == strict ? "ceil" : "floor", value()), LogicalType::BIGINT);
	if (strict) {
		auto one = calc.Constant(Value::BIGINT(1));
		inclusive = upper ? calc.Sub(inclusive, one) : calc.Add(inclusive, one);
	}
	auto beyond_bigint =
	    calc.Cmp(ExpressionType::COMPARE_GREATERTHANOREQUALTO, value(), calc.Num(DECIDE_FIRST_DOUBLE_BEYOND_BIGINT));
	auto bounded = calc.If(beyond_bigint, calc.Constant(Value::BIGINT(std::numeric_limits<int64_t>::max())), inclusive);
	auto below_zero =
	    calc.Cmp(strict == upper ? ExpressionType::COMPARE_LESSTHANOREQUALTO : ExpressionType::COMPARE_LESSTHAN,
	             value(), calc.Num(0.0));
	auto limit = calc.If(below_zero, calc.Constant(Value::BIGINT(upper ? -1 : 0)), bounded);
	auto open = calc.Constant(Value::BIGINT(upper ? std::numeric_limits<int64_t>::max() : 0));
	return calc.If(calc.IsNull(value()), open, limit);
}

ExprPtr DirectGroupCountLimitRows(const ExpressionBuilder &calc, Optimizer &optimizer, const DirectCountLimit &count,
                                  bool upper, const ExprPtr &value) {
	return DirectInclusiveRowsExpr(calc, count.comparison, upper, [&]() {
		if (count.negated) {
			return calc.Wrap(DirectScaledTerm(optimizer, calc.Out(value), -1));
		}
		return calc.Cast(value, LogicalType::DOUBLE);
	});
}

bool DirectLinearScore::Prove(const LogicalDecide &decide, const DirectObjective &objective, ClientContext &context) {
	// Every linear term in x scores separately: `SUM((p + q) * x)` splits into `p * x` and `q * x`, and the score
	// adds the signed coefficients in order, as the solver's like-term collection does.
	auto &parts = objective.parts;
	idx_t term_count = 0;
	objective_written = objective.written;
	for (auto &part : parts) {
		if (!part.IsPlainSum() || !DirectOnlyLinearTerms(part.terms)) {
			return false;
		}
		term_count += part.terms.size();
	}
	for (auto &part : parts) {
		// A query-wide factor on the reducer (`2 * SUM(...)`, `SUM(...) / 2`) scales every term of that part and no
		// other. It must be a finite constant, and a divisor must not be zero. Anything else stays on the solver.
		DirectLinearPart read;
		unique_ptr<Expression> kept;
		if (!DirectReadLinearPart(decide, context, part, objective.written, read) ||
		    !DirectObjectivePartKept(decide, part, kept)) {
			return false;
		}
		for (auto &term : read.terms) {
			if (term_count > 1 && DirectMayThrow(*term.coefficient)) {
				return false;
			}
			terms.push_back({part_names.size(), read.sign * term.sign, std::move(term.coefficient), read.factor});
		}
		// Every term is in `x`, the one decision.
		part_names.push_back(std::move(read.names[0]));
		part_kept.push_back(std::move(kept));
	}
	return true;
}

bool DirectLinearScore::CanFail(Optimizer &optimizer) const {
	double total = 0.0;
	for (auto &term : terms) {
		total += DirectScaledMagnitude(optimizer, *term.coefficient, term.factor);
	}
	return !DirectSumIsFinite(total);
}

bool DirectLinearScore::PartIsFiniteConstant(Optimizer &optimizer, idx_t part) const {
	vector<DirectSignedValue> values;
	const Term *scaling = nullptr;
	for (auto &term : terms) {
		if (term.part == part) {
			values.push_back({term.sign, term.coefficient->Copy()});
			scaling = &term;
		}
	}
	D_ASSERT(scaling);
	return DirectIsFiniteWhereKept(optimizer, values, scaling->factor);
}

ExprPtr DirectLinearScore::Check(const ExpressionBuilder &calc, Optimizer &optimizer, const Over &over,
                                 const ExprPtr &combined_score, const vector<ExprPtr> &part_scores) const {
	// A reducer whose coefficient fails is named before the score they make together.
	vector<unique_ptr<Expression>> checks;
	for (idx_t p = 0; p < part_scores.size(); p++) {
		// Every part has a term (PartIsFiniteConstant finds it).
		D_ASSERT(part_scores[p]);
		if (!PartIsFiniteConstant(optimizer, p)) {
			checks.push_back(calc.Out(DecideNumberCheck(calc, part_scores[p], part_names[p])));
		}
	}
	// The score adds the parts, each checked before: past a DOUBLE it names the objective.
	checks.push_back(calc.Out(DecideNumberCheck(calc, combined_score, objective_written)));
	return calc.Wrap(DirectAllHold(calc, std::move(checks)));
}

ExprPtr DirectLinearScore::Combined(const ExpressionBuilder &calc, Optimizer &optimizer, const Over &over,
                                    vector<ExprPtr> &part_scores) const {
	ExprPtr combined_score;
	// Without an objective there are no parts and every row scores 0.
	if (terms.size() != 1 || terms[0].sign < 0) {
		combined_score = calc.Num(0.0);
	}
	part_scores.resize(part_names.size());
	for (auto &part : terms) {
		auto coefficient = over(*part.coefficient);
		auto term = calc.Wrap(DirectScaledTerm(optimizer, std::move(coefficient), part.sign, part.factor));
		if (auto &kept = part_kept[part.part]) {
			// A row the part drops reads no coefficient, so nothing in it can raise, and scores 0.
			auto over_state = over(*kept);
			term = calc.If(calc.Wrap(DecideActiveWhen(calc, over_state.get())), term, calc.Num(0.0));
		}
		combined_score = combined_score ? calc.Add(combined_score, term) : term;
		part_scores[part.part] = part_scores[part.part] ? calc.Add(part_scores[part.part], term) : term;
	}
	return combined_score;
}

} // namespace duckdb
