#include "duckdb/planner/expression_binder/decide/decide_declarations_binder.hpp"
#include "duckdb/planner/decide/decide_tree_nodes.hpp"

#include "duckdb/catalog/catalog.hpp"
#include "duckdb/catalog/catalog_entry/function_entry.hpp"
#include "duckdb/common/enums/decide.hpp"
#include "duckdb/common/string_util.hpp"
#include "duckdb/parser/expression/function_expression.hpp"
#include "duckdb/parser/parsed_expression_iterator.hpp"
#include "duckdb/parser/query_node/select_node.hpp"
#include "duckdb/planner/decide/decide_source_provenance.hpp"
#include "duckdb/planner/expression/bound_columnref_expression.hpp"
#include "duckdb/planner/expression/bound_function_expression.hpp"
#include "duckdb/planner/expression_binder/decide/decide_binder.hpp"
#include "duckdb/planner/expression_iterator.hpp"
#include "duckdb/planner/query_node/bound_select_node.hpp"

namespace duckdb {

// ABS, MIN/MAX and `<>` bind here as ordinary expressions -- a BoundFunctionExpression,
// a BoundDecideReducerExpression, a BoundComparisonExpression. Choosing a mathematical
// formulation for them is layer 5's job (`src/optimizer/decide/`), which is what lets
// this layer resolve names and types without also deciding how a construct is encoded.

//! One spelling per function. DuckDB registers some functions under several names (`pow`, `power` and `^` for `**`;
//! `abs` for `@`; `add`, `subtract` and `multiply` for `+`, `-` and `*`; `mean` for `avg`), each with its primary's
//! implementation. Every call of the clause's algebra whose name resolves, as the binder resolves it, to such an
//! alias is renamed to its primary, so every check from here on matches one name per function. The call keeps the
//! name it was written under (FunctionExpression::written_name), which plans and messages read. A `when` condition and
//! a `by` key are respelled too; a subquery is left as written.
static void RespellDecideAliases(ClientContext &context, ParsedExpression &expr) {
	if (expr.GetExpressionClass() != ExpressionClass::FUNCTION) {
		ParsedExpressionIterator::EnumerateChildren(
		    expr, [&](ParsedExpression &child) { RespellDecideAliases(context, child); });
		return;
	}
	auto &func = expr.Cast<FunctionExpression>();
	auto entry = Catalog::GetEntry(context, CatalogType::SCALAR_FUNCTION_ENTRY, func.catalog, func.schema,
	                               func.function_name, OnEntryNotFound::RETURN_NULL);
	if (entry &&
	    (entry->type == CatalogType::SCALAR_FUNCTION_ENTRY || entry->type == CatalogType::AGGREGATE_FUNCTION_ENTRY)) {
		auto &function = entry->Cast<FunctionEntry>();
		if (!function.primary_name.empty()) {
			func.written_name = function.name;
			func.function_name = function.primary_name;
		}
	}
	for (auto &child : func.children) {
		RespellDecideAliases(context, *child);
	}
}

//! A volatile function (`random()`) would take a different value each time a clause is read, and the solver reads a
//! clause more than once (its scope checks, its rows, a bound-side reducer), so it is refused where it is written.
//! A value computed once per row in a subquery or CTE is ordinary data.
static void RefuseVolatile(const Expression &expr) {
	// The function's own stability: IsVolatile() is true for every expression above a volatile one too.
	if (expr.GetExpressionClass() == ExpressionClass::BOUND_FUNCTION) {
		auto &function = expr.Cast<BoundFunctionExpression>();
		if (function.function.stability == FunctionStability::VOLATILE) {
			throw BinderException(expr, "a volatile function is not allowed in a DECIDE clause");
		}
	}
	ExpressionIterator::EnumerateChildren(expr, [&](const Expression &child) { RefuseVolatile(child); });
}

DecideDeclarationsBinder::DecideDeclarationsBinder(Binder &binder, ClientContext &context)
    : binder(binder), context(context) {
}

void DecideDeclarationsBinder::BindDeclarations(SelectNode &statement, BoundSelectNode &result) {
	auto &bind_context = binder.bind_context;
	auto &decide = *statement.decide;
	auto &bound = result.decide;
	bound.source_text = decide.text;
	bound.sense = decide.sense;

	// Every declared name, checked and collected before any key resolves, so a key
	// element can be told from a decision declared before or after it.
	case_insensitive_map_t<idx_t> variables;
	for (auto &declaration : decide.variables) {
		auto &name = declaration.name;
		// GetMatchingBinding skips a USING column (its binding is the join's merged column), so a
		// decision named like one has to be asked for separately.
		if (bind_context.GetMatchingBinding(name) || bind_context.GetUsingBinding(name)) {
			throw BinderException(declaration.location, "decision '%s' has the name of a column", name);
		}
		if (!variables.emplace(name, variables.size()).second) {
			throw BinderException(declaration.location, "decision '%s' is declared twice", name);
		}
	}

	DecideSelectNames select_names(bind_context, variables, statement.select_list);
	decide.EnumerateExpressions([&](unique_ptr<ParsedExpression> &expr) { select_names.Replace(expr); });

	DecideBinder decide_binder(binder, context, variables, bound);
	vector<string> names;
	vector<LogicalType> types;
	for (auto &declaration : decide.variables) {
		// `per (): x` is one decision for the query and carries no key scope; `per K: x`
		// is one per class of K; no `per`, or `per row`, is one per result row.
		auto scope = DecideVarScopeInfo::Row();
		if (declaration.scope.per == DecidePer::ALL) {
			scope = DecideVarScopeInfo::Global();
		} else if (declaration.scope.per == DecidePer::KEY) {
			scope = DecideVarScopeInfo::Keyed(decide_binder.BindKeyScope(declaration.scope.key),
			                                  DecideKeyToString(declaration.scope.key));
		}
		scope.declaration = declaration.location;
		bound.variable_scopes.push_back(std::move(scope));
		// An `INT` decision is BIGINT, not INTEGER. Nothing bounds a decision to
		// int32: the solver works in doubles, and an optimum driven by an aggregate
		// row (`SUM(x) <= 5000000000`) has no per-variable bound to inspect here.
		// A narrower column would truncate that answer on readback and hand back a
		// number violating the query's own constraints. BIGINT also matches what
		// DuckDB itself returns for generated integers (`range()`). `BOOL` stays
		// INTEGER — its domain is 0/1, so it cannot overflow, and widening it would
		// change an output column type for no gain.
		types.push_back(declaration.type == DecideVariableType::REAL   ? LogicalType::DOUBLE
		                : declaration.type == DecideVariableType::BOOL ? LogicalType::INTEGER
		                                                               : LogicalType::BIGINT);
		// A BOOL's 0/1 domain is carried by is_boolean_var alone: PhysicalDecide::Finalize applies it to the solver
		// column's bounds, so no SUCH THAT row is synthesized for it.
		bound.is_boolean_var.push_back(declaration.type == DecideVariableType::BOOL);
		bound.variables.push_back(make_uniq<BoundColumnRefExpression>(
		    declaration.name, types.back(), ColumnBinding(result.decide_index, names.size())));
		names.push_back(declaration.name);
	}

	// One spelling per function, before any check below reads a name.
	decide.EnumerateExpressions([&](unique_ptr<ParsedExpression> &expr) { RespellDecideAliases(context, *expr); });
	// Where `when`, `per` and `by` may stand, before anything reads the clauses.
	for (auto &constraint : decide.constraints) {
		decide_binder.ValidateClause(constraint);
	}
	if (decide.objective.body) {
		decide_binder.ValidateClause(decide.objective);
	}
	// This is the only point where cast authorship is still observable. Reject
	// explicit casts over decisions before DECIDE generates any parsed nodes and
	// before DuckDB binding adds its own type-reconciliation casts. SELECT-list
	// expressions are intentionally outside this solver-algebra policy.
	decide.EnumerateExpressions([&](unique_ptr<ParsedExpression> &expr) {
		ValidateDecideNoExplicitDecisionCasts(*expr, variables, bound.source_text);
	});

	bind_context.AddDecideBinding(result.decide_index, names, types);
	decide_binder.BindConstraints(decide.constraints);
	bound.constraint_sources = InitializeConstraintSourceInfo(bound.clauses, bound.source_text, bound.keyed_scopes,
	                                                          result.decide_index, &bound.keys, bound.frames);
	if (decide.objective.body) {
		decide_binder.BindObjective(decide.objective);
	}
	bound.EnumerateExpressions([](unique_ptr<Expression> &expression) { RefuseVolatile(*expression); });
}

} // namespace duckdb
