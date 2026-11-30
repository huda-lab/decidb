#include "duckdb/optimizer/decide/direct/direct_rules.hpp"

#include <cmath>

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

//! What CheckCondition proved: one row-scoped INT decision and a priced budget over it (DirectPricedProblem, whole),
//! in any scope, with a weight of 1 once FoldWeight has divided it out.
struct Condition final : DirectApplicabilityCondition {
	DirectPricedProblem problem;
	//! The decision's name, which the whole-number range error quotes, where it is declared, which the error points at,
	//! and its output type.
	string name;
	optional_idx declaration;
	LogicalType output_type;
};

//! D3: a budget whose weight on every decision is one nonzero whole constant `c` is the budget on `SUM(x)` with each
//! limit divided by `c`, as MIP presolve divides an integer row by its common coefficient; the class plan then rounds
//! each limit (D8), so `SUM(2*x) <= 9` is `SUM(x) <= 4`. A negative `c` swaps the sides. A weight that is no whole
//! number declines (D11), and so does a weight of 0.
bool FoldWeight(ClientContext &context, DirectBudget &budget) {
	double weight;
	if (!DirectFoldConstantSum(context, DirectValuesOn(budget.weights, 0), weight) || weight == 0.0 ||
	    std::floor(weight) != weight) {
		return false;
	}
	// The decision's terms become one, their signed sum divided by `c`: the sum folds to `c` exactly, where quotients
	// term by term need not add up to 1 (six of 1/6 are 0.9999999999999999). A NULL guard around a value still makes
	// the sum NULL on the row it skips.
	ExpressionBuilder calc(context);
	auto divide = [&](unique_ptr<Expression> value) {
		return calc.Out(calc.Div(calc.Cast(calc.Wrap(std::move(value)), LogicalType::DOUBLE), calc.Num(weight)));
	};
	ExprPtr sum;
	for (auto &value : DirectValuesOn(budget.weights, 0)) {
		auto term = calc.Wrap(std::move(value.expr));
		auto signed_term = value.sign < 0 ? calc.Neg(term) : term;
		sum = sum ? calc.Add(sum, signed_term) : signed_term;
	}
	budget.weights.terms.clear();
	budget.weights.terms.push_back({0, 1, divide(calc.Out(sum))});
	for (auto &limit : budget.data_limits) {
		limit.value = divide(std::move(limit.value));
		if (weight < 0.0) {
			limit.comparison = FlipComparisonExpression(limit.comparison);
		}
	}
	budget.lower /= weight;
	budget.upper /= weight;
	if (weight < 0.0) {
		std::swap(budget.lower, budget.upper);
		std::swap(budget.lower_strict, budget.upper_strict);
	}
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
		condition->source_reads = 3;
		auto &problem = condition->problem;
		problem.whole = true;
		problem.objective_written = objective.written;
		if (!DirectReadBudget(decide, context, clauses, problem.budget) || !FoldWeight(context, problem.budget) ||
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
		return "min SUM(K*x^2 + b*x), x whole, l <= x <= u, L <= SUM(c*x) <= U";
	}

	DirectSubstitute Apply(DirectSourceReader &reader, Optimizer &optimizer,
	                       const DirectApplicabilityCondition &candidate) const override;
};

//===--------------------------------------------------------------------===//
// Plan
//===--------------------------------------------------------------------===//

//! The units still owed, over the last read priced by the class plan (DirectPricedRows): each item holds its floor
//! at its group's price, and the first `T - SUM(floor)` items of the group in order of their next unit's cost take
//! one more.
//!
//!   P7  the source columns, the group key, the floor, its next cost and T, and the checks: the class plan's and the
//!       floor's range
//!   W   one window over each group in order of the next cost: each item's rank (ROW_NUMBER, so ties take the sort's
//!       order, D4) and the floors' sum, framed over the group so that it shares the rank's sort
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
		auto keys = p7.Forward(priced.keys, priced.key_types);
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
			for (idx_t i = 0; i < keys.size(); i++) {
				expression.partitions.push_back(calc.Out(calc.Col(priced.key_types[i], keys[i])));
			}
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

		// A: an item ranked within the units owed takes one more; a row in no group has no T, and takes none. The
		// checks below the window raised for a floor past the exact range, so the cast holds.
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

//! Group-then-join over three reads of the source, as R3 prices its budget (DirectPriceTotals, DirectPriceClasses,
//! DirectPriceRows), then the units still owed (PlanBuilder::TopUp).
DirectSubstitute Rule::Apply(DirectSourceReader &reader, Optimizer &optimizer,
                             const DirectApplicabilityCondition &candidate) const {
	auto &condition = static_cast<const Condition &>(candidate);
	auto &source_bindings = reader.SourceBindings();
	auto &source_types = reader.SourceTypes();
	auto totals = DirectBuildOverRead(reader, reader.ReadSource(), [&](unique_ptr<LogicalOperator> rows) {
		return DirectPriceTotals(condition.problem, optimizer, source_bindings, source_types, std::move(rows));
	});
	auto classes = DirectBuildOverRead(reader, reader.ReadSource(), [&](unique_ptr<LogicalOperator> rows) {
		return DirectPriceClasses(condition.problem, optimizer, source_bindings, source_types, std::move(rows),
		                          std::move(totals));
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
