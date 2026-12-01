#include "duckdb/common/decide_profile.hpp"
#include "duckdb/execution/physical_plan_generator.hpp"
#include "duckdb/execution/physical_operator.hpp"
#include "duckdb/execution/operator/decide/physical_decide.hpp"
#include "duckdb/planner/operator/decide/logical_decide.hpp"
#include "duckdb/planner/decide/decide_canonicalizer.hpp"
#include "duckdb/planner/decide/decide_tree.hpp"
#include "duckdb/decidb/solver/ilp_solver.hpp"
#include "duckdb/optimizer/decide/decide_solver_gate.hpp"

namespace duckdb {

unique_ptr<PhysicalOperator> PhysicalPlanGenerator::CreatePlan(LogicalDecide &op) {
	DecideProfileScope profile("frontend.physical_decide");
	// Stage 05 carries meaning, not just speed: it chooses the backend, reduces each data bound to its group's tightest
	// value with its value checks, and folds bounds into column boxes. A plan it never saw (the optimizer switched off,
	// or PRAGMA enable_verification's unoptimized run) cannot be answered, so it is refused in SQL terms.
	if (!op.optimized) {
		throw InvalidInputException("DECIDE needs the optimizer 'decide_optimizer', which is disabled");
	}
	D_ASSERT(op.children.size() == 1);
	// Both clauses are verified after ALL optimizer rewriting and before any logical
	// expression is moved into the physical operator. The objective is checked here
	// for the same reason the constraints are: every rewrite that touches it now
	// re-enters through LogicalDecide::SetObjective, so a rewrite that breaks the
	// canonical form should fail loudly rather than reach the extractor.
	DecideCanonicalizer canonicalizer(context, op.decide_index, op.bound);
	for (auto &clause : op.bound.clauses) {
		canonicalizer.VerifyCanonical(clause);
	}
	if (op.bound.objective.body) {
		canonicalizer.VerifyCanonicalObjective(op.bound.objective);
	}
	// One walk lowers the verified clauses into the tree's nodes and, from the same expressions, each root's terms
	// (DecideTreeConstruction; the term half is stage 05's, src/optimizer/decide/decide_linear_form.cpp). It runs
	// here because this is the first point at which column bindings are final. The
	// lowered terms hold copies of the coefficient subtrees, and RemoveUnusedColumns,
	// ColumnLifetimeAnalyzer and late materialization all rebind the operator's own
	// expressions after the DECIDE optimizer runs -- copies taken earlier would keep
	// bindings that no longer name the right input columns.
	auto construction = make_uniq<DecideTreeConstruction>(context, op);
	// With the shape of every constraint and the objective settled, check the model
	// class this query needs against the backend chosen for it. A model class is a
	// gate, not an optimization -- nothing lowers a quadratic constraint into linear
	// rows -- so an unsupported one is refused here, before the query reads a row,
	// and the message blames the host rather than the query.
	RequireDecideSolverSupport(op, construction->Tree());
	// After the refusal, so a query the backend cannot answer is refused in SQL terms first.
	auto tree = construction->Finish();
	auto child_plan = CreatePlan(*op.children[0]);
	// What the tree's construction read of the LogicalDecide is read; each fact the plan states moves in, so the tree
	// is its one home.
	tree->decide_variables = std::move(op.bound.variables);
	tree->num_auxiliary_vars = op.num_auxiliary_vars;
	tree->is_boolean_var = std::move(op.bound.is_boolean_var);
	tree->objective_constant_offset = op.bound.objective_constant_offset;
	tree->signatures = std::move(op.bound.signatures);
	tree->objective_signature = op.bound.objective.scope.signature;
	tree->frames = std::move(op.bound.frames);
	tree->diagnose = op.diagnose;
	auto decide_op = make_uniq<PhysicalDecide>(op.types, op.estimated_cardinality, std::move(child_plan));
	auto &display = decide_op->display;
	display.decide_index = op.decide_index;
	display.clauses = std::move(op.bound.clauses);
	display.objective = std::move(op.bound.objective);
	display.constraint_sources = std::move(op.bound.constraint_sources);
	display.written_objective = std::move(op.bound.written_objective);
	display.canonical_objective = std::move(op.bound.canonical_objective);
	display.objective_canonical_differs = op.bound.objective_canonical_differs;
	display.source_text = std::move(op.bound.source_text);
	display.aux_var_expressions = std::move(op.aux_var_expressions);
	display.rewrite_accounts = std::move(op.rewrite_accounts);
	decide_op->debug = GetDecideDebug(context);
	decide_op->solver_backend_name = op.solver_backend_name;
	decide_op->use_native_constructs = op.use_native_constructs;
	decide_op->force_native_constructs = op.force_native_constructs;
	decide_op->tree = std::move(tree);
	// The refusal of a bound the decision's type cannot hold reads the plan alone, so it is raised here.
	decide_op->CheckDecisionDomains(op.member_singleton_row_bounds);
	return std::move(decide_op);
}

} // namespace duckdb
