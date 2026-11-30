#include "duckdb/optimizer/decide/direct/direct_rules.hpp"

#include <algorithm>

#include "duckdb/common/decide_numeric_policy.hpp"
#include "duckdb/optimizer/decide/direct/direct_bound_reader.hpp"
#include "duckdb/optimizer/decide/direct/direct_expression.hpp"
#include "duckdb/optimizer/decide/direct/direct_monge_pairs.hpp"
#include "duckdb/optimizer/decide/direct/direct_plan_fragments.hpp"
#include "duckdb/optimizer/decide/direct/direct_runtime_checks.hpp"
#include "duckdb/optimizer/optimizer.hpp"
#include "duckdb/planner/binder.hpp"
#include "duckdb/planner/expression/bound_columnref_expression.hpp"
#include "duckdb/planner/operator/logical_window.hpp"

namespace duckdb {

//! Each rule keeps its helpers in its own named namespace: unity builds compile every rule file in one translation
//! unit, where two anonymous namespaces would merge and same-named helpers would collide.
namespace direct_o2_monge_transportation {

constexpr const char *RULE_NAME = "O2_MONGE_TRANSPORTATION";

//! The mass of one side: the right side of its constraint, a column of the side that its key determines.
struct Mass {
	//! The right side as written, which the plan evaluates on the side's rows as the solver does.
	unique_ptr<Expression> value;
	//! The constraint it bounds, which a message about its total names.
	DecideClauseRef clause;
};

//! What CheckCondition proved: a transport of mass between the classes of the two sides, each class shipping or
//! receiving its mass, costed by a distance of one position of each side, minimized. The optimum ships along one mass
//! line on which each side's classes lie in the order of their positions.
struct Condition final : DirectApplicabilityCondition {
	DirectPairs pairs;
	Mass left;
	Mass right;
};

class Rule final : public DirectSolveRule {
public:
	const char *Name() const override {
		return RULE_NAME;
	}
	unique_ptr<DirectApplicabilityCondition> CheckCondition(const LogicalDecide &decide,
	                                                        ClientContext &context) const override {
		vector<DirectClause> clauses;
		DirectSourceFacts source(context, decide);
		auto condition = make_uniq<Condition>();
		auto &pairs = condition->pairs;
		if (!DirectIsOneRowDecision(decide, DirectDomain::REAL) ||
		    !DirectReadPairs(context, decide, source, clauses, pairs)) {
			return nullptr;
		}
		// A distance minimized: a product is no Monge cost for masses, and a distance of negative weight is maximized.
		if (!pairs.distance || pairs.sign < 0) {
			return nullptr;
		}
		if (!ReadMass(source, source.left, pairs.left, clauses[pairs.left.clause], condition->left) ||
		    !ReadMass(source, source.right, pairs.right, clauses[pairs.right.clause], condition->right)) {
			return nullptr;
		}
		// A mass the bound-side rewrite reads from a table of its class's values is no column of the source, so the
		// plan has no table to join.
		D_ASSERT(decide.bound.bound_aggregates.empty());
		// The source's rows are read once: by the pairs (each side reads its own rows). The row checks of the masses
		// (a NaN) are made on the pairs too, as the solver makes them, rather than on a copy of the pairs.
		condition->source_reads = 1;
		condition->checks_on_pairs = true;
		for (auto &check : decide.value_checks) {
			pairs.checks.push_back(check->Copy());
		}
		return std::move(condition);
	}
	string Summary() const override {
		return "x >= 0, SUM(x) = mass in each left and each right class, min SUM(ABS(a - b)*x) or SUM((a - b)^2*x)";
	}
	DirectSubstitute Apply(DirectSourceReader &reader, Optimizer &optimizer,
	                       const DirectApplicabilityCondition &candidate) const override;

private:
	//! The right side of the side's constraint: a column of the side (`columns`), which holds no NULL and which the
	//! side's key determines, so each class has one mass.
	static bool ReadMass(const DirectSourceFacts &source, const vector<ColumnBinding> &columns,
	                     const DirectPairSide &side, const DirectClause &clause, Mass &mass) {
		auto column = DirectPairColumnOf(clause.Rhs());
		if (!column) {
			return false;
		}
		auto binding = column->binding;
		auto in = [](const vector<ColumnBinding> &list, ColumnBinding at) {
			return std::find(list.begin(), list.end(), at) != list.end();
		};
		if (!in(columns, binding) || !in(source.not_null, binding) || !DirectPairDetermines(source, side, binding)) {
			return false;
		}
		mass.value = clause.Rhs().Copy();
		mass.clause = clause.written;
		return true;
	}
};

//! The columns a side's plan adds after the side's own: whether the row is the copy of its class that ships, the ends
//! of its class's interval on the mass line, the side's total mass, and whether a mass is infinite or negative beyond
//! the tolerance.
enum SideColumn : idx_t { FIRST, LO, HI, TOTAL, BAD_MASS };

//! Builds the plan of one problem whose condition holds (DirectBuildPairs): each side lays its classes end to end on
//! the mass line on its own rows, and each pair ships the overlap of its two intervals.
class PlanBuilder {
public:
	PlanBuilder(const Condition &condition_p, Optimizer &optimizer_p, const vector<ColumnBinding> &source_bindings_p,
	            const vector<LogicalType> &source_types_p)
	    : condition(condition_p), optimizer(optimizer_p), binder(optimizer_p.binder), calc(optimizer_p.context),
	      source_bindings(source_bindings_p), source_types(source_types_p) {
	}

	//! One side over its read `rows`, whose columns are `columns` of `types` (the side's own bindings, which the
	//! caller re-points at the read): the same columns, then the SideColumn values, as the projection `index`.
	unique_ptr<LogicalOperator> Lay(unique_ptr<LogicalOperator> rows, const DirectPairSide &side, const Mass &of,
	                                const vector<ColumnBinding> &columns, const vector<LogicalType> &types,
	                                idx_t index) const {
		// ROW_NUMBER and RANK in the order of the classes: the first copy of a class is where the two agree, and only
		// it holds the class's mass.
		auto order_index = binder.GenerateTableIndex();
		auto ordered = DirectPairClassOrder(optimizer, side, false,
		                                    {ExpressionType::WINDOW_ROW_NUMBER, ExpressionType::WINDOW_RANK},
		                                    std::move(rows), order_index);
		auto number = calc.Col(LogicalType::BIGINT, ColumnBinding(order_index, 0));
		auto first = calc.Cmp(ExpressionType::COMPARE_EQUAL, number,
		                      calc.Col(LogicalType::BIGINT, ColumnBinding(order_index, 1)));
		auto mass = calc.Cast(calc.Of(*of.value), LogicalType::DOUBLE);
		// A mass negative within the tolerance ships nothing, as a mass of 0 (the solver's answer is as far off).
		auto shipped = calc.If(first, calc.Max({mass, calc.Num(0.0)}), calc.Num(0.0));
		// The class's interval [lo, hi): the masses before it and with it, in order of the row numbers, which are the
		// classes' order. The total and the flag are over the whole side.
		auto line_index = binder.GenerateTableIndex();
		auto line = make_uniq<LogicalWindow>(line_index);
		auto lo = DirectRunningSum(optimizer, calc, shipped, number, OrderType::ASCENDING, {});
		lo->end = WindowBoundary::EXPR_PRECEDING_ROWS;
		lo->end_expr = calc.Out(calc.Constant(Value::BIGINT(1)));
		line->expressions.push_back(std::move(lo));
		line->expressions.push_back(DirectRunningSum(optimizer, calc, shipped, number, OrderType::ASCENDING, {}));
		line->expressions.push_back(DirectWindowExtremum(optimizer, "sum", calc.Out(shipped)));
		auto bad = calc.Any({calc.Not(calc.Fn("isfinite", mass)), calc.Cmp(ExpressionType::COMPARE_LESSTHAN, mass,
		                                                                   calc.Num(-DECIDE_FEASIBILITY_TOLERANCE))});
		line->expressions.push_back(DirectWindowExtremum(optimizer, "bool_or", calc.Out(bad)));
		line->children.push_back(std::move(ordered));
		auto at = [&](idx_t i, const LogicalType &type) {
			return calc.Col(type, ColumnBinding(line_index, i));
		};
		DirectProjectionStage laid(index);
		laid.Forward(columns, types);
		laid.Add(first);
		// The first class starts the line, with no mass before it.
		laid.Add(calc.Coalesce({at(0, LogicalType::DOUBLE), calc.Num(0.0)}));
		laid.Add(at(1, LogicalType::DOUBLE));
		laid.Add(at(2, LogicalType::DOUBLE));
		laid.Add(at(3, LogicalType::BOOLEAN));
		return laid.Finish(std::move(line));
	}

	//! The substitute over the `pairs` of the two laid sides (Lay, with the projections `left` and `right`): the source
	//! columns, then the flow of each pair, the overlap of its two classes' intervals on its copies that ship, and the
	//! checks of the masses, which every pair carries.
	DirectSubstitute Assign(unique_ptr<LogicalOperator> pairs, idx_t left, idx_t right, idx_t left_width) const {
		DirectProjectionStage result(binder.GenerateTableIndex());
		for (idx_t i = 0; i < source_bindings.size(); i++) {
			auto on_left = i < left_width;
			result.Add(calc.Out(
			    calc.Col(source_types[i], ColumnBinding(on_left ? left : right, on_left ? i : i - left_width))));
		}
		auto right_width = source_bindings.size() - left_width;
		auto left_at = [&](SideColumn column, const LogicalType &type) {
			return calc.Col(type, ColumnBinding(left, left_width + column));
		};
		auto right_at = [&](SideColumn column, const LogicalType &type) {
			return calc.Col(type, ColumnBinding(right, right_width + column));
		};
		auto overlap = calc.Sub(calc.Min({left_at(HI, LogicalType::DOUBLE), right_at(HI, LogicalType::DOUBLE)}),
		                        calc.Max({left_at(LO, LogicalType::DOUBLE), right_at(LO, LogicalType::DOUBLE)}));
		auto ships = calc.And(left_at(FIRST, LogicalType::BOOLEAN), right_at(FIRST, LogicalType::BOOLEAN));
		result.Add(calc.If(ships, calc.Max({overlap, calc.Num(0.0)}), calc.Num(0.0)));
		// An infinite or negative mass, or totals that differ by more than the tolerance, is the solver's infeasible
		// error (a NaN mass has raised its bound error in the checks of the pairs). A total past a DOUBLE is a number
		// the plan computes.
		auto left_total = left_at(TOTAL, LogicalType::DOUBLE);
		auto right_total = right_at(TOTAL, LogicalType::DOUBLE);
		vector<unique_ptr<Expression>> checks;
		checks.push_back(DirectRaiseIf(
		    calc,
		    calc.Out(calc.Any({left_at(BAD_MASS, LogicalType::BOOLEAN), right_at(BAD_MASS, LogicalType::BOOLEAN)})),
		    DirectInfeasibleErrorPredicate(optimizer)));
		checks.push_back(DirectRaiseTooLarge(optimizer, left_total, condition.left.clause));
		checks.push_back(DirectRaiseTooLarge(optimizer, right_total, condition.right.clause));
		auto gap = calc.Fn("abs", calc.Sub(left_total, right_total));
		checks.push_back(DirectRaiseUnless(
		    calc,
		    calc.Out(calc.Cmp(ExpressionType::COMPARE_LESSTHANOREQUALTO, gap, calc.Num(DECIDE_FEASIBILITY_TOLERANCE))),
		    DirectInfeasibleErrorPredicate(optimizer)));
		result.Add(DirectAllHold(calc, std::move(checks)));

		DirectSubstitute substitute;
		substitute.prunable_decisions.push_back(1);
		for (idx_t i = 0; i < source_bindings.size() + 1; i++) {
			substitute.slot_map.push_back(i);
		}
		substitute.validated_columns.push_back(source_bindings.size() + 1);
		substitute.child = result.Finish(std::move(pairs));
		return substitute;
	}

private:
	const Condition &condition;
	Optimizer &optimizer;
	Binder &binder;
	ExpressionBuilder calc;
	//! The source's columns, the left side's first.
	const vector<ColumnBinding> &source_bindings;
	const vector<LogicalType> &source_types;
};

DirectSubstitute Rule::Apply(DirectSourceReader &reader, Optimizer &optimizer,
                             const DirectApplicabilityCondition &candidate) const {
	auto &condition = static_cast<const Condition &>(candidate);
	PlanBuilder plan(condition, optimizer, reader.SourceBindings(), reader.SourceTypes());
	return DirectBuildPairs(
	    reader, optimizer, condition.pairs,
	    [&](unique_ptr<LogicalOperator> rows, bool left, const vector<ColumnBinding> &columns,
	        const vector<LogicalType> &types, idx_t index) {
		    auto &side = left ? condition.pairs.left : condition.pairs.right;
		    return plan.Lay(std::move(rows), side, left ? condition.left : condition.right, columns, types, index);
	    },
	    [&](unique_ptr<LogicalOperator> pairs, idx_t left, idx_t right, idx_t left_width) {
		    return plan.Assign(std::move(pairs), left, right, left_width);
	    });
}

} // namespace direct_o2_monge_transportation

unique_ptr<DirectSolveRule> MakeO2MongeTransportationRule() {
	return make_uniq<direct_o2_monge_transportation::Rule>();
}

} // namespace duckdb
