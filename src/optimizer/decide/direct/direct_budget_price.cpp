#include "duckdb/optimizer/decide/direct/direct_budget_price.hpp"

#include "duckdb/optimizer/decide/direct/direct_expression.hpp"
#include "duckdb/optimizer/decide/direct/direct_runtime_checks.hpp"
#include "duckdb/optimizer/decide/direct/direct_source_reader.hpp"
#include "duckdb/optimizer/optimizer.hpp"
#include "duckdb/planner/binder.hpp"
#include "duckdb/planner/decide/decide_source_provenance.hpp"
#include "duckdb/planner/expression/bound_window_expression.hpp"
#include "duckdb/planner/operator/logical_aggregate.hpp"
#include "duckdb/planner/operator/logical_window.hpp"

namespace duckdb {

bool DirectReadPricedObjective(const LogicalDecide &decide, const DirectObjective &objective, ClientContext &context,
                               DirectPricedProblem &problem) {
	vector<bool> has_square(decide.bound.variables.size(), false);
	for (auto &part : objective.parts) {
		DirectQuadraticPart read;
		if (!part.IsPlainSum() || !DirectReadQuadraticPart(decide, context, part, objective.written, read)) {
			return false;
		}
		for (auto &square : read.squares) {
			auto decision = square.inner.decision;
			if (has_square[decision] || DirectSquareOnSomeRows(read, square) ||
			    !DirectSquareIsConvex(context, read, square)) {
				return false;
			}
			has_square[decision] = true;
		}
		problem.parts.push_back(std::move(read));
	}
	return std::find(has_square.begin(), has_square.end(), false) == has_square.end();
}

//===--------------------------------------------------------------------===//
// Plan
//===--------------------------------------------------------------------===//

//! A named namespace, as the rules keep: unity builds compile every file of the folder in one translation unit.
namespace direct_budget_price {

//! Builds the relational plan for one priced budget, as group-then-join (DirectJoinClassAnswers)
//! over three reads of the source. An item is one decision on one row. For a budget price λ, an item's answer is
//! `x(λ) = CLAMP(c - λ*r, lo, hi)`, with `c = -b / (2K)` its own minimum and `r = a / (2K)`. The spend
//! `S(λ) = SUM(a * x(λ))` over the items is continuous, never increases, and is affine between breakpoints: the prices
//! where an item reaches an end of its box. The plan finds the price where S meets the limit the unpriced answers
//! break, and clamps every item there.
//!
//! Every read starts with the same row stages:
//!
//!   [W0]  whether a `per K:` clause has an instance (DirectAddInstanceFlag)
//!   scope the row's membership and group key (DirectProjectScope)
//!   P1    raw values: the clauses' bounds, the objective's parts, each decision's budget weight a, each data limit
//!   P2    each clause's ends, each decision's K, b and a, and the check on every raw value
//!   P3    each item's box
//!   P4    each item's c and r, and the row's checks: values past a DOUBLE, an empty box, the precision warnings
//!
//! The first read sums the group's totals, as the hand plan sums them apart from its window:
//!
//!   S     the row's share of the group's totals: the spend at price 0, the most and least it can spend, and its part
//!         of the piece before the first event, summed over its items, and whether its checks held
//!   A     a hash aggregate on the group key: the totals, the tightest of each data limit, and whether every row's
//!         checks held
//!
//! The second read finds the price:
//!
//!   P5    each item's breakpoints (the price where it leaves the end it holds at a low price, and where it reaches
//!         the other), and the change each makes to S's intercept and slope
//!   E     each row as two events per item, one per breakpoint (an unpivot, as R1 unpivots its decisions)
//!   W     one window over the group: the running intercept and slope in order of the price, framed by RANGE so that
//!         events at one price see each other's changes; then the group's totals (A), joined on the key
//!   Q     the target T (the limit the unpriced spend breaks), S at each event, and the event's price when S there is
//!         at least T
//!   H     a hash aggregate on the group key: the last event at or above T (its price, intercept and slope)
//!   C     the group's price, and the group's checks: infeasible limits, a spend past a DOUBLE
//!
//! The third read is [W0], the scope and P1-P4 again, joined with the group's row on the key, then
//!
//!   P6    each decision's answer, and the column that keeps the class plan's checks live
//!
//! The window holds only the running sums, which share one sort: a total beside them in the window (`SUM(...) OVER
//! (PARTITION BY ...)`) kept an unscoped budget's window on one thread. The aggregate A holds every row before
//! its totals join an event, so every row's check runs before the group's; H holds every event before the group's
//! checks run, and the join builds on the classes before a row of the third read leaves.
class PlanBuilder {
public:
	PlanBuilder(const DirectPricedProblem &problem_p, Optimizer &optimizer_p,
	            const vector<ColumnBinding> &source_bindings_p, const vector<LogicalType> &source_types_p)
	    : problem(problem_p), optimizer(optimizer_p), binder(optimizer_p.binder), calc(optimizer_p.context),
	      source_bindings(source_bindings_p), source_types(source_types_p) {
		D_ASSERT(source_bindings.size() == source_types.size());
		auto &scope = problem.budget.scope;
		if (scope.Scoped()) {
			class_key = DirectClassKeyOf(scope.keys, scope.when != nullptr || scope.gated);
		}
	}

	//! The group's totals over the first read `rows` (S, A).
	unique_ptr<LogicalOperator> BuildTotals(unique_ptr<LogicalOperator> rows) const {
		return Totals(RowStages(std::move(rows)));
	}

	//! The class plan over the second read `rows`, with the group's totals (BuildTotals): the group key's columns,
	//! then the group's price and whether its checks held, one row per group.
	unique_ptr<LogicalOperator> BuildClasses(unique_ptr<LogicalOperator> rows,
	                                         unique_ptr<LogicalOperator> totals) const {
		auto window = Window(Events(RowStages(std::move(rows))), std::move(totals));
		auto targets = Targets(std::move(window));
		return GroupPrice(Aggregate(std::move(targets)));
	}

	//! The third read `rows`, joined with the class plan: its source columns, then each decision's answer, and the
	//! column that keeps the class plan's checks live (P6).
	DirectPricedRows PriceRows(unique_ptr<LogicalOperator> rows, unique_ptr<LogicalOperator> classes) const {
		auto values = RowStages(std::move(rows));
		auto &carried = values.carried;
		auto joined =
		    DirectJoinClassAnswers(binder, std::move(values.plan), carried.keys, carried.key, std::move(classes));
		D_ASSERT(joined.answers.size() == (problem.whole ? 3 : 2));
		// A row in no group has no price, and its r is 0.
		auto price = calc.Coalesce({Double(joined.answers[0]), calc.Num(0.0)});

		DirectPricedRows result;
		DirectProjectionStage p6(binder.GenerateTableIndex());
		for (idx_t i = 0; i < source_bindings.size(); i++) {
			result.source.push_back(p6.Add(calc.Out(calc.Col(source_types[i], carried.source[i]))));
		}
		vector<ExprPtr> next_costs;
		for (auto &item : values.items) {
			auto c = Double(item.c);
			auto lo = Double(item.lo);
			auto hi = Double(item.hi);
			auto answer = calc.Max({lo, calc.Min({hi, calc.Sub(c, calc.Mul(price, Double(item.r)))})});
			if (problem.whole) {
				// An item the price does not move (r = 0: outside every budget, or a weight too small to move it)
				// takes its whole minimum. Every other item takes its floor at the price; the box's ends are whole, so
				// the floor stays in the box. Its next unit costs `K*(2*floor + 1) + b = 2*K*(floor - c) + K`, so with
				// one K on every item `floor - c` orders the items by it; an item at its upper end has none.
				auto moves = calc.Cmp(ExpressionType::COMPARE_NOTEQUAL, Double(item.r), calc.Num(0.0));
				answer = calc.If(moves, calc.Fn("floor", answer), Unpriced(c, lo, hi));
				auto below_top = calc.Cmp(ExpressionType::COMPARE_LESSTHAN, answer, hi);
				next_costs.push_back(calc.If(below_top, calc.Sub(answer, c), NullDouble()));
			}
			// Adding 0.0 turns -0.0 into 0.0.
			result.answers.push_back(p6.Add(calc.Out(calc.Add(answer, calc.Num(0.0)))));
		}
		result.valid = p6.Add(calc.Out(Boolean(joined.answers.back())));
		if (problem.whole) {
			for (idx_t i = 0; i < carried.keys.size(); i++) {
				result.keys.push_back(p6.Add(calc.Out(calc.Col(KeyType(i), carried.keys[i]))));
				result.key_types.push_back(KeyType(i));
			}
			result.target = p6.Add(calc.Out(Double(joined.answers[1])));
			for (auto &cost : next_costs) {
				result.next_costs.push_back(p6.Add(calc.Out(cost)));
			}
		}
		result.plan = p6.Finish(std::move(joined.plan));
		return result;
	}

private:
	//! Columns of P4 for one item, a decision on the row.
	struct Item {
		ColumnBinding lo, hi, a, c, r;
	};
	//! Columns of P4, the row's values: one item per decision.
	struct RowValues {
		unique_ptr<LogicalOperator> plan;
		DirectCarried carried;
		vector<ColumnBinding> limits;
		vector<Item> items;
		ColumnBinding valid;
	};
	//! Columns of E, one row per event.
	struct EventColumns {
		unique_ptr<LogicalOperator> plan;
		vector<ColumnBinding> keys;
		ColumnBinding price, intercept, slope;
	};
	//! The group's totals (A) as W's join gives them to each event: whether every row's checks held, the spend at
	//! price 0, the most and least the group can spend, the piece before the first event, and each data limit.
	struct GroupTotals {
		ColumnBinding valid, spend, highest, lowest, start_intercept, start_slope;
		vector<ColumnBinding> limits;
	};
	//! Columns of W: E's, the window's, then the group's totals.
	struct WindowColumns {
		EventColumns events;
		ColumnBinding run_intercept, run_slope;
		GroupTotals totals;
	};
	//! Columns of Q.
	struct TargetColumns {
		unique_ptr<LogicalOperator> plan;
		vector<ColumnBinding> keys;
		ColumnBinding price, reached, intercept, slope, spend, target, lower, upper, highest, lowest, start_intercept,
		    start_slope, valid;
	};
	//! Columns of H, after the key.
	struct GroupColumns {
		unique_ptr<LogicalOperator> plan;
		vector<ColumnBinding> keys;
		ColumnBinding rows, valid, highest, lowest, spend, target, lower, upper, start_intercept, start_slope, price,
		    intercept, slope, first;
	};

	const DirectPricedProblem &problem;
	Optimizer &optimizer;
	Binder &binder;
	ExpressionBuilder calc;
	vector<ColumnBinding> source_bindings;
	vector<LogicalType> source_types;
	//! The group key (DirectClassKeyOf); empty when the budget is unscoped.
	DirectClassKey class_key;

	//! The type of the group key's column `i`.
	LogicalType KeyType(idx_t i) const {
		return class_key.types[i];
	}

	ExprPtr Double(ColumnBinding binding) const {
		return calc.Col(LogicalType::DOUBLE, binding);
	}
	ExprPtr Boolean(ColumnBinding binding) const {
		return calc.Col(LogicalType::BOOLEAN, binding);
	}
	ExprPtr NullDouble() const {
		return calc.Constant(Value(LogicalType::DOUBLE));
	}
	bool Scoped() const {
		return problem.budget.scope.Scoped();
	}
	//! An item's answer with no price: its minimum `c` clamped to its box, and for a whole item its whole minimum,
	//! every unit that costs less than 0, `CEIL(c - 1/2)`.
	ExprPtr Unpriced(const ExprPtr &c, const ExprPtr &lo, const ExprPtr &hi) const {
		auto own = problem.whole ? calc.Fn("ceil", calc.Sub(c, calc.Num(0.5))) : c;
		return calc.Max({lo, calc.Min({hi, own})});
	}

	//! The scope of a read of the source: [W0] and the scope projection, which both reads take.
	DirectScopeState ScopeOf(unique_ptr<LogicalOperator> rows) const {
		auto &scope = problem.budget.scope;
		auto instance =
		    DirectGateInstance(optimizer, calc, rows, scope.gated, scope.when.get(), scope.classes, scope.keys);
		return DirectProjectScope(binder, std::move(rows), Scoped(), scope.when.get(), scope.keys, {},
		                          std::move(instance));
	}

	//! A copy of a proved expression read over a projection that carries the source first; `index` is INVALID_INDEX
	//! when the source's own columns are still in reach.
	unique_ptr<Expression> Over(const Expression &expr, idx_t index) const {
		return index == DConstants::INVALID_INDEX ? expr.Copy() : DirectOverProjection(expr, source_bindings, index);
	}

	//===------------------------------------------------------------------===//
	// P1-P4: the row's values
	//===------------------------------------------------------------------===//

	idx_t DecisionCount() const {
		return problem.bounds.boxes.size();
	}

	//! The scope, then P1-P4, over one read: every raw value on the rows that read it (a row a `when` drops reads
	//! nothing), each clause's ends, and for each decision K and b, the box, and its c and r with their checks.
	RowValues RowStages(unique_ptr<LogicalOperator> rows) const {
		auto state = ScopeOf(std::move(rows));
		auto state_index = state.state_index;
		auto from_scope = DirectCarriedOf(state, source_bindings.size());
		auto over_state = [&](const Expression &value) {
			return Over(value, state_index);
		};
		auto eligible = Scoped() ? Boolean(from_scope.eligible) : nullptr;
		auto decisions = DecisionCount();
		vector<unique_ptr<Expression>> checks;

		// P1: raw values.
		DirectProjectionStage p1(binder.GenerateTableIndex());
		auto carried1 = p1.Forward(from_scope, source_types, Scoped());
		auto clauses =
		    DirectLayoutBoundClauses(optimizer, calc, p1, problem.bounds.clauses, source_bindings, over_state, checks);
		vector<DirectQuadraticColumns> parts;
		for (auto &part : problem.parts) {
			parts.push_back(
			    DirectLayoutQuadraticPart(optimizer, calc, p1, part, decisions, source_bindings, over_state, checks));
		}
		// Each decision's weight is read on the rows the budget covers; a row outside it, and a decision the budget
		// does not name, has the weight 0.
		vector<ColumnBinding> weights;
		for (idx_t d = 0; d < decisions; d++) {
			auto values = DirectValuesOn(problem.budget.weights, d);
			if (values.empty()) {
				weights.push_back(p1.Add(calc.Out(calc.Num(0.0))));
				continue;
			}
			weights.push_back(p1.Add(
			    calc.Out(DecideOnKeptRows(calc, eligible, calc.Wrap(DirectSumOf(optimizer, values, over_state))))));
			if (auto check = DirectCheckNumber(optimizer, weights[d], problem.budget.weights.names[d], values)) {
				checks.push_back(std::move(check));
			}
		}
		auto limits1 = DirectLayoutDataLimits(calc, p1, problem.budget, eligible, over_state);
		auto plan = p1.Finish(std::move(state.plan));

		// P2: each clause's ends, each decision's static floor, K, b and a, and the check on every raw value.
		DirectProjectionStage p2(binder.GenerateTableIndex());
		auto carried2 = p2.Forward(carried1, source_types, Scoped());
		auto limits2 = p2.Forward(limits1, vector<LogicalType>(limits1.size(), LogicalType::DOUBLE));
		vector<ColumnBinding> clause_lowers, clause_uppers;
		for (idx_t j = 0; j < problem.bounds.clauses.size(); j++) {
			ExprPtr lower, upper;
			DirectClauseBounds(calc, clauses[j], lower, upper);
			clause_lowers.push_back(p2.Add(calc.Out(lower)));
			clause_uppers.push_back(p2.Add(calc.Out(upper)));
		}
		vector<ColumnBinding> k2, b2, a2;
		vector<ExprPtr> floors;
		for (idx_t d = 0; d < decisions; d++) {
			// The static floor reads the right side of each clause that lowers it, a column of P1.
			auto floor = DirectDecisionFloor(calc, problem.bounds.clauses, clauses, d, problem.bounds.boxes[d].lower);
			floors.push_back(floor->GetExpressionClass() == ExpressionClass::BOUND_CONSTANT
			                     ? floor
			                     : Double(p2.Add(calc.Out(floor))));
			auto sum = DirectFoldQuadratic(optimizer, calc, problem.parts, parts, d);
			if (sum.linear) {
				checks.push_back(DirectRaiseTooLarge(optimizer, sum.linear, problem.objective_written));
			}
			k2.push_back(p2.Add(calc.Out(sum.a)));
			b2.push_back(p2.Add(calc.Out(sum.b)));
			// A NULL weight skips its instance: the item adds nothing to the budget.
			a2.push_back(p2.Add(calc.Out(calc.Coalesce({Double(weights[d]), calc.Num(0.0)}))));
		}
		auto valid2 = p2.Add(DirectAllHold(calc, std::move(checks)));
		plan = p2.Finish(std::move(plan));

		// P3: each decision's box, from the clauses that name it.
		DirectProjectionStage p3(binder.GenerateTableIndex());
		auto carried3 = p3.Forward(carried2, source_types, Scoped());
		auto limits3 = p3.Forward(limits2, vector<LogicalType>(limits2.size(), LogicalType::DOUBLE));
		vector<ColumnBinding> lo3, hi3, k3, b3, a3;
		for (idx_t d = 0; d < decisions; d++) {
			ExprPtr lower, upper;
			DirectDecisionRowBox(calc, problem.bounds.clauses, clause_lowers, clause_uppers, d, floors[d],
			                     problem.bounds.boxes[d].upper, lower, upper);
			lo3.push_back(p3.Add(calc.Out(lower)));
			hi3.push_back(p3.Add(calc.Out(upper)));
			k3.push_back(p3.Add(calc.Out(Double(k2[d]))));
			b3.push_back(p3.Add(calc.Out(Double(b2[d]))));
			a3.push_back(p3.Add(calc.Out(Double(a2[d]))));
		}
		auto valid3 = p3.Add(calc.Out(Boolean(valid2)));
		plan = p3.Finish(std::move(plan));

		// P4: each decision's c and r, and the row's checks.
		RowValues result;
		DirectProjectionStage p4(binder.GenerateTableIndex());
		result.carried = p4.Forward(carried3, source_types, Scoped());
		result.limits = p4.Forward(limits3, vector<LogicalType>(limits3.size(), LogicalType::DOUBLE));
		vector<unique_ptr<Expression>> row_checks;
		row_checks.push_back(calc.Out(Boolean(valid3)));
		for (idx_t d = 0; d < decisions; d++) {
			auto turning = DirectTurningPoint(calc, Double(k3[d]), Double(b3[d]), false);
			// The half is taken before the division, as DirectTurningPoint takes it: 2*K can pass a DOUBLE where K does
			// not.
			auto r = calc.Div(calc.Mul(calc.Num(0.5), Double(a3[d])), Double(k3[d]));
			Item item;
			item.lo = p4.Add(calc.Out(Double(lo3[d])));
			item.hi = p4.Add(calc.Out(Double(hi3[d])));
			item.a = p4.Add(calc.Out(Double(a3[d])));
			item.c = p4.Add(calc.Out(turning.target));
			item.r = p4.Add(calc.Out(r));
			result.items.push_back(item);
			row_checks.push_back(DirectRaiseTooLarge(optimizer, Double(b3[d]), problem.objective_written));
			row_checks.push_back(DirectRaiseTooLarge(optimizer, turning.target, problem.objective_written));
			row_checks.push_back(DirectRaiseTooLarge(optimizer, r, problem.budget.written));
			row_checks.push_back(DirectRaiseIf(calc, calc.Out(DirectBoxIsEmpty(calc, Double(lo3[d]), Double(hi3[d]))),
			                                   DirectInfeasibleErrorPredicate(optimizer)));
			row_checks.push_back(DirectWarnIf(calc, calc.Out(turning.loses_precision)));
			// A weight whose r falls below the normal range moves its item by less than it should, or not at all.
			auto weighted = calc.Cmp(ExpressionType::COMPARE_NOTEQUAL, Double(a3[d]), calc.Num(0.0));
			row_checks.push_back(DirectWarnIf(calc, calc.Out(calc.And(weighted, DirectBelowNormalRange(calc, r)))));
		}
		result.valid = p4.Add(DirectAllHold(calc, std::move(row_checks)));
		result.plan = p4.Finish(std::move(plan));
		return result;
	}

	//===------------------------------------------------------------------===//
	// S and A: the group's totals
	//===------------------------------------------------------------------===//

	//! S gives each row its share of the group's totals, summed over its items, and A sums them over the group, with
	//! the group key first, as DirectJoinClassAnswers reads a class plan. As the price falls toward -infinity an item
	//! holds the end `left` (its upper end when r > 0, its lower one when r < 0), and toward +infinity the other end
	//! `right`. An item with r = 0 (outside the budget, a weight of 0, or one too small to move it) spends `a*x(0)` at
	//! every price. An item free from the start (an infinite `left`) spends `a*c - λ*a*r` before the first event.
	unique_ptr<LogicalOperator> Totals(RowValues values) const {
		auto zero = calc.Num(0.0);
		DirectProjectionStage stage(binder.GenerateTableIndex());
		vector<ColumnBinding> keys;
		for (idx_t i = 0; i < values.carried.keys.size(); i++) {
			keys.push_back(stage.Add(calc.Out(calc.Col(KeyType(i), values.carried.keys[i]))));
		}
		auto limits = stage.Forward(values.limits, vector<LogicalType>(values.limits.size(), LogicalType::DOUBLE));
		vector<ExprPtr> spends, highests, lowests, start_intercepts, start_slopes;
		for (auto &item : values.items) {
			auto a = Double(item.a);
			auto c = Double(item.c);
			auto r = Double(item.r);
			auto moves = calc.Cmp(ExpressionType::COMPARE_NOTEQUAL, r, zero);
			auto rising = calc.Cmp(ExpressionType::COMPARE_GREATERTHAN, r, zero);
			auto left = calc.If(rising, Double(item.hi), Double(item.lo));
			auto right = calc.If(rising, Double(item.lo), Double(item.hi));
			auto unpriced = Unpriced(c, Double(item.lo), Double(item.hi));
			// a * end for an item that moves; one that does not spends a * x(0) throughout (0 * an infinite end is no
			// number).
			auto spend_at = [&](const ExprPtr &end) {
				return calc.If(moves, calc.Mul(a, end), calc.Mul(a, unpriced));
			};
			auto free_from_start = calc.And(moves, calc.Not(calc.Fn("isfinite", left)));
			spends.push_back(calc.Mul(a, unpriced));
			highests.push_back(spend_at(left));
			lowests.push_back(spend_at(right));
			start_intercepts.push_back(calc.If(free_from_start, calc.Mul(a, c), spend_at(left)));
			start_slopes.push_back(calc.If(free_from_start, calc.Neg(calc.Mul(a, r)), zero));
		}
		auto row_total = [&](vector<ExprPtr> &terms) {
			auto sum = terms[0];
			for (idx_t d = 1; d < terms.size(); d++) {
				sum = calc.Add(sum, terms[d]);
			}
			return stage.Add(calc.Out(sum));
		};
		vector<ColumnBinding> shares {row_total(spends), row_total(highests), row_total(lowests),
		                              row_total(start_intercepts), row_total(start_slopes)};
		auto valid = stage.Add(calc.Out(Boolean(values.valid)));
		auto rows = stage.Finish(std::move(values.plan));

		// A: a data limit has one value in each group (NULL on the rows outside the budget): the group's is the
		// tightest.
		DirectAggregateStage aggregate(binder);
		vector<ColumnBinding> group_keys;
		for (idx_t i = 0; i < keys.size(); i++) {
			group_keys.push_back(aggregate.Group(calc.Out(calc.Col(KeyType(i), keys[i]))));
		}
		auto group_valid = aggregate.Add(DirectHashAggregate(optimizer, calc, "bool_and", Boolean(valid)));
		vector<ColumnBinding> sums;
		for (auto &share : shares) {
			sums.push_back(aggregate.Add(DirectHashAggregate(optimizer, calc, "sum", Double(share))));
		}
		for (idx_t j = 0; j < limits.size(); j++) {
			auto upper = DecideIsUpperBound(problem.budget.data_limits[j].comparison);
			sums.push_back(
			    aggregate.Add(DirectHashAggregate(optimizer, calc, upper ? "min" : "max", Double(limits[j]))));
		}
		auto groups = aggregate.Finish(std::move(rows));

		DirectProjectionStage keyed(binder.GenerateTableIndex());
		for (idx_t i = 0; i < group_keys.size(); i++) {
			keyed.Add(calc.Out(calc.Col(KeyType(i), group_keys[i])));
		}
		keyed.Add(calc.Out(Boolean(group_valid)));
		for (auto &sum : sums) {
			keyed.Add(calc.Out(Double(sum)));
		}
		return keyed.Finish(std::move(groups));
	}

	//===------------------------------------------------------------------===//
	// P5 and E: the items' breakpoints, as events
	//===------------------------------------------------------------------===//

	//! P5 gives each item its two breakpoints and E unpivots them into two events per item, event 2*d being item d's
	//! leave and 2*d + 1 its reach. An item leaves the end `left` it holds at a low price (Totals) at the price
	//! (c - left) / r and reaches `right` at (c - right) / r; between the two its spend is `a*c - λ*a*r`. An infinite
	//! end has no breakpoint: the item is free from the start (its part is in the piece before the first event) or to
	//! the end. An item with r = 0 has no event. Each event carries the change it makes to S's intercept and slope.
	EventColumns Events(RowValues values) const {
		auto zero = calc.Num(0.0);
		DirectProjectionStage p5(binder.GenerateTableIndex());
		vector<ColumnBinding> keys5;
		for (idx_t i = 0; i < values.carried.keys.size(); i++) {
			keys5.push_back(p5.Add(calc.Out(calc.Col(KeyType(i), values.carried.keys[i]))));
		}
		vector<ExprPtr> prices, intercepts, slopes;
		for (auto &item : values.items) {
			auto a = Double(item.a);
			auto c = Double(item.c);
			auto r = Double(item.r);
			auto moves = calc.Cmp(ExpressionType::COMPARE_NOTEQUAL, r, zero);
			auto rising = calc.Cmp(ExpressionType::COMPARE_GREATERTHAN, r, zero);
			auto left = calc.If(rising, Double(item.hi), Double(item.lo));
			auto right = calc.If(rising, Double(item.lo), Double(item.hi));
			auto finite = [&](const ExprPtr &end) {
				return calc.And(moves, calc.Fn("isfinite", end));
			};
			auto breakpoint = [&](const ExprPtr &end) {
				return calc.If(finite(end), calc.Div(calc.Sub(c, end), r), NullDouble());
			};
			// An end with no breakpoint changes no piece: its change is 0, which keeps every running sum a number.
			auto at = [&](const ExprPtr &end, ExprPtr change) {
				return calc.If(finite(end), std::move(change), zero);
			};
			auto ar = calc.Mul(a, r);
			auto add = [&](vector<ExprPtr> &columns, ExprPtr value) {
				columns.push_back(Double(p5.Add(calc.Out(value))));
			};
			add(prices, breakpoint(left));
			add(prices, breakpoint(right));
			add(intercepts, at(left, calc.Mul(a, calc.Sub(c, left))));
			add(intercepts, at(right, calc.Mul(a, calc.Sub(right, c))));
			add(slopes, at(left, calc.Neg(ar)));
			add(slopes, at(right, ar));
		}
		auto rows = p5.Finish(std::move(values.plan));

		// E: the row crossed with its event numbers.
		auto crossed = DirectCrossWithNumbers(binder, calc, std::move(rows), prices.size());
		EventColumns events;
		DirectProjectionStage e(binder.GenerateTableIndex());
		for (idx_t i = 0; i < keys5.size(); i++) {
			events.keys.push_back(e.Add(calc.Out(calc.Col(KeyType(i), keys5[i]))));
		}
		events.price = e.Add(calc.Out(DirectPick(calc, crossed.number, prices)));
		events.intercept = e.Add(calc.Out(DirectPick(calc, crossed.number, intercepts)));
		events.slope = e.Add(calc.Out(DirectPick(calc, crossed.number, slopes)));
		events.plan = e.Finish(std::move(crossed.plan));
		return events;
	}

	//===------------------------------------------------------------------===//
	// W: the running intercept and slope, and the group's totals
	//===------------------------------------------------------------------===//

	//! One window over each group. The running sums are framed by RANGE: events at one price are peers, and each sees
	//! the changes of all of them, so every event at a price carries the piece after that price. A price with no
	//! breakpoint is NULL, sorted last, and changes no piece before it. The group's totals (`totals`, A) then join
	//! each event on the key; an event in no group gets none.
	WindowColumns Window(EventColumns events, unique_ptr<LogicalOperator> totals) const {
		vector<ExprPtr> partitions;
		for (idx_t i = 0; i < events.keys.size(); i++) {
			partitions.push_back(calc.Col(KeyType(i), events.keys[i]));
		}
		auto window_index = binder.GenerateTableIndex();
		auto window = make_uniq<LogicalWindow>(window_index);
		auto running = [&](ColumnBinding value) {
			auto sum = DirectRunningSum(optimizer, calc, Double(value), Double(events.price), OrderType::ASCENDING,
			                            partitions);
			sum->end = WindowBoundary::CURRENT_ROW_RANGE;
			return sum;
		};
		window->expressions.push_back(running(events.intercept));
		window->expressions.push_back(running(events.slope));
		window->children.push_back(std::move(events.plan));

		WindowColumns result;
		result.run_intercept = ColumnBinding(window_index, 0);
		result.run_slope = ColumnBinding(window_index, 1);
		auto joined = DirectJoinClassAnswers(binder, std::move(window), events.keys, class_key, std::move(totals));
		auto &columns = joined.answers;
		D_ASSERT(columns.size() == 6 + problem.budget.data_limits.size());
		auto &group = result.totals;
		group.valid = columns[0];
		group.spend = columns[1];
		group.highest = columns[2];
		group.lowest = columns[3];
		group.start_intercept = columns[4];
		group.start_slope = columns[5];
		group.limits.assign(columns.begin() + 6, columns.end());
		events.plan = std::move(joined.plan);
		result.events = std::move(events);
		return result;
	}

	//===------------------------------------------------------------------===//
	// Q: the target, and S at each event
	//===------------------------------------------------------------------===//

	//! T is the limit the spend at price 0 breaks: U when it spends more, L when it spends less, and none (NULL) when
	//! it is inside, where the price is 0. At an event the piece after its price is `intercept + slope * λ`, and S
	//! there is that piece at the event's own price (S is continuous). The event's price is kept when S there is at
	//! least T: the last such price starts the piece that holds T.
	TargetColumns Targets(WindowColumns window) const {
		auto &events = window.events;
		auto &group = window.totals;
		vector<ExprPtr> limits;
		for (auto &limit : group.limits) {
			limits.push_back(Double(limit));
		}
		auto lower = DirectBudgetLimit(calc, problem.budget, false, limits, problem.whole);
		auto upper = DirectBudgetLimit(calc, problem.budget, true, limits, problem.whole);
		auto spend = Double(group.spend);
		auto target = calc.If(calc.Cmp(ExpressionType::COMPARE_GREATERTHAN, spend, upper), upper,
		                      calc.If(calc.Cmp(ExpressionType::COMPARE_LESSTHAN, spend, lower), lower, NullDouble()));
		auto price = Double(events.price);
		auto intercept = calc.Add(Double(group.start_intercept), Double(window.run_intercept));
		auto slope = calc.Add(Double(group.start_slope), Double(window.run_slope));
		auto at_event = calc.Add(intercept, calc.Mul(slope, price));
		auto reached = calc.Cmp(ExpressionType::COMPARE_GREATERTHANOREQUALTO, at_event, target);

		TargetColumns result;
		DirectProjectionStage q(binder.GenerateTableIndex());
		for (idx_t i = 0; i < events.keys.size(); i++) {
			result.keys.push_back(q.Add(calc.Out(calc.Col(KeyType(i), events.keys[i]))));
		}
		result.price = q.Add(calc.Out(price));
		// NULL where the event has no price or no target.
		result.reached = q.Add(calc.Out(calc.If(reached, price, NullDouble())));
		result.intercept = q.Add(calc.Out(intercept));
		result.slope = q.Add(calc.Out(slope));
		result.spend = q.Add(calc.Out(spend));
		result.target = q.Add(calc.Out(target));
		result.lower = q.Add(calc.Out(lower));
		result.upper = q.Add(calc.Out(upper));
		result.highest = q.Add(calc.Out(Double(group.highest)));
		result.lowest = q.Add(calc.Out(Double(group.lowest)));
		result.start_intercept = q.Add(calc.Out(Double(group.start_intercept)));
		result.start_slope = q.Add(calc.Out(Double(group.start_slope)));
		result.valid = q.Add(calc.Out(Boolean(group.valid)));
		result.plan = q.Finish(std::move(events.plan));
		return result;
	}

	//===------------------------------------------------------------------===//
	// H and C: the group's price and checks
	//===------------------------------------------------------------------===//

	//! H: one row per group. The piece that holds T starts at the last event whose S is at least T: its price, and its
	//! intercept and slope, which every event at that price shares (RANGE frame), so `arg_max` returns one value.
	GroupColumns Aggregate(TargetColumns targets) const {
		DirectAggregateStage stage(binder);
		GroupColumns result;
		for (idx_t i = 0; i < targets.keys.size(); i++) {
			result.keys.push_back(stage.Group(calc.Out(calc.Col(KeyType(i), targets.keys[i]))));
		}
		auto any = [&](ColumnBinding value) {
			return stage.Add(DirectHashAggregate(optimizer, calc, "any_value", Double(value)));
		};
		result.rows = stage.Add(DirectHashAggregate(optimizer, calc, "count_star", nullptr));
		result.valid = stage.Add(DirectHashAggregate(optimizer, calc, "any_value", Boolean(targets.valid)));
		result.highest = any(targets.highest);
		result.lowest = any(targets.lowest);
		result.spend = any(targets.spend);
		result.target = any(targets.target);
		result.lower = any(targets.lower);
		result.upper = any(targets.upper);
		result.start_intercept = any(targets.start_intercept);
		result.start_slope = any(targets.start_slope);
		auto reached = Double(targets.reached);
		result.price = stage.Add(DirectHashAggregate(optimizer, calc, "max", reached));
		result.intercept =
		    stage.Add(DirectHashAggregate(optimizer, calc, "arg_max", Double(targets.intercept), reached));
		result.slope = stage.Add(DirectHashAggregate(optimizer, calc, "arg_max", Double(targets.slope), reached));
		result.first = stage.Add(DirectHashAggregate(optimizer, calc, "min", Double(targets.price)));
		result.plan = stage.Finish(std::move(targets.plan));
		return result;
	}

	//! C: the group's price λ and its checks. With no target the price is 0. Otherwise S(λ) = T on the piece that
	//! holds T: from its start event `(T - intercept) / slope`, or the start price itself on a flat piece (S is T
	//! there). When no event reaches T, T lies in the piece before the first event, which slopes only when a row is
	//! free from the start; a flat one cannot reach T, which the reach check raises for. The limits are infeasible
	//! when they cross, or when the group cannot spend enough or little enough.
	unique_ptr<LogicalOperator> GroupPrice(GroupColumns group) const {
		auto zero = calc.Num(0.0);
		auto target = Double(group.target);
		auto lower = Double(group.lower);
		auto upper = Double(group.upper);
		auto solve = [&](const ExprPtr &intercept, const ExprPtr &slope, const ExprPtr &flat) {
			return calc.If(calc.Cmp(ExpressionType::COMPARE_LESSTHAN, slope, zero),
			               calc.Div(calc.Sub(target, intercept), slope), flat);
		};
		auto from_start =
		    solve(Double(group.start_intercept), Double(group.start_slope), calc.Coalesce({Double(group.first), zero}));
		auto from_event = solve(Double(group.intercept), Double(group.slope), Double(group.price));
		auto before_first = calc.IsNull(Double(group.price));
		auto price = calc.If(calc.IsNull(target), zero, calc.If(before_first, from_start, from_event));
		// The division by the slope of the piece that holds T: one below the normal range has lost precision.
		auto slope = calc.If(before_first, Double(group.start_slope), Double(group.slope));
		auto divides = calc.And(calc.Not(calc.IsNull(target)), calc.Cmp(ExpressionType::COMPARE_LESSTHAN, slope, zero));

		vector<ExprPtr> key_columns;
		for (auto &key : group.keys) {
			key_columns.push_back(calc.Col(KeyType(key_columns.size()), key));
		}
		auto present = Scoped() ? DirectClassPresent(calc, class_key, key_columns) : calc.Bool(true);
		auto has_rows = calc.Cmp(ExpressionType::COMPARE_GREATERTHAN, calc.Col(LogicalType::BIGINT, group.rows),
		                         calc.Constant(Value::BIGINT(0)));
		auto infeasible = calc.Any({calc.Cmp(ExpressionType::COMPARE_GREATERTHAN, lower, upper),
		                            calc.Cmp(ExpressionType::COMPARE_LESSTHAN, upper, Double(group.lowest)),
		                            calc.Cmp(ExpressionType::COMPARE_GREATERTHAN, lower, Double(group.highest))});

		DirectProjectionStage c(binder.GenerateTableIndex());
		for (idx_t i = 0; i < group.keys.size(); i++) {
			c.Add(calc.Out(key_columns[i]));
		}
		c.Add(calc.Out(price));
		if (problem.whole) {
			// The units the group's items take: the limit the unpriced spend breaks, or that spend itself.
			c.Add(calc.Out(calc.Coalesce({target, Double(group.spend)})));
		}
		vector<unique_ptr<Expression>> checks;
		// A group of no row holds no check.
		checks.push_back(calc.Out(calc.Coalesce({Boolean(group.valid), calc.Bool(true)})));
		checks.push_back(DirectRaiseTooLarge(optimizer, Double(group.spend), problem.budget.written));
		checks.push_back(DirectWarnIf(calc, calc.Out(calc.And(divides, DirectBelowNormalRange(calc, slope)))));
		checks.push_back(DirectRaiseIf(calc, calc.Out(calc.And(calc.And(present, has_rows), infeasible)),
		                               DirectInfeasibleErrorPredicate(optimizer)));
		c.Add(DirectAllHold(calc, std::move(checks)));
		return c.Finish(std::move(group.plan));
	}
};

} // namespace direct_budget_price

unique_ptr<LogicalOperator> DirectPriceTotals(const DirectPricedProblem &problem, Optimizer &optimizer,
                                              const vector<ColumnBinding> &source_bindings,
                                              const vector<LogicalType> &source_types,
                                              unique_ptr<LogicalOperator> rows) {
	direct_budget_price::PlanBuilder builder(problem, optimizer, source_bindings, source_types);
	return builder.BuildTotals(std::move(rows));
}

unique_ptr<LogicalOperator> DirectPriceClasses(const DirectPricedProblem &problem, Optimizer &optimizer,
                                               const vector<ColumnBinding> &source_bindings,
                                               const vector<LogicalType> &source_types,
                                               unique_ptr<LogicalOperator> rows, unique_ptr<LogicalOperator> totals) {
	direct_budget_price::PlanBuilder builder(problem, optimizer, source_bindings, source_types);
	return builder.BuildClasses(std::move(rows), std::move(totals));
}

DirectPricedRows DirectPriceRows(const DirectPricedProblem &problem, Optimizer &optimizer,
                                 const vector<ColumnBinding> &source_bindings, const vector<LogicalType> &source_types,
                                 unique_ptr<LogicalOperator> rows, unique_ptr<LogicalOperator> classes) {
	direct_budget_price::PlanBuilder builder(problem, optimizer, source_bindings, source_types);
	return builder.PriceRows(std::move(rows), std::move(classes));
}

} // namespace duckdb
