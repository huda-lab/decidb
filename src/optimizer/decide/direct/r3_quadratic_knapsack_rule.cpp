#include "duckdb/optimizer/decide/direct/direct_rules.hpp"

#include <cmath>

#include "duckdb/optimizer/decide/direct/direct_bound_reader.hpp"
#include "duckdb/optimizer/decide/direct/direct_expression.hpp"
#include "duckdb/optimizer/decide/direct/direct_plan_fragments.hpp"
#include "duckdb/optimizer/decide/direct/direct_runtime_checks.hpp"
#include "duckdb/optimizer/decide/direct/direct_source_reader.hpp"
#include "duckdb/optimizer/optimizer.hpp"
#include "duckdb/planner/binder.hpp"
#include "duckdb/planner/decide/decide_source_provenance.hpp"
#include "duckdb/planner/expression/bound_window_expression.hpp"
#include "duckdb/planner/operator/logical_cross_product.hpp"
#include "duckdb/planner/operator/logical_dummy_scan.hpp"
#include "duckdb/planner/operator/logical_expression_get.hpp"
#include "duckdb/planner/operator/logical_window.hpp"

namespace duckdb {

//! Each rule keeps its helpers in its own named namespace: unity builds compile every rule file in one translation
//! unit, where two anonymous namespaces would merge and same-named helpers would collide.
namespace direct_r3_quadratic_knapsack {

constexpr const char *RULE_NAME = "R3_QUADRATIC_KNAPSACK";

//! What CheckCondition proved: one row-scoped REAL decision with its per-row box, one budget `L <= SUM(a*x) <= U`
//! (DirectReadBudget), and an objective that orients on every row as minimize `K*x^2 + b*x`, with one constant K > 0:
//! every row keeps its square, so no row is free inside the budget, and every row's answer is unique.
struct Condition final : DirectApplicabilityCondition {
	DirectBudget budget;
	//! The decision's box before any per-row bound, and the per-row clauses the plan evaluates.
	DirectDecisionBox box;
	vector<DirectBoundClause> clauses;
	vector<DirectQuadraticPart> parts;
	//! The objective as a message names it: a number computed from it past a DOUBLE names it.
	DecideClauseRef objective_written;
};

//! The square is on every row the objective reads: its part has no `when` (its own or the objective's), and no NULL
//! guard wraps its slope. The guard of a value that may be NULL in the square's part wraps every coefficient of the
//! term, the slope `w` of `k*(w*x + t)^2` among them (GuardCoefficients), so a guarded `w` is how a row without the
//! square shows here. Such a row has no curvature and its spend jumps at one price, which this class does not cover
//! (D3).
static bool SquareOnEveryRow(const DirectQuadraticPart &part) {
	if (part.kept) {
		return false;
	}
	for (auto &value : part.squares[0].inner.linear) {
		if (DecideIsGuarded(*value.expr)) {
			return false;
		}
	}
	return true;
}

//! The square's factor `k * w^2`, oriented as a minimization, is one positive constant (D4): its weight and its slope
//! fold to constants, so every row has the same curvature K.
static bool SquareIsConvex(ClientContext &context, const DirectQuadraticPart &part) {
	double weight, slope;
	if (!DirectFoldConstantSum(context, part.squares[0].weight, weight) ||
	    !DirectFoldConstantSum(context, part.squares[0].inner.linear, slope)) {
		return false;
	}
	double oriented = DirectOriented(part.linear, weight * (slope * slope));
	return std::isfinite(oriented) && oriented > 0.0;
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
		if (!DirectIsOneRowDecision(decide, DirectDomain::REAL) || !DirectReadClauses(context, decide, clauses) ||
		    !DirectReadObjective(context, decide, objective)) {
			return nullptr;
		}
		auto condition = make_uniq<Condition>();
		condition->source_reads = 2;
		condition->objective_written = objective.written;
		if (!DirectReadBudget(decide, context, clauses, condition->budget) ||
		    !ProveBox(decide, clauses, context, *condition) ||
		    !ProveObjective(decide, objective, context, *condition)) {
			return nullptr;
		}
		return std::move(condition);
	}

	string Summary() const override {
		return "min SUM(K*x^2 + b*x), l <= x <= u, L <= SUM(a*x) <= U";
	}

	DirectSubstitute Apply(DirectSourceReader &reader, Optimizer &optimizer,
	                       const DirectApplicabilityCondition &candidate) const override;

private:
	bool ProveBox(const LogicalDecide &decide, const vector<DirectClause> &clauses, ClientContext &context,
	              Condition &condition) const;
	bool ProveObjective(const LogicalDecide &decide, const DirectObjective &objective, ClientContext &context,
	                    Condition &condition) const;
};

//! The decision's box before any per-row bound, and the clauses the plan evaluates per row, from the shared reader.
bool Rule::ProveBox(const LogicalDecide &decide, const vector<DirectClause> &clauses, ClientContext &context,
                    Condition &condition) const {
	DirectBoundReading reading;
	if (!DirectReadBounds(decide, clauses, context, reading)) {
		return false;
	}
	condition.box = reading.boxes[0];
	condition.clauses = std::move(reading.clauses);
	return true;
}

//! `SUM` parts of linear terms, per-row constants and exactly one square, on every row and convex. The square is what
//! keeps R3 apart from R1, which reads linear terms alone.
bool Rule::ProveObjective(const LogicalDecide &decide, const DirectObjective &objective, ClientContext &context,
                          Condition &condition) const {
	bool has_square = false;
	for (auto &part : objective.parts) {
		DirectQuadraticPart read;
		if (!part.IsPlainSum() || !DirectReadQuadraticPart(decide, context, part, objective.written, read)) {
			return false;
		}
		if (!read.squares.empty()) {
			if (has_square || read.squares.size() > 1 || !SquareOnEveryRow(read) || !SquareIsConvex(context, read)) {
				return false;
			}
			has_square = true;
		}
		condition.parts.push_back(std::move(read));
	}
	return has_square;
}

//===--------------------------------------------------------------------===//
// Plan
//===--------------------------------------------------------------------===//

//! Builds the relational plan for one R3 problem whose condition holds, as group-then-join (DirectJoinClassAnswers)
//! over two reads of the source. For a budget price λ, a row's answer is `x(λ) = CLAMP(c - λ*r, lo, hi)`, with
//! `c = -b / (2K)` its own minimum and `r = a / (2K)`. The spend `S(λ) = SUM(a * x(λ))` is continuous, never increases,
//! and is affine between breakpoints: the prices where a row reaches an end of its box. The plan finds the price where
//! S meets the limit the unpriced answers break, and clamps every row there.
//!
//! The first read:
//!
//!   [W0]  whether a `per K:` clause has an instance (DirectAddInstanceFlag)
//!   scope the row's membership and group key (DirectProjectScope)
//!   P1    raw values: the clauses' bounds, the objective's parts, the budget weight a and each data limit
//!   P2    each clause's ends, the static floor, K and b, and the check on every raw value
//!   P3    the row's box
//!   P4    c, r, and the row's checks: values past a DOUBLE, an empty box, the precision warning
//!   P5    the row's breakpoints (the price where it leaves the end it holds at a low price, and where it reaches
//!         the other), the change each makes to S's intercept and slope, and the row's share of the group's totals
//!   E     each row as two events, one per breakpoint (the unpivot of two columns, as R1 unpivots its decisions)
//!   W     one window over the group: the running intercept and slope in order of the price, framed by RANGE so that
//!         events at one price see each other's changes, and the group's totals of the unpriced spend and of the
//!         piece before the first event
//!   Q     the target T (the limit the unpriced spend breaks), S at each event, and the event's price when S there is
//!         at least T
//!   H     a hash aggregate on the group key: the last event at or above T (its price, intercept and slope), the
//!         group's reachable spend, and whether every row's checks held
//!   C     the group's price, and the group's checks: infeasible limits, a spend past a DOUBLE
//!
//! The second read is [W0], the scope and P1-P4 again, joined with the group's row on the key, then
//!
//!   P6    the answer, and the column that keeps the class plan's checks live
//!
//! The window holds every row before it gives one, and each row's check stands below it; the aggregate holds every
//! event before the group's checks run, and the join builds on the classes before a row of the second read leaves.
class PlanBuilder {
public:
	PlanBuilder(const Condition &condition_p, Optimizer &optimizer_p, const vector<ColumnBinding> &source_bindings_p,
	            const vector<LogicalType> &source_types_p)
	    : condition(condition_p), optimizer(optimizer_p), binder(optimizer_p.binder), calc(optimizer_p.context),
	      source_bindings(source_bindings_p), source_types(source_types_p) {
		D_ASSERT(source_bindings.size() == source_types.size());
	}

	//! The class plan over the first read `rows`: the group key's columns, then the group's price and whether its
	//! checks held, one row per group.
	unique_ptr<LogicalOperator> BuildClasses(unique_ptr<LogicalOperator> rows) const {
		auto values = RowStages(std::move(rows));
		auto events = Events(std::move(values));
		auto window = Window(std::move(events));
		auto targets = Targets(std::move(window));
		return GroupPrice(Aggregate(std::move(targets)));
	}

	//! The substitute over the second read `rows`: its source columns, then each row's answer, and the column that
	//! keeps the class plan's checks live (P6).
	DirectSubstitute JoinAnswers(unique_ptr<LogicalOperator> rows, unique_ptr<LogicalOperator> classes) const {
		auto values = RowStages(std::move(rows));
		auto &carried = values.carried;
		auto joined =
		    DirectJoinClassAnswers(binder, std::move(values.plan), carried.keys, carried.key, std::move(classes));
		D_ASSERT(joined.answers.size() == 2);
		// A row in no group has no price, and its r is 0.
		auto price = calc.Coalesce({Double(joined.answers[0]), calc.Num(0.0)});
		auto unclamped = calc.Sub(Double(values.c), calc.Mul(price, Double(values.r)));
		auto answer = calc.Max({Double(values.lo), calc.Min({Double(values.hi), unclamped})});

		DirectProjectionStage p6(binder.GenerateTableIndex());
		for (idx_t i = 0; i < source_bindings.size(); i++) {
			p6.Add(calc.Out(calc.Col(source_types[i], carried.source[i])));
		}
		// Adding 0.0 turns -0.0 into 0.0.
		p6.Add(calc.Out(calc.Add(answer, calc.Num(0.0))));
		p6.Add(calc.Out(Boolean(joined.answers[1])));

		DirectSubstitute substitute;
		substitute.prunable_decisions.push_back(1);
		for (idx_t i = 0; i < source_bindings.size() + 1; i++) {
			substitute.slot_map.push_back(i);
		}
		substitute.validated_columns.push_back(source_bindings.size() + 1);
		// The rows are probed against the class plan and held by nothing.
		substitute.pipelined = true;
		substitute.child = p6.Finish(std::move(joined.plan));
		return substitute;
	}

private:
	//! Columns of P4, the row's values.
	struct RowValues {
		unique_ptr<LogicalOperator> plan;
		DirectCarried carried;
		vector<ColumnBinding> limits;
		ColumnBinding lo, hi, a, c, r, valid;
	};
	//! Columns of E, one row per event.
	struct EventColumns {
		unique_ptr<LogicalOperator> plan;
		vector<ColumnBinding> keys;
		vector<ColumnBinding> limits;
		ColumnBinding price, intercept, slope, spend, highest, lowest, start_intercept, start_slope, valid;
	};
	//! Columns of W: E's, then the window's.
	struct WindowColumns {
		EventColumns events;
		ColumnBinding run_intercept, run_slope, spend, start_intercept, start_slope;
		vector<ColumnBinding> limits;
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

	const Condition &condition;
	Optimizer &optimizer;
	Binder &binder;
	ExpressionBuilder calc;
	vector<ColumnBinding> source_bindings;
	vector<LogicalType> source_types;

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
		return condition.budget.scope.Scoped();
	}

	//! The scope of a read of the source: [W0] and the scope projection, which both reads take.
	DirectScopeState ScopeOf(unique_ptr<LogicalOperator> rows) const {
		auto &scope = condition.budget.scope;
		unique_ptr<Expression> instance;
		if (scope.gated) {
			ColumnBinding flag;
			rows = DirectAddInstanceFlag(optimizer, std::move(rows), scope.when.get(), scope.classes, scope.keys, flag);
			instance = calc.Out(calc.Col(LogicalType::BOOLEAN, flag));
		}
		return DirectProjectScope(binder, std::move(rows), Scoped(), scope.when.get(), scope.keys, {},
		                          std::move(instance));
	}

	//! A copy of a proved expression read over a projection that carries the source first; `index` is INVALID_INDEX
	//! when the source's own columns are still in reach.
	unique_ptr<Expression> Over(const Expression &expr, idx_t index) const {
		return index == DConstants::INVALID_INDEX ? expr.Copy() : DirectOverProjection(expr, source_bindings, index);
	}

	//! The limit on one side: the constant one and, per group, the data limits on that side (one value in each group;
	//! a NULL skips its instance, which LEAST and GREATEST read as no limit).
	ExprPtr LimitOf(bool upper, const vector<ColumnBinding> &limits) const {
		vector<ExprPtr> sides {calc.Num(upper ? condition.budget.upper : condition.budget.lower)};
		for (idx_t j = 0; j < limits.size(); j++) {
			auto comparison = condition.budget.data_limits[j].comparison;
			if (upper ? DecideIsUpperBound(comparison) : DecideIsLowerBound(comparison)) {
				sides.push_back(Double(limits[j]));
			}
		}
		return upper ? calc.Min(sides) : calc.Max(sides);
	}

	//===------------------------------------------------------------------===//
	// P1-P4: the row's values
	//===------------------------------------------------------------------===//

	//! The scope, then P1-P4, over one read: every raw value on the rows that read it (a row a `when` drops reads
	//! nothing), each clause's ends, K and b, the box, and the row's c and r with their checks.
	RowValues RowStages(unique_ptr<LogicalOperator> rows) const {
		auto state = ScopeOf(std::move(rows));
		auto state_index = state.state_index;
		auto from_scope = DirectCarriedOf(state, source_bindings.size());
		auto over_state = [&](const Expression &value) {
			return Over(value, state_index);
		};
		auto eligible = Scoped() ? Boolean(from_scope.eligible) : nullptr;
		vector<unique_ptr<Expression>> checks;

		// P1: raw values.
		DirectProjectionStage p1(binder.GenerateTableIndex());
		auto carried1 = p1.Forward(from_scope, source_types, Scoped());
		auto clauses =
		    DirectLayoutBoundClauses(optimizer, calc, p1, condition.clauses, source_bindings, over_state, checks);
		vector<DirectQuadraticColumns> parts;
		for (auto &part : condition.parts) {
			parts.push_back(
			    DirectLayoutQuadraticPart(optimizer, calc, p1, part, 1, source_bindings, over_state, checks));
		}
		// The weight is read on the rows the budget covers; a row outside it has the weight 0.
		auto weights = DirectValuesOn(condition.budget.weights, 0);
		auto weight =
		    p1.Add(calc.Out(DecideOnKeptRows(calc, eligible, calc.Wrap(DirectSumOf(optimizer, weights, over_state)))));
		if (auto check = DirectCheckNumber(optimizer, weight, condition.budget.weights.names[0], weights)) {
			checks.push_back(std::move(check));
		}
		vector<ColumnBinding> limits1;
		for (auto &limit : condition.budget.data_limits) {
			auto value = calc.Cast(calc.Wrap(over_state(*limit.value)), LogicalType::DOUBLE);
			limits1.push_back(p1.Add(calc.Out(DecideOnKeptRows(calc, eligible, value))));
		}
		auto plan = p1.Finish(std::move(state.plan));

		// P2: each clause's ends, the static floor, K, b and a, and the check on every raw value.
		DirectProjectionStage p2(binder.GenerateTableIndex());
		auto carried2 = p2.Forward(carried1, source_types, Scoped());
		auto limits2 = p2.Forward(limits1, vector<LogicalType>(limits1.size(), LogicalType::DOUBLE));
		vector<ColumnBinding> clause_lowers, clause_uppers, lowering_whens;
		for (idx_t j = 0; j < condition.clauses.size(); j++) {
			ExprPtr lower, upper;
			DirectClauseBounds(calc, clauses[j], lower, upper);
			clause_lowers.push_back(p2.Add(calc.Out(lower)));
			clause_uppers.push_back(p2.Add(calc.Out(upper)));
			if (condition.clauses[j].lifts_floor) {
				D_ASSERT(clauses[j].has_when);
				lowering_whens.push_back(clauses[j].when);
			}
		}
		auto floor = DirectStaticFloor(calc, condition.box.lower, lowering_whens);
		auto floor_column = lowering_whens.empty() ? floor : Double(p2.Add(calc.Out(floor)));
		auto sum = DirectFoldQuadratic(optimizer, calc, condition.parts, parts, 0);
		if (sum.linear) {
			checks.push_back(DirectRaiseTooLarge(optimizer, sum.linear, condition.objective_written));
		}
		auto k = p2.Add(calc.Out(sum.a));
		auto b = p2.Add(calc.Out(sum.b));
		// A NULL weight skips its instance: the row adds nothing to the budget.
		auto a = p2.Add(calc.Out(calc.Coalesce({Double(weight), calc.Num(0.0)})));
		auto valid2 = p2.Add(DirectAllHold(calc, std::move(checks)));
		plan = p2.Finish(std::move(plan));

		// P3: the row's box.
		DirectProjectionStage p3(binder.GenerateTableIndex());
		auto carried3 = p3.Forward(carried2, source_types, Scoped());
		auto limits3 = p3.Forward(limits2, vector<LogicalType>(limits2.size(), LogicalType::DOUBLE));
		ExprPtr lower, upper;
		DirectRowBox(calc, floor_column, condition.box.upper, clause_lowers, clause_uppers, lower, upper);
		auto lo3 = p3.Add(calc.Out(lower));
		auto hi3 = p3.Add(calc.Out(upper));
		auto k3 = p3.Add(calc.Out(Double(k)));
		auto b3 = p3.Add(calc.Out(Double(b)));
		auto a3 = p3.Add(calc.Out(Double(a)));
		auto valid3 = p3.Add(calc.Out(Boolean(valid2)));
		plan = p3.Finish(std::move(plan));

		// P4: c and r, and the row's checks.
		RowValues result;
		DirectProjectionStage p4(binder.GenerateTableIndex());
		result.carried = p4.Forward(carried3, source_types, Scoped());
		result.limits = p4.Forward(limits3, vector<LogicalType>(limits3.size(), LogicalType::DOUBLE));
		auto turning = DirectTurningPoint(calc, Double(k3), Double(b3), false);
		// The half is taken before the division, as DirectTurningPoint takes it: 2*K can pass a DOUBLE where K does
		// not.
		auto r = calc.Div(calc.Mul(calc.Num(0.5), Double(a3)), Double(k3));
		result.lo = p4.Add(calc.Out(Double(lo3)));
		result.hi = p4.Add(calc.Out(Double(hi3)));
		result.a = p4.Add(calc.Out(Double(a3)));
		result.c = p4.Add(calc.Out(turning.target));
		result.r = p4.Add(calc.Out(r));
		vector<unique_ptr<Expression>> row_checks;
		row_checks.push_back(calc.Out(Boolean(valid3)));
		row_checks.push_back(DirectRaiseTooLarge(optimizer, Double(b3), condition.objective_written));
		row_checks.push_back(DirectRaiseTooLarge(optimizer, turning.target, condition.objective_written));
		row_checks.push_back(DirectRaiseTooLarge(optimizer, r, condition.budget.written));
		row_checks.push_back(DirectRaiseIf(calc, calc.Out(DirectBoxIsEmpty(calc, Double(lo3), Double(hi3))),
		                                   DirectInfeasibleErrorPredicate(optimizer)));
		row_checks.push_back(DirectWarnIf(calc, calc.Out(turning.loses_precision)));
		// A weight whose r falls below the normal range moves its row by less than it should, or not at all.
		auto weighted = calc.Cmp(ExpressionType::COMPARE_NOTEQUAL, Double(a3), calc.Num(0.0));
		row_checks.push_back(DirectWarnIf(calc, calc.Out(calc.And(weighted, DirectBelowNormalRange(calc, r)))));
		result.valid = p4.Add(DirectAllHold(calc, std::move(row_checks)));
		result.plan = p4.Finish(std::move(plan));
		return result;
	}

	//===------------------------------------------------------------------===//
	// P5 and E: the row's breakpoints, as two events
	//===------------------------------------------------------------------===//

	//! P5 gives each row its two breakpoints and E unpivots them into two events. As the price falls toward -infinity a
	//! row holds the end `left` (its upper end when r > 0, its lower one when r < 0), and toward +infinity the other
	//! end `right`. It leaves `left` at the price (c - left) / r and reaches `right` at (c - right) / r; between the
	//! two its spend is `a*c - λ*a*r`. An infinite end has no breakpoint: the row is free from the start (its intercept
	//! and slope are in the piece before the first event) or to the end. A row with r = 0 (outside the budget, a weight
	//! of 0, or one too small to move it) spends `a*x(0)` at every price and has no event. Each event carries the
	//! change it makes to S's intercept and slope; the first event of the row also carries the row's share of the
	//! group's totals: the spend at price 0, the most and least the row can spend, and its part of the piece before the
	//! first event. The second carries 0 there, so a sum over events is a sum over rows.
	EventColumns Events(RowValues values) const {
		auto zero = calc.Num(0.0);
		auto a = Double(values.a);
		auto c = Double(values.c);
		auto r = Double(values.r);
		auto lo = Double(values.lo);
		auto hi = Double(values.hi);
		auto moves = calc.Cmp(ExpressionType::COMPARE_NOTEQUAL, r, zero);
		auto rising = calc.Cmp(ExpressionType::COMPARE_GREATERTHAN, r, zero);
		auto left = calc.If(rising, hi, lo);
		auto right = calc.If(rising, lo, hi);
		auto unpriced = calc.Max({lo, calc.Min({hi, c})});
		auto finite = [&](const ExprPtr &end) {
			return calc.And(moves, calc.Fn("isfinite", end));
		};
		auto breakpoint = [&](const ExprPtr &end) {
			return calc.If(finite(end), calc.Div(calc.Sub(c, end), r), NullDouble());
		};
		// a * end for a row that moves; a row that does not spends a * x(0) throughout (0 * an infinite end is no
		// number).
		auto spend_at = [&](const ExprPtr &end) {
			return calc.If(moves, calc.Mul(a, end), calc.Mul(a, unpriced));
		};
		auto ar = calc.Mul(a, r);

		DirectProjectionStage p5(binder.GenerateTableIndex());
		vector<ColumnBinding> keys5;
		for (idx_t i = 0; i < values.carried.keys.size(); i++) {
			keys5.push_back(p5.Add(calc.Out(calc.Col(values.carried.key.types[i], values.carried.keys[i]))));
		}
		auto limits5 = p5.Forward(values.limits, vector<LogicalType>(values.limits.size(), LogicalType::DOUBLE));
		auto leave = p5.Add(calc.Out(breakpoint(left)));
		auto reach = p5.Add(calc.Out(breakpoint(right)));
		// An end with no breakpoint changes no piece: its change is 0, which keeps every running sum a number.
		auto at = [&](const ExprPtr &end, ExprPtr change) {
			return calc.If(finite(end), std::move(change), zero);
		};
		auto leave_intercept = p5.Add(calc.Out(at(left, calc.Mul(a, calc.Sub(c, left)))));
		auto reach_intercept = p5.Add(calc.Out(at(right, calc.Mul(a, calc.Sub(right, c)))));
		auto leave_slope = p5.Add(calc.Out(at(left, calc.Neg(ar))));
		auto reach_slope = p5.Add(calc.Out(at(right, ar)));
		auto spend = p5.Add(calc.Out(calc.Mul(a, unpriced)));
		auto highest = p5.Add(calc.Out(spend_at(left)));
		auto lowest = p5.Add(calc.Out(spend_at(right)));
		auto free_from_start = calc.And(moves, calc.Not(calc.Fn("isfinite", left)));
		auto start_intercept = p5.Add(calc.Out(calc.If(free_from_start, calc.Mul(a, c), spend_at(left))));
		auto start_slope = p5.Add(calc.Out(calc.If(free_from_start, calc.Neg(ar), zero)));
		auto valid = p5.Add(calc.Out(Boolean(values.valid)));
		auto rows = p5.Finish(std::move(values.plan));

		// E: the row crossed with the two event numbers; event 0 is the leave, event 1 the reach.
		vector<vector<unique_ptr<Expression>>> numbers;
		for (int64_t n = 0; n < 2; n++) {
			vector<unique_ptr<Expression>> row;
			row.push_back(calc.Out(calc.Constant(Value::BIGINT(n))));
			numbers.push_back(std::move(row));
		}
		auto numbers_index = binder.GenerateTableIndex();
		auto numbers_get = make_uniq<LogicalExpressionGet>(numbers_index, vector<LogicalType> {LogicalType::BIGINT},
		                                                   std::move(numbers));
		numbers_get->children.push_back(make_uniq<LogicalDummyScan>(binder.GenerateTableIndex()));
		auto crossed = LogicalCrossProduct::Create(std::move(rows), std::move(numbers_get));
		auto first =
		    calc.Cmp(ExpressionType::COMPARE_EQUAL, calc.Col(LogicalType::BIGINT, ColumnBinding(numbers_index, 0)),
		             calc.Constant(Value::BIGINT(0)));
		auto on_first = [&](ColumnBinding value) {
			return calc.If(first, Double(value), zero);
		};

		EventColumns events;
		DirectProjectionStage e(binder.GenerateTableIndex());
		for (idx_t i = 0; i < keys5.size(); i++) {
			events.keys.push_back(e.Add(calc.Out(calc.Col(values.carried.key.types[i], keys5[i]))));
		}
		events.limits = e.Forward(limits5, vector<LogicalType>(limits5.size(), LogicalType::DOUBLE));
		events.price = e.Add(calc.Out(calc.If(first, Double(leave), Double(reach))));
		events.intercept = e.Add(calc.Out(calc.If(first, Double(leave_intercept), Double(reach_intercept))));
		events.slope = e.Add(calc.Out(calc.If(first, Double(leave_slope), Double(reach_slope))));
		events.spend = e.Add(calc.Out(on_first(spend)));
		events.highest = e.Add(calc.Out(on_first(highest)));
		events.lowest = e.Add(calc.Out(on_first(lowest)));
		events.start_intercept = e.Add(calc.Out(on_first(start_intercept)));
		events.start_slope = e.Add(calc.Out(on_first(start_slope)));
		events.valid = e.Add(calc.Out(Boolean(valid)));
		events.plan = e.Finish(std::move(crossed));
		return events;
	}

	//===------------------------------------------------------------------===//
	// W: the running intercept and slope, and the group's totals
	//===------------------------------------------------------------------===//

	//! One window over each group. The running sums are framed by RANGE: events at one price are peers, and each sees
	//! the changes of all of them, so every event at a price carries the piece after that price. A price with no
	//! breakpoint is NULL, sorted last, and changes no piece before it. The group's totals take the whole partition.
	WindowColumns Window(EventColumns events) const {
		vector<ExprPtr> partitions;
		for (idx_t i = 0; i < events.keys.size(); i++) {
			partitions.push_back(calc.Col(GroupKeyType(i), events.keys[i]));
		}
		auto window_index = binder.GenerateTableIndex();
		auto window = make_uniq<LogicalWindow>(window_index);
		auto running = [&](ColumnBinding value) {
			auto sum = DirectRunningSum(optimizer, calc, Double(value), Double(events.price), OrderType::ASCENDING,
			                            partitions);
			sum->end = WindowBoundary::CURRENT_ROW_RANGE;
			return sum;
		};
		auto total = [&](const char *name, ColumnBinding value) {
			auto aggregate = DirectWindowExtremum(optimizer, name, calc.Out(Double(value)));
			for (auto &partition : partitions) {
				aggregate->partitions.push_back(calc.Out(partition));
			}
			return aggregate;
		};
		WindowColumns result;
		idx_t next = 0;
		auto add = [&](unique_ptr<BoundWindowExpression> expression) {
			window->expressions.push_back(std::move(expression));
			return ColumnBinding(window_index, next++);
		};
		result.run_intercept = add(running(events.intercept));
		result.run_slope = add(running(events.slope));
		result.spend = add(total("sum", events.spend));
		result.start_intercept = add(total("sum", events.start_intercept));
		result.start_slope = add(total("sum", events.start_slope));
		// A data limit has one value in each group (NULL on the rows outside the budget): the group's is the tightest.
		for (idx_t j = 0; j < events.limits.size(); j++) {
			auto upper = DecideIsUpperBound(condition.budget.data_limits[j].comparison);
			result.limits.push_back(add(total(upper ? "min" : "max", events.limits[j])));
		}
		window->children.push_back(std::move(events.plan));
		events.plan = std::move(window);
		result.events = std::move(events);
		return result;
	}

	//! The type of the group key's column `i`.
	LogicalType GroupKeyType(idx_t i) const {
		return ClassKey().types[i];
	}
	DirectClassKey ClassKey() const {
		auto &scope = condition.budget.scope;
		return DirectClassKeyOf(scope.keys, scope.when != nullptr || scope.gated);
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
		auto lower = LimitOf(false, window.limits);
		auto upper = LimitOf(true, window.limits);
		auto spend = Double(window.spend);
		auto target = calc.If(calc.Cmp(ExpressionType::COMPARE_GREATERTHAN, spend, upper), upper,
		                      calc.If(calc.Cmp(ExpressionType::COMPARE_LESSTHAN, spend, lower), lower, NullDouble()));
		auto price = Double(events.price);
		auto intercept = calc.Add(Double(window.start_intercept), Double(window.run_intercept));
		auto slope = calc.Add(Double(window.start_slope), Double(window.run_slope));
		auto at_event = calc.Add(intercept, calc.Mul(slope, price));
		auto reached = calc.Cmp(ExpressionType::COMPARE_GREATERTHANOREQUALTO, at_event, target);

		TargetColumns result;
		DirectProjectionStage q(binder.GenerateTableIndex());
		for (idx_t i = 0; i < events.keys.size(); i++) {
			result.keys.push_back(q.Add(calc.Out(calc.Col(GroupKeyType(i), events.keys[i]))));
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
		result.highest = q.Add(calc.Out(Double(events.highest)));
		result.lowest = q.Add(calc.Out(Double(events.lowest)));
		result.start_intercept = q.Add(calc.Out(Double(window.start_intercept)));
		result.start_slope = q.Add(calc.Out(Double(window.start_slope)));
		result.valid = q.Add(calc.Out(Boolean(events.valid)));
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
			result.keys.push_back(stage.Group(calc.Out(calc.Col(GroupKeyType(i), targets.keys[i]))));
		}
		auto any = [&](ColumnBinding value) {
			return stage.Add(DirectHashAggregate(optimizer, calc, "any_value", Double(value)));
		};
		result.rows = stage.Add(DirectHashAggregate(optimizer, calc, "count_star", nullptr));
		result.valid = stage.Add(DirectHashAggregate(optimizer, calc, "bool_and", Boolean(targets.valid)));
		result.highest = stage.Add(DirectHashAggregate(optimizer, calc, "sum", Double(targets.highest)));
		result.lowest = stage.Add(DirectHashAggregate(optimizer, calc, "sum", Double(targets.lowest)));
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
			key_columns.push_back(calc.Col(GroupKeyType(key_columns.size()), key));
		}
		auto present = Scoped() ? DirectClassPresent(calc, ClassKey(), key_columns) : calc.Bool(true);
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
		vector<unique_ptr<Expression>> checks;
		// A group of no row holds no check.
		checks.push_back(calc.Out(calc.Coalesce({Boolean(group.valid), calc.Bool(true)})));
		checks.push_back(DirectRaiseTooLarge(optimizer, Double(group.spend), condition.budget.written));
		checks.push_back(DirectWarnIf(calc, calc.Out(calc.And(divides, DirectBelowNormalRange(calc, slope)))));
		checks.push_back(DirectRaiseIf(calc, calc.Out(calc.And(calc.And(present, has_rows), infeasible)),
		                               DirectInfeasibleErrorPredicate(optimizer)));
		c.Add(DirectAllHold(calc, std::move(checks)));
		return c.Finish(std::move(group.plan));
	}
};

DirectSubstitute Rule::Apply(DirectSourceReader &reader, Optimizer &optimizer,
                             const DirectApplicabilityCondition &candidate) const {
	auto &condition = static_cast<const Condition &>(candidate);
	PlanBuilder plan_builder(condition, optimizer, reader.SourceBindings(), reader.SourceTypes());
	auto classes = DirectBuildOverRead(reader, reader.ReadSource(), [&](unique_ptr<LogicalOperator> rows) {
		return plan_builder.BuildClasses(std::move(rows));
	});
	return DirectBuildOverOneRead(reader, [&](unique_ptr<LogicalOperator> rows) {
		return plan_builder.JoinAnswers(std::move(rows), std::move(classes));
	});
}

} // namespace direct_r3_quadratic_knapsack

unique_ptr<DirectSolveRule> MakeR3QuadraticKnapsackRule() {
	return make_uniq<direct_r3_quadratic_knapsack::Rule>();
}

} // namespace duckdb
