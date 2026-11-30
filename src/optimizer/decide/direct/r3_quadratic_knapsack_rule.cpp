#include "duckdb/optimizer/decide/direct/direct_rules.hpp"

#include "duckdb/optimizer/decide/direct/direct_budget_price.hpp"
#include "duckdb/optimizer/decide/direct/direct_source_reader.hpp"

namespace duckdb {

//! Each rule keeps its helpers in its own named namespace: unity builds compile every rule file in one translation
//! unit, where two anonymous namespaces would merge and same-named helpers would collide.
namespace direct_r3_quadratic_knapsack {

constexpr const char *RULE_NAME = "R3_QUADRATIC_KNAPSACK";

//! What CheckCondition proved: row-scoped REAL decisions and a priced budget over them (DirectPricedProblem).
struct Condition final : DirectApplicabilityCondition {
	DirectPricedProblem problem;
};

class Rule final : public DirectSolveRule {
public:
	const char *Name() const override {
		return RULE_NAME;
	}

	unique_ptr<DirectApplicabilityCondition> CheckCondition(const LogicalDecide &decide,
	                                                        ClientContext &context) const override {
		vector<DirectClause> clauses;
		DirectObjective objective;
		if (!DirectAreRowDecisions(decide, DirectDomain::REAL) || !DirectReadClauses(context, decide, clauses) ||
		    !DirectReadObjective(context, decide, objective)) {
			return nullptr;
		}
		auto condition = make_uniq<Condition>();
		condition->source_reads = 3;
		auto &problem = condition->problem;
		problem.objective_written = objective.written;
		if (!DirectReadBudget(decide, context, clauses, problem.budget) ||
		    !DirectReadBounds(decide, clauses, context, problem.bounds) ||
		    !DirectReadPricedObjective(decide, objective, context, problem)) {
			return nullptr;
		}
		return std::move(condition);
	}

	string Summary() const override {
		return "min SUM(K*x^2 + b*x), l <= x <= u, L <= SUM(a*x) <= U";
	}

	DirectSubstitute Apply(DirectSourceReader &reader, Optimizer &optimizer,
	                       const DirectApplicabilityCondition &candidate) const override;
};

//! Group-then-join over three reads of the source (DirectPriceTotals, DirectPriceClasses, DirectPriceRows): the first
//! sums each group's totals, the second prices the budget in each group, and the third gives every item its answer at
//! its group's price.
DirectSubstitute Rule::Apply(DirectSourceReader &reader, Optimizer &optimizer,
                             const DirectApplicabilityCondition &candidate) const {
	auto &problem = static_cast<const Condition &>(candidate).problem;
	auto &source_bindings = reader.SourceBindings();
	auto &source_types = reader.SourceTypes();
	auto totals = DirectBuildOverRead(reader, reader.ReadSource(), [&](unique_ptr<LogicalOperator> rows) {
		return DirectPriceTotals(problem, optimizer, source_bindings, source_types, std::move(rows));
	});
	auto classes = DirectBuildOverRead(reader, reader.ReadSource(), [&](unique_ptr<LogicalOperator> rows) {
		return DirectPriceClasses(problem, optimizer, source_bindings, source_types, std::move(rows),
		                          std::move(totals));
	});
	return DirectBuildOverOneRead(reader, [&](unique_ptr<LogicalOperator> rows) {
		auto priced =
		    DirectPriceRows(problem, optimizer, source_bindings, source_types, std::move(rows), std::move(classes));
		DirectSubstitute substitute;
		auto outputs = source_bindings.size() + problem.bounds.boxes.size();
		for (idx_t i = 0; i < outputs; i++) {
			substitute.slot_map.push_back(i);
		}
		substitute.prunable_decisions.assign(problem.bounds.boxes.size(), 1);
		substitute.validated_columns.push_back(outputs);
		// The rows are probed against the class plan and held by nothing.
		substitute.pipelined = true;
		substitute.child = std::move(priced.plan);
		return substitute;
	});
}

} // namespace direct_r3_quadratic_knapsack

unique_ptr<DirectSolveRule> MakeR3QuadraticKnapsackRule() {
	return make_uniq<direct_r3_quadratic_knapsack::Rule>();
}

} // namespace duckdb
