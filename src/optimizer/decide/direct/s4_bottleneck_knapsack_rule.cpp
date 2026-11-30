#include "duckdb/optimizer/decide/direct/direct_rules.hpp"

#include <algorithm>

#include "duckdb/optimizer/decide/direct/direct_bound_reader.hpp"
#include "duckdb/optimizer/decide/direct/direct_expression.hpp"
#include "duckdb/optimizer/decide/direct/direct_plan_fragments.hpp"
#include "duckdb/optimizer/decide/direct/direct_runtime_checks.hpp"
#include "duckdb/optimizer/decide/direct/direct_source_reader.hpp"
#include "duckdb/optimizer/optimizer.hpp"
#include "duckdb/planner/binder.hpp"
#include "duckdb/planner/decide/decide_term_split.hpp"
#include "duckdb/planner/expression/bound_window_expression.hpp"
#include "duckdb/planner/operator/decide/logical_decide.hpp"
#include "duckdb/planner/operator/logical_window.hpp"

namespace duckdb {

//! Each rule keeps its helpers in its own named namespace: unity builds compile every rule file in one translation
//! unit, where two anonymous namespaces would merge and same-named helpers would collide.
namespace direct_s4_bottleneck_knapsack {

constexpr const char *RULE_NAME = "S4_BOTTLENECK_KNAPSACK";

//! What CheckCondition proved: one row-scoped BOOL decision with no clause of its own, a count `SUM(x) = k` with `k` a
//! constant, one budget `SUM(w*x) <= B` with weights of any sign, both over every row or both per group of one `by`
//! key, and the objective `MAXIMIZE MAX(r*x)` with `r` a value of the row.
struct Condition final : DirectApplicabilityCondition {
	//! The count `k`, a whole number of rows; 0 when `impossible`.
	idx_t k = 0;
	//! The count holds for no number of rows: `k` is below 0 or not whole. Every group is then infeasible.
	bool impossible = false;
	//! The budget's weight terms, all on the one decision; its weight on a row is `sum(sign * coefficient)`.
	DirectLinearPart budget;
	//! The budget's limit B: a constant, or a value of the data with one value in each group (DirectReadLimit).
	DirectLimit limit;
	//! The groups the count and the budget share: none, or the groups of one `by` key. A row with a NULL in a NO_GROUP
	//! element of the key is in no group: no count and no budget reads it.
	DirectSharedScope scope;
	//! The MAX's terms, all on the one decision, whose coefficients add up to the row's reward `r`; and the rows the
	//! MAX reads (its `when`, and the test that the data is not NULL), null for every row.
	DirectLinearPart objective;
	unique_ptr<Expression> read;
};

class Rule final : public DirectSolveRule {
public:
	const char *Name() const override {
		return RULE_NAME;
	}

	unique_ptr<DirectApplicabilityCondition> CheckCondition(const LogicalDecide &decide,
	                                                        ClientContext &context) const override {
		auto condition = make_uniq<Condition>();
		vector<DirectClause> clauses;
		DirectObjective objective;
		const DirectClause *count = nullptr;
		const DirectClause *budget = nullptr;
		if (!DirectIsOneRowDecision(decide, DirectDomain::BOOL) || !DirectReadClauses(context, decide, clauses) ||
		    !DirectReadObjective(context, decide, objective) || !SplitClauses(context, clauses, count, budget) ||
		    !ProveScope(decide, *count, *budget, *condition) || !ProveCount(decide, context, *count, *condition) ||
		    !ProveBudget(decide, context, *budget, *condition) ||
		    !ProveObjective(decide, objective, context, *condition)) {
			return nullptr;
		}
		return std::move(condition);
	}

	string Summary() const override {
		return "max MAX(r*x), SUM(x) = k, SUM(w*x) <= B";
	}

	DirectSubstitute Apply(DirectSourceReader &reader, Optimizer &optimizer,
	                       const DirectApplicabilityCondition &candidate) const override;

private:
	bool SplitClauses(ClientContext &context, const vector<DirectClause> &clauses, const DirectClause *&count,
	                  const DirectClause *&budget) const;
	bool ProveScope(const LogicalDecide &decide, const DirectClause &count, const DirectClause &budget,
	                Condition &condition) const;
	bool ProveCount(const LogicalDecide &decide, ClientContext &context, const DirectClause &count,
	                Condition &condition) const;
	bool ProveBudget(const LogicalDecide &decide, ClientContext &context, const DirectClause &budget,
	                 Condition &condition) const;
	bool ProveObjective(const LogicalDecide &decide, const DirectObjective &objective, ClientContext &context,
	                    Condition &condition) const;
};

//! The constraints are two plain SUMs: one counts the selected rows (DirectReadCountBody), the other is the budget.
//! A clause on one row's decision (a fixed item), a third clause, two counts and no count are declines.
bool Rule::SplitClauses(ClientContext &context, const vector<DirectClause> &clauses, const DirectClause *&count,
                        const DirectClause *&budget) const {
	if (clauses.size() != 2) {
		return false;
	}
	for (auto &clause : clauses) {
		auto sum = clause.Aggregate() ? clause.PlainSum() : nullptr;
		if (!sum) {
			return false;
		}
		bool negated;
		auto &slot = DirectReadCountBody(context, sum->terms, negated) ? count : budget;
		if (slot) {
			return false;
		}
		slot = &clause;
	}
	return true;
}

//! The count and the budget cover the same rows in the same groups: every row, or the groups of one `by` key. A `when`
//! or a `per K:` class gives them a smaller scope, which stays with the solver.
bool Rule::ProveScope(const LogicalDecide &decide, const DirectClause &count, const DirectClause &budget,
                      Condition &condition) const {
	auto &scope = condition.scope;
	return DirectProveSharedScope(decide, {&count, &budget}, scope) && !scope.when && !scope.per && !scope.gated;
}

//! `SUM(x) = k` (or `SUM(-x) = -k`) with a constant `k`. A `k` below 0 or not whole holds for no count of rows, and
//! makes every group infeasible; a `k` past 2^53, which a DOUBLE cannot count exactly, is a decline.
bool Rule::ProveCount(const LogicalDecide &decide, ClientContext &context, const DirectClause &count,
                      Condition &condition) const {
	bool negated;
	DirectCountLimit limit;
	if (count.Comparison() != ExpressionType::COMPARE_EQUAL ||
	    !DirectReadCountBody(context, count.PlainSum()->terms, negated) ||
	    !DirectReadCountLimit(decide, context, count, negated, limit) || !limit.limit.constant) {
		return false;
	}
	idx_t lower, upper;
	bool below = false, above = false;
	if (!DirectInclusiveRows(limit.limit.number, limit.comparison, false, lower, below) ||
	    !DirectInclusiveRows(limit.limit.number, limit.comparison, true, upper, above)) {
		return false;
	}
	condition.impossible = below || above || lower != upper;
	condition.k = condition.impossible ? 0 : upper;
	return true;
}

//! `SUM(w*x) <= B`: linear terms on the decision with a limit the shared reader reads. A body of constants only must
//! have them all finite, and must not count the rows: constants that add up to exactly 1 or -1 make a second count.
bool Rule::ProveBudget(const LogicalDecide &decide, ClientContext &context, const DirectClause &budget,
                       Condition &condition) const {
	auto &terms = budget.PlainSum()->terms;
	bool constants_only = std::all_of(terms.begin(), terms.end(),
	                                  [](const DecideSplitTerm &term) { return term.coefficient->IsFoldable(); });
	double slope;
	return budget.Comparison() == ExpressionType::COMPARE_LESSTHANOREQUALTO && DirectOnlyLinearTerms(terms) &&
	       (!constants_only || DirectConstantSlope(context, terms, slope)) &&
	       DirectReadLinearPart(decide, context, *budget.PlainSum(), budget.written, condition.budget) &&
	       DirectReadLimit(decide, context, budget, condition.limit);
}

//! One plain `MAX` of linear terms, maximized (the part's sign is negative) with no constant factor. A row whose data
//! is NULL, or that a `when` drops, is not in the MAX (`read`).
bool Rule::ProveObjective(const LogicalDecide &decide, const DirectObjective &objective, ClientContext &context,
                          Condition &condition) const {
	if (objective.parts.size() != 1) {
		return false;
	}
	auto &part = objective.parts[0];
	if (!part.reduced || part.reducer != DecideReducerKind::MAX || part.qualifier != DConstants::INVALID_INDEX ||
	    part.terms.empty() || !DirectOnlyLinearTerms(part.terms)) {
		return false;
	}
	auto &read = condition.objective;
	return DirectReadLinearPart(decide, context, part, objective.written, read) &&
	       DirectObjectivePartKept(decide, part, condition.read) && read.sign < 0 && !read.factor.present;
}

//===--------------------------------------------------------------------===//
// Plan
//===--------------------------------------------------------------------===//

//! Builds the relational plan for one S4 problem whose condition holds, over one read of the source, all in windows.
//! Per group, the rows ranked by weight give the totals `P_m` of the `m` lightest. Every selection of `k` rows has a
//! row that gives its objective, and is no cheaper than that row's cheapest completion, so the best of these
//! candidates, among those whose cheapest completion fits B, is optimal:
//!
//!  - an anchor: a row `i`, selected, worth its reward `r_i`. Its cheapest completion is the `k` lightest rows when
//!    `i` is among them (`P_k`), and else `i` with the `k-1` lightest (`w_i + P_{k-1}`). A row the MAX does not read
//!    adds nothing, and is an anchor worth less than any reward.
//!  - a row `j` the MAX reads, left out, worth 0 (`MAX` reads it as `r_j * 0`). Its cheapest completion is the `k`
//!    lightest rows other than `j`: `P_k` when `j` is not among the `k` lightest, and else `P_{k+1} - w_j`, which needs
//!    a row past the `k` lightest. Without this candidate, a selection that holds every row the MAX reads, all
//!    negative, would be taken over one that leaves one out and scores 0.
//!
//! A group is feasible when its `k` lightest rows fit B (`P_k <= B`, so `k` is at most the group's rows); its first
//! anchor is then a candidate. A row outside every group is in no count and no budget, so it is selected when its
//! reward is above 0.
//!
//!   [W0] the source read
//!   S    the scope projection (DirectProjectScope): the eligible flag and the group key, for a `by` key
//!   P1   the weight `w`, the reward `r` (NULL on a row the MAX does not read) and the data limit B
//!   P1b  the checks of P1's values
//!   W1   per group, in order of `w`: the rank and the running total of `w`
//!   P2   the running total at ranks `k-1`, `k` and `k+1`, NULL at the others, and the check of each (a total past a
//!        DOUBLE is a number the plan computes)
//!   W2   per group, `P_{k-1}`, `P_k` and `P_{k+1}`: the largest of each column of P2, NULL when the group has fewer
//!        rows
//!   P3   whether each of the row's two candidates fits B, and whether the group is feasible, raised there
//!   P4   the row's best candidate: its value (an anchor's reward, -infinity when the MAX does not read it, or 0) and
//!        its code (the rank, negated for a row left out), NULL for none
//!   W3   per group, the code of the best candidate, the first in order of value, then of rank
//!   A    the source columns, x, and the column of the checks
//!
//! For `k = 0` (or a count no number of rows meets) every group selects nothing, P1b checks that the empty selection
//! fits B, and W1 holds a rank alone.
//!
//! The solver reads every row before it answers, so a bad value or an infeasible group raises even under an outer
//! LIMIT 1. A window holds every row before it gives one, then gives them group by group, so every check stands below
//! the last window: the row's checks in P1b, the totals' in P2, the verdict in P3 (below W3), and A reads the column
//! that holds them all.
//!
//! The slot map: the source columns in order, then x (INTEGER 0/1), then the column of the checks, which keeps them
//! live (`validated_columns`).
//!
//! Rows of equal weight are ordered as the sort gives them, and the answer is right only if the rank and the running
//! total see the same order: W1's two windows have one partition and one order, so DuckDB sorts them once. W2 and W3
//! read only ranks.
class PlanBuilder {
public:
	PlanBuilder(const Condition &condition_p, Optimizer &optimizer_p, const vector<ColumnBinding> &source_bindings_p,
	            const vector<LogicalType> &source_types_p)
	    : condition(condition_p), optimizer(optimizer_p), binder(optimizer_p.binder), calc(optimizer_p.context),
	      source_bindings(source_bindings_p), source_types(source_types_p), scoped(condition_p.scope.Scoped()),
	      k(NumericCast<int64_t>(condition_p.k)) {
	}

	DirectSubstitute Build(unique_ptr<LogicalOperator> rows);

private:
	//! What every stage forwards: the source columns, the scope, the row's weight and reward, the data limit, the
	//! rank, and the checks so far.
	struct Columns {
		DirectCarried carried;
		ColumnBinding weight;
		ColumnBinding reward;
		ColumnBinding limit;
		ColumnBinding rank;
		ColumnBinding valid;
	};

	const Condition &condition;
	Optimizer &optimizer;
	Binder &binder;
	ExpressionBuilder calc;
	const vector<ColumnBinding> &source_bindings;
	const vector<LogicalType> &source_types;
	const bool scoped;
	const int64_t k;

	ExprPtr Double(ColumnBinding binding) const {
		return calc.Col(LogicalType::DOUBLE, binding);
	}
	ExprPtr Bigint(ColumnBinding binding) const {
		return calc.Col(LogicalType::BIGINT, binding);
	}
	ExprPtr Integer(int64_t value) const {
		return calc.Constant(Value::BIGINT(value));
	}
	//! Whether the group selects nothing: `k = 0`, or a count no number of rows meets.
	bool SelectsNothing() const {
		return condition.impossible || k == 0;
	}

	//! Forwards what `from` carries through `stage`, but the checks, which each stage folds anew.
	Columns Forward(DirectProjectionStage &stage, const Columns &from) const;
	//! Makes `window` run over the rows of the row's group, in order of `order` ascending.
	void OverGroup(const Columns &columns, BoundWindowExpression &window, const ExprPtr &order) const;
	//! A window over `plan` holding `expressions`; their bindings are (window index, position).
	unique_ptr<LogicalOperator> Window(unique_ptr<LogicalOperator> plan,
	                                   vector<unique_ptr<BoundWindowExpression>> expressions, idx_t &index) const;
	//! Whether `spent` fits the group's limit B; true where the group has none (a NULL data limit skips it). `limit` is
	//! the data limit as the stage reads it, null for a constant one.
	ExprPtr Fits(const ExprPtr &spent, const ExprPtr &limit) const;
	//! The data limit of `columns` as the stage over them reads it; null for a constant one.
	ExprPtr Limit(const Columns &columns) const {
		return condition.limit.constant ? nullptr : Double(columns.limit);
	}
	//! Folds `checks` after the checks `columns` already holds.
	unique_ptr<Expression> Checks(const Columns &columns, vector<unique_ptr<Expression>> checks) const;

	Columns ProjectRows(unique_ptr<LogicalOperator> &plan);
	DirectSubstitute Answer(unique_ptr<LogicalOperator> plan, const Columns &columns, const ExprPtr &chosen) const;
};

PlanBuilder::Columns PlanBuilder::Forward(DirectProjectionStage &stage, const Columns &from) const {
	Columns to;
	to.carried = stage.Forward(from.carried, source_types, scoped);
	to.weight = stage.Add(Double(from.weight));
	to.reward = stage.Add(Double(from.reward));
	if (!condition.limit.constant) {
		to.limit = stage.Add(Double(from.limit));
	}
	if (from.rank.table_index != DConstants::INVALID_INDEX) {
		to.rank = stage.Add(Bigint(from.rank));
	}
	return to;
}

void PlanBuilder::OverGroup(const Columns &columns, BoundWindowExpression &window, const ExprPtr &order) const {
	for (idx_t i = 0; i < columns.carried.keys.size(); i++) {
		window.partitions.push_back(calc.Out(calc.Col(columns.carried.key.types[i], columns.carried.keys[i])));
	}
	window.orders.emplace_back(OrderType::ASCENDING, OrderByNullType::NULLS_LAST, calc.Out(order));
}

unique_ptr<LogicalOperator> PlanBuilder::Window(unique_ptr<LogicalOperator> plan,
                                                vector<unique_ptr<BoundWindowExpression>> expressions,
                                                idx_t &index) const {
	auto window = make_uniq<LogicalWindow>(binder.GenerateTableIndex());
	index = window->window_index;
	for (auto &expression : expressions) {
		window->expressions.push_back(std::move(expression));
	}
	window->children.push_back(std::move(plan));
	return std::move(window);
}

ExprPtr PlanBuilder::Fits(const ExprPtr &spent, const ExprPtr &limit) const {
	if (!limit) {
		return calc.Cmp(ExpressionType::COMPARE_LESSTHANOREQUALTO, spent, calc.Num(condition.limit.number));
	}
	return calc.If(calc.IsNull(limit), calc.Bool(true),
	               calc.Cmp(ExpressionType::COMPARE_LESSTHANOREQUALTO, spent, limit));
}

unique_ptr<Expression> PlanBuilder::Checks(const Columns &columns, vector<unique_ptr<Expression>> checks) const {
	if (columns.valid.table_index != DConstants::INVALID_INDEX) {
		checks.insert(checks.begin(), calc.Out(calc.Col(LogicalType::BOOLEAN, columns.valid)));
	}
	return DirectAllHold(calc, std::move(checks));
}

//! S, P1 and P1b: the weight, the reward and the data limit of each row, and their checks.
PlanBuilder::Columns PlanBuilder::ProjectRows(unique_ptr<LogicalOperator> &plan) {
	auto state = DirectProjectScope(binder, std::move(plan), scoped, nullptr, condition.scope.keys, {});
	auto over_state = [&](const Expression &value) {
		return state.state_index == DConstants::INVALID_INDEX
		           ? value.Copy()
		           : DirectOverProjection(value, source_bindings, state.state_index);
	};
	DirectProjectionStage p1(binder.GenerateTableIndex());
	Columns columns;
	columns.carried = p1.Forward(DirectCarriedOf(state, source_bindings.size()), source_types, scoped);
	vector<unique_ptr<Expression>> checks;

	// The weight is read on every row, as the solver reads a coefficient (a NULL term reads 0: the front end guards
	// it).
	auto weights = DirectValuesOn(condition.budget, 0);
	columns.weight = p1.Add(calc.Wrap(DirectSumOf(optimizer, weights, over_state)));
	if (auto check = DirectCheckNumber(optimizer, columns.weight, condition.budget.names[0], weights)) {
		checks.push_back(std::move(check));
	}
	// The reward is NULL on a row the MAX does not read, so its check passes there.
	auto rewards = DirectValuesOn(condition.objective, 0);
	ExprPtr read;
	if (condition.read) {
		read = calc.Wrap(DecideActiveWhen(calc, over_state(*condition.read).get()));
	}
	columns.reward = p1.Add(DecideOnKeptRows(calc, read, calc.Wrap(DirectSumOf(optimizer, rewards, over_state))));
	if (auto check = DirectCheckNumber(optimizer, columns.reward, condition.objective.names[0], rewards)) {
		checks.push_back(std::move(check));
	}
	if (!condition.limit.constant) {
		auto eligible = scoped ? calc.Col(LogicalType::BOOLEAN, state.scopes[0].eligible) : nullptr;
		auto value = calc.Cast(calc.Wrap(over_state(*condition.limit.data.value)), LogicalType::DOUBLE);
		columns.limit = p1.Add(DecideOnKeptRows(calc, eligible, value));
	}
	plan = p1.Finish(std::move(state.plan));

	// P1b: the checks of P1's values, which read its columns.
	DirectProjectionStage p1b(binder.GenerateTableIndex());
	auto checked = Forward(p1b, columns);
	if (SelectsNothing()) {
		// The group selects nothing: it is feasible when the empty selection fits B, and never for a count no number
		// of rows meets. A row outside every group has no group to meet.
		auto feasible = condition.impossible ? calc.Bool(false) : Fits(calc.Num(0.0), Limit(columns));
		if (scoped) {
			feasible = calc.If(calc.Col(LogicalType::BOOLEAN, columns.carried.eligible), feasible, calc.Bool(true));
		}
		checks.push_back(DirectRaiseUnless(calc, calc.Out(feasible), DirectInfeasibleErrorPredicate(optimizer)));
	}
	checked.valid = p1b.Add(DirectAllHold(calc, std::move(checks)));
	plan = p1b.Finish(std::move(plan));
	return checked;
}

DirectSubstitute PlanBuilder::Answer(unique_ptr<LogicalOperator> plan, const Columns &columns,
                                     const ExprPtr &chosen) const {
	DirectProjectionStage out(binder.GenerateTableIndex());
	for (idx_t i = 0; i < source_bindings.size(); i++) {
		out.Add(calc.Col(source_types[i], columns.carried.source[i]));
	}
	auto selected = chosen;
	if (scoped) {
		// A row outside every group is in no count and no budget: it is selected when it raises the MAX.
		auto raises = calc.Cmp(ExpressionType::COMPARE_GREATERTHAN, Double(columns.reward), calc.Num(0.0));
		selected = calc.If(calc.Col(LogicalType::BOOLEAN, columns.carried.eligible), chosen, raises);
	}
	out.Add(calc.If(selected, calc.Constant(Value::INTEGER(1)), calc.Constant(Value::INTEGER(0))));
	out.Add(calc.Col(LogicalType::BOOLEAN, columns.valid));

	DirectSubstitute substitute;
	substitute.prunable_decisions.push_back(1);
	for (idx_t i = 0; i < source_bindings.size() + 1; i++) {
		substitute.slot_map.push_back(i);
	}
	substitute.validated_columns.push_back(source_bindings.size() + 1);
	substitute.child = out.Finish(std::move(plan));
	return substitute;
}

DirectSubstitute PlanBuilder::Build(unique_ptr<LogicalOperator> plan) {
	auto p1 = ProjectRows(plan);
	auto weight = Double(p1.weight);

	// W1: the rank and the running total, over one partition and one order, so one sort.
	auto rank =
	    make_uniq<BoundWindowExpression>(ExpressionType::WINDOW_ROW_NUMBER, LogicalType::BIGINT, nullptr, nullptr);
	rank->start = WindowBoundary::UNBOUNDED_PRECEDING;
	rank->end = WindowBoundary::UNBOUNDED_FOLLOWING;
	OverGroup(p1, *rank, weight);
	vector<unique_ptr<BoundWindowExpression>> w1;
	w1.push_back(std::move(rank));
	if (!SelectsNothing()) {
		vector<ExprPtr> partitions;
		for (idx_t i = 0; i < p1.carried.keys.size(); i++) {
			partitions.push_back(calc.Col(p1.carried.key.types[i], p1.carried.keys[i]));
		}
		w1.push_back(DirectRunningSum(optimizer, calc, weight, weight, OrderType::ASCENDING, partitions));
	}
	idx_t w1_index;
	plan = Window(std::move(plan), std::move(w1), w1_index);
	if (SelectsNothing()) {
		// The rank window holds every row before the first leaves (DuckDB keeps a window no parent reads), so every row
		// has passed P1's checks.
		return Answer(std::move(plan), p1, calc.Bool(false));
	}

	// P2: the running total at ranks k-1, k and k+1, each checked as a number the plan computes.
	auto &clause = condition.budget.names[0].clause;
	DirectProjectionStage p2(binder.GenerateTableIndex());
	auto second = Forward(p2, p1);
	second.rank = p2.Add(Bigint(ColumnBinding(w1_index, 0)));
	auto total = Double(ColumnBinding(w1_index, 1));
	vector<int64_t> marked_ranks;
	if (k >= 2) {
		marked_ranks.push_back(k - 1);
	}
	marked_ranks.push_back(k);
	marked_ranks.push_back(k + 1);
	vector<ColumnBinding> marks;
	vector<unique_ptr<Expression>> total_checks;
	for (auto at : marked_ranks) {
		auto mark = calc.If(calc.Cmp(ExpressionType::COMPARE_EQUAL, Bigint(ColumnBinding(w1_index, 0)), Integer(at)),
		                    total, calc.Constant(Value(LogicalType::DOUBLE)));
		marks.push_back(p2.Add(mark));
		total_checks.push_back(DirectRaiseTooLarge(optimizer, mark, clause));
	}
	second.valid = p2.Add(Checks(p1, std::move(total_checks)));
	plan = p2.Finish(std::move(plan));

	// W2: P_{k-1}, P_k and P_{k+1} of the row's group, NULL when the group has too few rows.
	vector<unique_ptr<BoundWindowExpression>> w2;
	for (auto &mark : marks) {
		auto largest = DirectWindowExtremum(optimizer, "max", calc.Out(Double(mark)));
		OverGroup(second, *largest, Bigint(second.rank));
		w2.push_back(std::move(largest));
	}
	idx_t w2_index;
	plan = Window(std::move(plan), std::move(w2), w2_index);
	idx_t next = 0;
	auto before = k >= 2 ? Double(ColumnBinding(w2_index, next++)) : calc.Num(0.0);
	auto at_k = Double(ColumnBinding(w2_index, next++));
	auto after = Double(ColumnBinding(w2_index, next++));

	// P3: whether each of the row's two candidates fits B, and whether its group is feasible.
	DirectProjectionStage p3(binder.GenerateTableIndex());
	auto fitted = Forward(p3, second);
	auto row_rank = Bigint(second.rank);
	auto row_weight = Double(second.weight);
	auto among_lightest = calc.Cmp(ExpressionType::COMPARE_LESSTHANOREQUALTO, row_rank, Integer(k));
	auto anchor_fits = p3.Add(Fits(calc.If(among_lightest, at_k, calc.Add(row_weight, before)), Limit(second)));
	// A row left out needs a row past the `k` lightest when it is among them: no `P_{k+1}`, no candidate.
	auto left_out_cost = calc.If(among_lightest, calc.Sub(after, row_weight), at_k);
	auto left_out_fits =
	    p3.Add(calc.And(calc.Not(calc.IsNull(Double(second.reward))),
	                    calc.And(calc.Not(calc.IsNull(left_out_cost)), Fits(left_out_cost, Limit(second)))));
	// The group's `k` lightest rows fit B: some candidate does, and a group of fewer than `k` rows has no `P_k`.
	auto feasible = calc.And(calc.Not(calc.IsNull(at_k)), Fits(at_k, Limit(second)));
	if (scoped) {
		feasible = calc.If(calc.Col(LogicalType::BOOLEAN, second.carried.eligible), feasible, calc.Bool(true));
	}
	vector<unique_ptr<Expression>> verdict;
	verdict.push_back(DirectRaiseUnless(calc, calc.Out(feasible), DirectInfeasibleErrorPredicate(optimizer)));
	fitted.valid = p3.Add(Checks(second, std::move(verdict)));
	plan = p3.Finish(std::move(plan));

	// P4: the row's best candidate. A row left out scores 0, which beats its anchor when that does not fit or its
	// reward is below 0; an anchor the MAX does not read scores below every reward.
	DirectProjectionStage p4(binder.GenerateTableIndex());
	auto third = Forward(p4, fitted);
	third.valid = p4.Add(calc.Col(LogicalType::BOOLEAN, fitted.valid));
	auto reward = Double(fitted.reward);
	auto anchor = calc.Col(LogicalType::BOOLEAN, anchor_fits);
	auto left_out =
	    calc.And(calc.Col(LogicalType::BOOLEAN, left_out_fits),
	             calc.Any({calc.Not(anchor), calc.Cmp(ExpressionType::COMPARE_LESSTHAN, reward, calc.Num(0.0))}));
	auto value = p4.Add(calc.If(left_out, calc.Num(0.0),
	                            calc.If(anchor, calc.Coalesce({reward, calc.Num(NEGATIVE_INFINITY)}),
	                                    calc.Constant(Value(LogicalType::DOUBLE)))));
	auto code = p4.Add(calc.If(left_out, calc.Sub(Integer(0), Bigint(fitted.rank)),
	                           calc.If(anchor, Bigint(fitted.rank), calc.Constant(Value(LogicalType::BIGINT)))));
	plan = p4.Finish(std::move(plan));

	// W3: the code of the group's best candidate: the highest value, then the lowest rank.
	auto best =
	    make_uniq<BoundWindowExpression>(ExpressionType::WINDOW_FIRST_VALUE, LogicalType::BIGINT, nullptr, nullptr);
	best->start = WindowBoundary::UNBOUNDED_PRECEDING;
	best->end = WindowBoundary::UNBOUNDED_FOLLOWING;
	best->children.push_back(calc.Out(Bigint(code)));
	for (idx_t i = 0; i < third.carried.keys.size(); i++) {
		best->partitions.push_back(calc.Out(calc.Col(third.carried.key.types[i], third.carried.keys[i])));
	}
	best->orders.emplace_back(OrderType::DESCENDING, OrderByNullType::NULLS_LAST, calc.Out(Double(value)));
	best->orders.emplace_back(OrderType::ASCENDING, OrderByNullType::NULLS_LAST, calc.Out(Bigint(third.rank)));
	vector<unique_ptr<BoundWindowExpression>> w3;
	w3.push_back(std::move(best));
	idx_t w3_index;
	plan = Window(std::move(plan), std::move(w3), w3_index);

	// A: an anchor `a` selects itself and the k-1 lightest other rows; a row `j` left out selects the k lightest other
	// rows.
	auto winner = Bigint(ColumnBinding(w3_index, 0));
	auto position = Bigint(third.rank);
	auto anchor_room =
	    calc.If(calc.Cmp(ExpressionType::COMPARE_LESSTHANOREQUALTO, winner, Integer(k)), Integer(k), Integer(k - 1));
	auto with_anchor = calc.Any({calc.Cmp(ExpressionType::COMPARE_LESSTHANOREQUALTO, position, anchor_room),
	                             calc.Cmp(ExpressionType::COMPARE_EQUAL, position, winner)});
	auto left = calc.Sub(Integer(0), winner);
	auto left_room =
	    calc.If(calc.Cmp(ExpressionType::COMPARE_LESSTHANOREQUALTO, left, Integer(k)), Integer(k + 1), Integer(k));
	auto without_left = calc.And(calc.Cmp(ExpressionType::COMPARE_LESSTHANOREQUALTO, position, left_room),
	                             calc.Cmp(ExpressionType::COMPARE_NOTEQUAL, position, left));
	auto chosen = calc.If(calc.Cmp(ExpressionType::COMPARE_GREATERTHAN, winner, Integer(0)), with_anchor, without_left);
	return Answer(std::move(plan), third, chosen);
}

DirectSubstitute Rule::Apply(DirectSourceReader &reader, Optimizer &optimizer,
                             const DirectApplicabilityCondition &candidate) const {
	auto &condition = static_cast<const Condition &>(candidate);
	PlanBuilder plan_builder(condition, optimizer, reader.SourceBindings(), reader.SourceTypes());
	return DirectBuildOverOneRead(
	    reader, [&](unique_ptr<LogicalOperator> rows) { return plan_builder.Build(std::move(rows)); });
}

} // namespace direct_s4_bottleneck_knapsack

unique_ptr<DirectSolveRule> MakeS4BottleneckKnapsackRule() {
	return make_uniq<direct_s4_bottleneck_knapsack::Rule>();
}

} // namespace duckdb
