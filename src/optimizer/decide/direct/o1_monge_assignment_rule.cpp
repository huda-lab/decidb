#include "duckdb/optimizer/decide/direct/direct_rules.hpp"

#include "duckdb/optimizer/decide/direct/direct_bound_reader.hpp"
#include "duckdb/optimizer/decide/direct/direct_expression.hpp"
#include "duckdb/optimizer/decide/direct/direct_monge_pairs.hpp"
#include "duckdb/optimizer/decide/direct/direct_plan_fragments.hpp"
#include "duckdb/optimizer/decide/direct/direct_runtime_checks.hpp"
#include "duckdb/optimizer/optimizer.hpp"
#include "duckdb/planner/binder.hpp"
#include "duckdb/planner/operator/logical_window.hpp"

namespace duckdb {

//! Each rule keeps its helpers in its own named namespace: unity builds compile every rule file in one translation
//! unit, where two anonymous namespaces would merge and same-named helpers would collide.
namespace direct_o1_monge_assignment {

constexpr const char *RULE_NAME = "O1_MONGE_ASSIGNMENT";

//! What CheckCondition proved: a one-to-one matching of the classes of the two sides, costed by a distance or a
//! product of one position of each side. The optimum pairs the classes of equal rank, or of opposite rank, in the order
//! of their positions.
struct Condition final : DirectApplicabilityCondition {
	DirectPairs pairs;
	//! The right side ranks from its greatest position down, so that equal ranks match.
	bool opposite = false;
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
		if (!DirectIsOneRowDecision(decide, DirectDomain::BOOL) ||
		    !DirectReadPairs(context, decide, source, clauses, pairs)) {
			return nullptr;
		}
		// Each class is matched once: both constraints sum to 1.
		for (auto &clause : clauses) {
			double one;
			if (!TryEvaluateFoldableDouble(context, clause.Rhs(), one, DIRECT_FINITE_CONSTANT) || one != 1.0) {
				return nullptr;
			}
		}
		// The cost is minimized. A distance of negative weight is a maximized distance, which no ranking gives.
		if (pairs.distance && pairs.sign < 0) {
			return nullptr;
		}
		// Equal ranks minimize a distance and, by the rearrangement inequality, a product of negative weight.
		condition->opposite = !pairs.distance && pairs.sign > 0;
		// The source's rows are read once: by the pairs (each side reads its own rows).
		condition->source_reads = 1;
		return std::move(condition);
	}
	string Summary() const override {
		return "x in {0,1}, SUM(x) = 1 in each left and each right class, min SUM(ABS(a - b)*x) or SUM((a - b)^2*x), "
		       "min/max SUM(a*b*x)";
	}
	DirectSubstitute Apply(DirectSourceReader &reader, Optimizer &optimizer,
	                       const DirectApplicabilityCondition &candidate) const override;
};

//! Builds the plan of one problem whose condition holds (DirectBuildPairs): each side ranks and chooses its copy of
//! every class on its own rows, and the pairs are formed once. A plan that ranks on the pairs would sort and group n^2
//! rows for the n a side has.
class PlanBuilder {
public:
	PlanBuilder(Optimizer &optimizer_p, const vector<ColumnBinding> &source_bindings_p,
	            const vector<LogicalType> &source_types_p)
	    : optimizer(optimizer_p), binder(optimizer_p.binder), calc(optimizer_p.context),
	      source_bindings(source_bindings_p), source_types(source_types_p) {
	}

	//! One side over its read `rows`, whose columns are `columns` of `types` (the side's own bindings, which the
	//! caller re-points at the read): the same columns, then the rank of the row's class by position (greatest first
	//! when `descending`), the number of classes, and whether the row is the one copy of its class that pairs. The
	//! columns are those of the projection `index`.
	unique_ptr<LogicalOperator> Rank(unique_ptr<LogicalOperator> rows, const DirectPairSide &side, bool descending,
	                                 const vector<ColumnBinding> &columns, const vector<LogicalType> &types,
	                                 idx_t index) const {
		// Rows of one class are peers: the order names the position, then every other column of the key. The key
		// determines the position, so the rows that agree on the key agree on it.
		auto rank_index = binder.GenerateTableIndex();
		auto ranks = make_uniq<LogicalWindow>(rank_index);
		for (auto type :
		     {ExpressionType::WINDOW_ROW_NUMBER, ExpressionType::WINDOW_RANK, ExpressionType::WINDOW_RANK_DENSE}) {
			// Hand-built: a window is an operator-specific node, which the builder (scalar expressions) has no
			// operation for.
			auto window = make_uniq<BoundWindowExpression>(type, LogicalType::BIGINT, nullptr, nullptr);
			window->start = WindowBoundary::UNBOUNDED_PRECEDING;
			window->end = WindowBoundary::UNBOUNDED_FOLLOWING;
			auto order = [&](const LogicalType &column_type, ColumnBinding column, OrderType direction) {
				window->orders.emplace_back(direction, OrderByNullType::NULLS_LAST,
				                            calc.Out(calc.Col(column_type, column)));
			};
			order(side.position_type, side.position, descending ? OrderType::DESCENDING : OrderType::ASCENDING);
			for (idx_t i = 0; i < side.key.size(); i++) {
				if (side.key[i] != side.position) {
					order(side.class_key.types[i], side.key[i], OrderType::ASCENDING);
				}
			}
			ranks->expressions.push_back(std::move(window));
		}
		ranks->children.push_back(std::move(rows));
		// ROW_NUMBER, RANK and DENSE_RANK: the first copy of a class is where the first two agree, and the greatest
		// dense rank counts the classes. The count is a window over the one sorted order, not a second sort.
		auto copy_number = calc.Col(LogicalType::BIGINT, ColumnBinding(rank_index, 0));
		auto copy_rank = calc.Col(LogicalType::BIGINT, ColumnBinding(rank_index, 1));
		auto class_rank = calc.Col(LogicalType::BIGINT, ColumnBinding(rank_index, 2));
		auto count_index = binder.GenerateTableIndex();
		auto counted = make_uniq<LogicalWindow>(count_index);
		counted->expressions.push_back(DirectWindowExtremum(optimizer, "max", calc.Out(class_rank)));
		counted->children.push_back(std::move(ranks));
		DirectProjectionStage ranked(index);
		ranked.Forward(columns, types);
		ranked.Add(class_rank);
		ranked.Add(calc.Col(LogicalType::BIGINT, ColumnBinding(count_index, 0)));
		ranked.Add(calc.Cmp(ExpressionType::COMPARE_EQUAL, copy_number, copy_rank));
		return ranked.Finish(std::move(counted));
	}

	//! The substitute over the `pairs` of the two ranked sides (Rank, with the projections `left` and `right`): the
	//! source columns, then 1 on the one pair of each matched pair of classes, and the class-count check that keeps
	//! the sides' ranks live.
	DirectSubstitute Assign(unique_ptr<LogicalOperator> pairs, idx_t left, idx_t right, idx_t left_width) const {
		DirectProjectionStage result(binder.GenerateTableIndex());
		for (idx_t i = 0; i < source_bindings.size(); i++) {
			auto on_left = i < left_width;
			result.Add(calc.Out(
			    calc.Col(source_types[i], ColumnBinding(on_left ? left : right, on_left ? i : i - left_width))));
		}
		// Each ranked side has its rank, class count and first-copy flag after its source columns.
		auto right_width = source_bindings.size() - left_width;
		auto left_rank = calc.Col(LogicalType::BIGINT, ColumnBinding(left, left_width));
		auto right_rank = calc.Col(LogicalType::BIGINT, ColumnBinding(right, right_width));
		auto left_count = calc.Col(LogicalType::BIGINT, ColumnBinding(left, left_width + 1));
		auto right_count = calc.Col(LogicalType::BIGINT, ColumnBinding(right, right_width + 1));
		auto left_first = calc.Col(LogicalType::BOOLEAN, ColumnBinding(left, left_width + 2));
		auto right_first = calc.Col(LogicalType::BOOLEAN, ColumnBinding(right, right_width + 2));
		auto assigned =
		    calc.And(calc.Cmp(ExpressionType::COMPARE_EQUAL, left_rank, right_rank), calc.And(left_first, right_first));
		result.Add(calc.If(assigned, calc.Constant(Value::INTEGER(1)), calc.Constant(Value::INTEGER(0))));
		// The two sides pair one to one only with as many classes on one side as on the other.
		result.Add(DirectRaiseUnless(calc, calc.Out(calc.Cmp(ExpressionType::COMPARE_EQUAL, left_count, right_count)),
		                             DirectInfeasibleErrorPredicate(optimizer)));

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
	PlanBuilder plan(optimizer, reader.SourceBindings(), reader.SourceTypes());
	return DirectBuildPairs(
	    reader, optimizer, condition.pairs.cost,
	    [&](unique_ptr<LogicalOperator> rows, bool left, const vector<ColumnBinding> &columns,
	        const vector<LogicalType> &types, idx_t index) {
		    auto &side = left ? condition.pairs.left : condition.pairs.right;
		    return plan.Rank(std::move(rows), side, !left && condition.opposite, columns, types, index);
	    },
	    [&](unique_ptr<LogicalOperator> pairs, idx_t left, idx_t right, idx_t left_width) {
		    return plan.Assign(std::move(pairs), left, right, left_width);
	    });
}

} // namespace direct_o1_monge_assignment

unique_ptr<DirectSolveRule> MakeO1MongeAssignmentRule() {
	return make_uniq<direct_o1_monge_assignment::Rule>();
}

} // namespace duckdb
