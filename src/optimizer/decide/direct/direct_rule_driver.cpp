#include "duckdb/optimizer/decide/direct/direct_solve.hpp"

#include <algorithm>
#include <cmath>

#include "duckdb/common/decide_profile.hpp"
#include "duckdb/common/exception.hpp"
#include "duckdb/common/string_util.hpp"
#include "duckdb/function/table/table_scan.hpp"
#include "duckdb/main/client_context.hpp"
#include "duckdb/main/config.hpp"
#include "duckdb/optimizer/column_binding_replacer.hpp"
#include "duckdb/optimizer/decide/decide_optimizer.hpp"
#include "duckdb/optimizer/decide/decide_solver_gate.hpp"
#include "duckdb/optimizer/decide/direct/direct_bound_tables.hpp"
#include "duckdb/optimizer/decide/direct/direct_expression.hpp"
#include "duckdb/optimizer/decide/direct/direct_plan_fragments.hpp"
#include "duckdb/optimizer/decide/direct/direct_result_adapter.hpp"
#include "duckdb/optimizer/decide/direct/direct_row_checks.hpp"
#include "duckdb/optimizer/decide/direct/direct_skipped_instances.hpp"
#include "duckdb/optimizer/decide/direct/direct_runtime_checks.hpp"
#include "duckdb/optimizer/decide/direct/direct_source_reader.hpp"
#include "duckdb/optimizer/decide/direct/direct_rule.hpp"
#include "duckdb/optimizer/decide/direct/direct_late_materialization.hpp"
#include "duckdb/optimizer/optimizer.hpp"
#include "duckdb/planner/expression/bound_columnref_expression.hpp"
#include "duckdb/planner/expression/bound_decide_null_guard_expression.hpp"
#include "duckdb/planner/expression_iterator.hpp"
#include "duckdb/planner/logical_operator_visitor.hpp"
#include "duckdb/planner/operator/decide/logical_decide.hpp"
#include "duckdb/planner/operator/logical_comparison_join.hpp"
#include "duckdb/planner/operator/logical_filter.hpp"
#include "duckdb/planner/operator/logical_get.hpp"
#include "duckdb/planner/operator/logical_projection.hpp"
#include "duckdb/planner/operator/logical_window.hpp"

namespace duckdb {

InsertionOrderPreservingMap<string> DirectExplainAnnotation::Render() const {
	InsertionOrderPreservingMap<string> result;
	result["Direct solve mode"] = mode;
	result["Direct solve rule"] = rule;
	result["Direct solve condition"] = condition;
	return result;
}

DirectSolveMode GetDirectSolveMode(ClientContext &context) {
	Value value;
	// The option is registered with a default, and its callback rejects any value but the three modes.
	bool found = context.TryGetCurrentSetting("decide_direct_solve", value);
	D_ASSERT(found && !value.IsNull());
	(void)found;
	auto mode = StringUtil::Lower(value.GetValue<string>());
	if (mode == "auto") {
		return DirectSolveMode::AUTO;
	}
	if (mode == "require") {
		return DirectSolveMode::REQUIRE;
	}
	return DirectSolveMode::OFF;
}

namespace {

const char *ModeName(DirectSolveMode mode) {
	// An `off` query leaves the rule driver before anything is annotated.
	D_ASSERT(mode != DirectSolveMode::OFF);
	return mode == DirectSolveMode::AUTO ? "auto" : "require";
}

void DirectSolveModeSetCallback(ClientContext &, SetScope, Value &parameter) {
	auto value = StringUtil::Lower(parameter.GetValue<string>());
	if (value != "off" && value != "auto" && value != "require") {
		throw InvalidInputException("decide_direct_solve must be off, auto, or require");
	}
	parameter = Value(value);
}

//! The rules this connection tries: the registered ones, unless a rule driver test installed its own.
vector<unique_ptr<DirectSolveRule>> RulesFor(ClientContext &context) {
	auto seam_rules = context.registered_state->Get<DirectRuleTestSeam>(DIRECT_RULE_TEST_SEAM_KEY);
	return seam_rules ? seam_rules->make_rules() : RegisteredDirectRules();
}

bool ContainsBinding(const vector<ColumnBinding> &bindings, const ColumnBinding &binding) {
	return std::find(bindings.begin(), bindings.end(), binding) != bindings.end();
}

//! The solver consumes every source output. Skipping an unreferenced output must not suppress a computed error
//! or volatile expression. This proves only stored columns, constants, and their passthrough aliases safe,
//! including passthrough bindings from one child of an inner comparison join. The binding is always an output of
//! `source`: the caller took it from the source's own bindings or from a reference in the operator above.
bool DirectCanSkipSourceOutput(LogicalOperator &source, ColumnBinding binding) {
	switch (source.type) {
	case LogicalOperatorType::LOGICAL_GET: {
		auto &get = source.Cast<LogicalGet>();
		if (get.function.function != TableScanFunction::GetFunction().function) {
			return false;
		}
		// The table scan function reads a stored table only (the late materialization asserts the same).
		D_ASSERT(get.GetTable());
		return ContainsBinding(get.GetColumnBindings(), binding);
	}
	case LogicalOperatorType::LOGICAL_PROJECTION: {
		auto &projection = source.Cast<LogicalProjection>();
		D_ASSERT(binding.table_index == projection.table_index && binding.column_index < projection.expressions.size());
		auto &expression = *projection.expressions[binding.column_index];
		if (expression.GetExpressionClass() == ExpressionClass::BOUND_CONSTANT) {
			return true;
		}
		if (expression.GetExpressionClass() != ExpressionClass::BOUND_COLUMN_REF) {
			return false;
		}
		auto &child_ref = expression.Cast<BoundColumnRefExpression>();
		// A projection has one child, and a correlated reference is gone before the optimizer runs.
		D_ASSERT(source.children.size() == 1 && child_ref.depth == 0);
		return DirectCanSkipSourceOutput(*source.children[0], child_ref.binding);
	}
	case LogicalOperatorType::LOGICAL_FILTER:
		D_ASSERT(source.children.size() == 1);
		return DirectCanSkipSourceOutput(*source.children[0], binding);
	case LogicalOperatorType::LOGICAL_COMPARISON_JOIN: {
		auto &join = source.Cast<LogicalComparisonJoin>();
		if (join.join_type != JoinType::INNER) {
			return false;
		}
		// An inner join outputs its two children's columns, so the binding comes from exactly one of them.
		D_ASSERT(source.children.size() == 2 && ContainsBinding(source.GetColumnBindings(), binding));
		bool on_right = ContainsBinding(source.children[1]->GetColumnBindings(), binding);
		D_ASSERT(ContainsBinding(source.children[0]->GetColumnBindings(), binding) != on_right);
		return DirectCanSkipSourceOutput(*source.children[on_right ? 1 : 0], binding);
	}
	default:
		return false;
	}
}

//! A NULL guard read as the COALESCE or CASE it holds, so DuckDB's rewriter simplifies it as it does any other.
void UnwrapNullGuards(unique_ptr<Expression> &expr) {
	if (expr->GetExpressionClass() == ExpressionClass::BOUND_DECIDE_NULL_GUARD) {
		expr = std::move(expr->Cast<BoundDecideNullGuardExpression>().guard);
	}
	ExpressionIterator::EnumerateChildren(*expr, [](unique_ptr<Expression> &child) { UnwrapNullGuards(child); });
}

//! Every expression of the operators above `source` as plain SQL: NULL guards unwrapped, kept calls naming no
//! definition. The row checks and the rule copy the clauses' expressions into those operators, which DuckDB reads.
void PlainExpressionsAbove(LogicalOperator &op, const LogicalOperator &source) {
	if (&op == &source) {
		return;
	}
	LogicalOperatorVisitor::EnumerateExpressions(op, [](unique_ptr<Expression> *expr) {
		UnwrapNullGuards(*expr);
		DecideForgetDefinitions(**expr);
	});
	for (auto &child : op.children) {
		PlainExpressionsAbove(*child, source);
	}
}

} // namespace

unique_ptr<LogicalOperator>
DirectBuildOverRead(DirectSourceReader &reader, DirectSourceReader::Read read,
                    const std::function<unique_ptr<LogicalOperator>(unique_ptr<LogicalOperator>)> &build) {
	read.plan->ResolveOperatorTypes();
	auto &read_plan = *read.plan;
	auto plan = build(std::move(read.plan));
	// The plan reads the source's columns where the read has them.
	ColumnBindingReplacer replacer;
	auto &source_bindings = reader.SourceBindings();
	for (idx_t i = 0; i < source_bindings.size(); i++) {
		replacer.replacement_bindings.emplace_back(source_bindings[i], ColumnBinding(read.table_index, i));
	}
	replacer.stop_operator = &read_plan;
	replacer.VisitOperator(*plan);
	return plan;
}

DirectSubstitute DirectBuildOverOneRead(DirectSourceReader &reader,
                                        const std::function<DirectSubstitute(unique_ptr<LogicalOperator>)> &build) {
	// A rule is handed its read with its types resolved.
	auto rows = reader.TakeRecomputedSource();
	if (rows) {
		rows->ResolveOperatorTypes();
		auto substitute = build(std::move(rows));
		substitute.child = reader.Finish(std::move(substitute.child));
		return substitute;
	}
	DirectSubstitute substitute;
	auto plan = DirectBuildOverRead(reader, reader.ReadSource(), [&](unique_ptr<LogicalOperator> rows_p) {
		substitute = build(std::move(rows_p));
		return std::move(substitute.child);
	});
	substitute.child = reader.Finish(std::move(plan));
	return substitute;
}

void RegisterDirectSolve(DBConfig &config) {
	config.AddExtensionOption(
	    "decide_direct_solve",
	    "DECIDE direct solve mode: auto (default) uses a relational plan from a rule that applies and "
	    "otherwise the solver; off always uses the solver; require errors when no rule applies",
	    LogicalType::VARCHAR, Value("auto"), DirectSolveModeSetCallback);
	config.operator_extensions.push_back(MakeDirectResultAdapterExtension());
}

bool ApplyDirectSolveRules(unique_ptr<LogicalOperator> &op, unique_ptr<LogicalOperator> &root, Optimizer &optimizer,
                           DirectSolveMode mode) {
	D_ASSERT(mode != DirectSolveMode::OFF);
	DecideProfileScope direct_profile("optimizer.direct.analyze");
	auto &decide = op->Cast<LogicalDecide>();
	D_ASSERT(decide.children.size() == 1 && decide.children[0]);
	auto &source = *decide.children[0];
	auto rules = RulesFor(optimizer.context);
	optional_ptr<const DirectSolveRule> selected;
	unique_ptr<DirectApplicabilityCondition> condition;
	for (auto &rule : rules) {
		if (selected) {
			// Rules tell queries apart by the shape they require, so a second rule that applies is a bug in the rules,
			// which a debug build catches here. A release build takes the first rule that applies.
			D_ASSERT(!rule->CheckCondition(decide, optimizer.context));
			continue;
		}
		condition = rule->CheckCondition(decide, optimizer.context);
		if (condition) {
			selected = rule.get();
		}
	}
	if (!selected) {
		// A query no rule applies to leaves the DECIDE node, and its EXPLAIN output, exactly as the solver path has it.
		return false;
	}
	DirectExplainAnnotation annotation;
	annotation.mode = ModeName(mode);
	annotation.rule = selected->Name();
	annotation.condition = selected->Summary();
	direct_profile.Next("optimizer.direct.construct");
	// The replacement answers with the DECIDE node's outputs: every source column, then one column per decision.
	source.ResolveOperatorTypes();
	auto output_bindings = source.GetColumnBindings();
	auto output_types = source.types;
	D_ASSERT(output_bindings.size() == output_types.size());
	vector<uint8_t> prunable_sources;
	for (auto &binding : output_bindings) {
		prunable_sources.push_back(DirectCanSkipSourceOutput(source, binding) ? 1 : 0);
	}
	for (idx_t i = 0; i < decide.bound.variables.size(); i++) {
		output_bindings.emplace_back(decide.decide_index, i);
		output_types.push_back(decide.bound.variables[i]->return_type);
	}
	D_ASSERT(output_bindings == decide.GetColumnBindings());
	// A stored source carries its row id as one more source column, so a column the rule never uses can be read again
	// later, past the plan that holds rows. The rule passes it along like any other source column.
	auto source_columns = prunable_sources.size();
	DirectLateMaterialization late_materialization;
	bool carries_rowid = DirectExposeStoredRowId(optimizer.context, decide, late_materialization);
	if (carries_rowid) {
		source.ResolveOperatorTypes();
	}
	// One reader of the source for the whole plan: the rule's reads, one per bound and one per row check, so it makes
	// its copy decision once, from the real total. The bounds join every read, and the checks gate every read the rule
	// takes. A rule that makes the checks on its pairs takes no read for them.
	auto row_check_reads = condition->checks_on_pairs ? 0 : decide.value_checks.size();
	const DirectSkippedInstances skipped(optimizer.context, decide);
	DirectSourceReader reader(optimizer, std::move(decide.children[0]),
	                          condition->source_reads + decide.bound.bound_aggregates.size() + row_check_reads +
	                              skipped.Reads(),
	                          late_materialization.stored_columns);
	DirectAddBoundTables(optimizer, reader, decide);
	if (!condition->checks_on_pairs) {
		DirectAddRowChecks(optimizer, reader, decide.value_checks);
	}
	skipped.Count(optimizer, reader);
	auto substitute = selected->Apply(reader, optimizer, *condition);
	// A rule passes every column of its read along: the node's source columns, then the source row id and the bounds'
	// values. The node's outputs have neither of the last, so the adapter is not told of them.
	auto read_only = reader.SourceBindings().size() - source_columns;
	if (substitute.slot_map.size() != output_bindings.size() + read_only) {
		throw InternalException("Direct solve rule did not pass every column of its read through");
	}
	if (carries_rowid) {
		late_materialization.rowid_slot = substitute.slot_map[source_columns];
	}
	auto first_read_only = substitute.slot_map.begin() + NumericCast<int64_t>(source_columns);
	substitute.slot_map.erase(first_read_only, first_read_only + NumericCast<int64_t>(read_only));
	if (carries_rowid && substitute.pipelined && !reader.Materialized()) {
		// Nothing is held, so there is nothing to gain from a late materialization.
		late_materialization = DirectLateMaterialization();
	}
	auto adapter = AdaptDirectResult(optimizer.context, std::move(substitute), optimizer.binder.GenerateTableIndex(),
	                                 std::move(output_types), std::move(prunable_sources), std::move(annotation),
	                                 late_materialization);
	auto &installed = *adapter;
	PlainExpressionsAbove(installed, source);
	// The rules build their expressions generally, and DuckDB's rewriter has run before the DECIDE optimizer, so
	// nothing has simplified them. Run it over the adapter's child as DuckDB does.
	optimizer.rewriter.VisitOperator(*installed.children[0]);
	op = std::move(adapter);
	// The operators above read the DECIDE node's bindings; from here they read the adapter's own.
	RebindAboveAdapter(*root, installed, output_bindings);
	return true;
}

} // namespace duckdb
