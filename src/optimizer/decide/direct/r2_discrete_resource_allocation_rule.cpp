#include "duckdb/optimizer/decide/direct/direct_rules.hpp"

#include <cmath>

#include "duckdb/common/decide_numeric_policy.hpp"
#include "duckdb/optimizer/decide/direct/direct_budget_price.hpp"
#include "duckdb/optimizer/decide/direct/direct_runtime_checks.hpp"
#include "duckdb/optimizer/decide/direct/direct_source_reader.hpp"
#include "duckdb/optimizer/optimizer.hpp"
#include "duckdb/planner/binder.hpp"
#include "duckdb/planner/expression/bound_window_expression.hpp"
#include "duckdb/planner/operator/logical_window.hpp"

namespace duckdb {

//! Each rule keeps its helpers in its own named namespace: unity builds compile every rule file in one translation
//! unit, where two anonymous namespaces would merge and same-named helpers would collide.
namespace direct_r2_discrete_resource_allocation {

constexpr const char *RULE_NAME = "R2_DISCRETE_RESOURCE_ALLOCATION";

//! What CheckCondition proved: one row-scoped INT decision and a priced budget over it (DirectPricedProblem, whole)
//! that covers every row, with weight 1 and constant limits rounded to the whole numbers the sum can take.
struct Condition final : DirectApplicabilityCondition {
	DirectPricedProblem problem;
	//! The decision's name, which the whole-number range error quotes, where it is declared, which the error points at,
	//! and its output type.
	string name;
	optional_idx declaration;
	LogicalType output_type;
};

//! A constant limit as the whole number a whole sum must meet: rounded toward the feasible side, and past it when the
//! limit is strict (DecideStrictBound). An infinite limit stays infinite.
double WholeLimit(double limit, bool strict, bool upper) {
	if (strict) {
		return DecideStrictBound(!upper, limit);
	}
	return upper ? std::floor(limit) : std::ceil(limit);
}

//! One budget over every row, `L <= SUM(x) <= U`, with constant limits: the weight on the decision folds to 1. A
//! scope, a limit of the data and another weight are R2-2's and R2-3's.
bool ProveBudget(ClientContext &context, DirectBudget &budget) {
	double weight;
	if (budget.scope.Scoped() || !budget.data_limits.empty() ||
	    !DirectFoldConstantSum(context, DirectValuesOn(budget.weights, 0), weight) || weight != 1.0) {
		return false;
	}
	budget.lower = WholeLimit(budget.lower, budget.lower_strict, false);
	budget.upper = WholeLimit(budget.upper, budget.upper_strict, true);
	budget.lower_strict = budget.upper_strict = false;
	return true;
}

class Rule final : public DirectSolveRule {
public:
	const char *Name() const override {
		return RULE_NAME;
	}

	unique_ptr<DirectApplicabilityCondition> CheckCondition(const LogicalDecide &decide,
	                                                        ClientContext &context) const override {
		vector<DirectClause> clauses;
		DirectObjective objective;
		if (!DirectIsOneRowDecision(decide, DirectDomain::INT) || !DirectReadClauses(context, decide, clauses) ||
		    !DirectReadObjective(context, decide, objective)) {
			return nullptr;
		}
		auto condition = make_uniq<Condition>();
		condition->source_reads = 2;
		auto &problem = condition->problem;
		problem.whole = true;
		problem.objective_written = objective.written;
		if (!DirectReadBudget(decide, context, clauses, problem.budget) || !ProveBudget(context, problem.budget) ||
		    !DirectReadBounds(decide, clauses, context, problem.bounds) ||
		    !DirectReadPricedObjective(decide, objective, context, problem)) {
			return nullptr;
		}
		condition->name = decide.bound.variables[0]->GetName();
		condition->declaration = decide.bound.variable_scopes[0].declaration;
		condition->output_type = decide.bound.variables[0]->return_type;
		return std::move(condition);
	}

	string Summary() const override {
		return "min SUM(K*x^2 + b*x), x whole, l <= x <= u, L <= SUM(x) <= U";
	}

	DirectSubstitute Apply(DirectSourceReader &reader, Optimizer &optimizer,
	                       const DirectApplicabilityCondition &candidate) const override;
};

//===--------------------------------------------------------------------===//
// Plan
//===--------------------------------------------------------------------===//

//! The units still owed, over the second read priced by the class plan (DirectPricedRows): each item holds its floor
//! at the price, and the first `T - SUM(floor)` items in order of their next unit's cost take one more.
//!
//!   P7  the source columns, the floor, its next cost and T, and the checks: the class plan's and the floor's range
//!   W   one window in order of the next cost: each item's rank (ROW_NUMBER, so ties take the sort's order, D4) and
//!       the floors' sum, framed over every row so that it shares the rank's sort
//!   A   the source columns, x, and the column of the checks
//!
//! The window holds every row before it gives one, and the checks stand below it.
class PlanBuilder {
public:
	PlanBuilder(const Condition &condition_p, Optimizer &optimizer_p, const vector<LogicalType> &source_types_p)
	    : condition(condition_p), optimizer(optimizer_p), binder(optimizer_p.binder), calc(optimizer_p.context),
	      source_types(source_types_p) {
	}

	DirectSubstitute TopUp(DirectPricedRows priced) const {
		D_ASSERT(priced.answers.size() == 1 && priced.next_costs.size() == 1);
		// P7.
		DirectProjectionStage p7(binder.GenerateTableIndex());
		auto source = p7.Forward(priced.source, source_types);
		auto floor = Double(priced.answers[0]);
		auto floored = p7.Add(calc.Out(floor));
		auto cost = p7.Add(calc.Out(Double(priced.next_costs[0])));
		auto target = p7.Add(calc.Out(Double(priced.target)));
		vector<unique_ptr<Expression>> checks;
		checks.push_back(calc.Out(calc.Col(LogicalType::BOOLEAN, priced.valid)));
		// x is the floor or one more, and one more than 2^53 is no DOUBLE of its own.
		checks.push_back(DirectCheckWholeAnswer(calc, floor, condition.name, condition.declaration));
		auto valid = p7.Add(DirectAllHold(calc, std::move(checks)));
		auto plan = p7.Finish(std::move(priced.plan));

		// W: hand-built, as the builder has no operation for a window.
		auto window = make_uniq<LogicalWindow>(binder.GenerateTableIndex());
		auto by_cost = [&](BoundWindowExpression &expression) {
			expression.orders.emplace_back(OrderType::ASCENDING, OrderByNullType::NULLS_LAST, calc.Out(Double(cost)));
		};
		auto rank =
		    make_uniq<BoundWindowExpression>(ExpressionType::WINDOW_ROW_NUMBER, LogicalType::BIGINT, nullptr, nullptr);
		rank->start = WindowBoundary::UNBOUNDED_PRECEDING;
		rank->end = WindowBoundary::UNBOUNDED_FOLLOWING;
		by_cost(*rank);
		auto total = DirectWindowExtremum(optimizer, "sum", calc.Out(Double(floored)));
		by_cost(*total);
		window->expressions.push_back(std::move(rank));
		window->expressions.push_back(std::move(total));
		auto rank_column = calc.Col(LogicalType::BIGINT, ColumnBinding(window->window_index, 0));
		auto total_column = Double(ColumnBinding(window->window_index, 1));
		window->children.push_back(std::move(plan));

		// A: an item ranked within the units owed takes one more. The checks below the window raised for a floor
		// past the exact range, so the cast holds.
		DirectProjectionStage a(binder.GenerateTableIndex());
		for (idx_t i = 0; i < source.size(); i++) {
			a.Add(calc.Out(calc.Col(source_types[i], source[i])));
		}
		auto owed = calc.Sub(Double(target), total_column);
		auto takes =
		    calc.Cmp(ExpressionType::COMPARE_LESSTHANOREQUALTO, calc.Cast(rank_column, LogicalType::DOUBLE), owed);
		auto x = calc.Add(Double(floored), calc.If(takes, calc.Num(1.0), calc.Num(0.0)));
		a.Add(calc.Out(calc.Cast(x, condition.output_type)));
		a.Add(calc.Out(calc.Col(LogicalType::BOOLEAN, valid)));

		DirectSubstitute substitute;
		for (idx_t i = 0; i <= source.size(); i++) {
			substitute.slot_map.push_back(i);
		}
		substitute.prunable_decisions.push_back(1);
		substitute.validated_columns.push_back(source.size() + 1);
		substitute.child = a.Finish(std::move(window));
		return substitute;
	}

private:
	const Condition &condition;
	Optimizer &optimizer;
	Binder &binder;
	ExpressionBuilder calc;
	vector<LogicalType> source_types;

	ExprPtr Double(ColumnBinding binding) const {
		return calc.Col(LogicalType::DOUBLE, binding);
	}
};

//! Group-then-join over two reads of the source, as R3 prices its budget (DirectPriceClasses, DirectPriceRows), then
//! the units still owed (PlanBuilder::TopUp).
DirectSubstitute Rule::Apply(DirectSourceReader &reader, Optimizer &optimizer,
                             const DirectApplicabilityCondition &candidate) const {
	auto &condition = static_cast<const Condition &>(candidate);
	auto &source_bindings = reader.SourceBindings();
	auto &source_types = reader.SourceTypes();
	auto classes = DirectBuildOverRead(reader, reader.ReadSource(), [&](unique_ptr<LogicalOperator> rows) {
		return DirectPriceClasses(condition.problem, optimizer, source_bindings, source_types, std::move(rows));
	});
	return DirectBuildOverOneRead(reader, [&](unique_ptr<LogicalOperator> rows) {
		auto priced = DirectPriceRows(condition.problem, optimizer, source_bindings, source_types, std::move(rows),
		                              std::move(classes));
		return PlanBuilder(condition, optimizer, source_types).TopUp(std::move(priced));
	});
}

} // namespace direct_r2_discrete_resource_allocation

unique_ptr<DirectSolveRule> MakeR2DiscreteResourceAllocationRule() {
	return make_uniq<direct_r2_discrete_resource_allocation::Rule>();
}

} // namespace duckdb
