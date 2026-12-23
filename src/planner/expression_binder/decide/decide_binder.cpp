#include "duckdb/planner/expression_binder/decide/decide_binder.hpp"
#include "duckdb/planner/decide/decide_tree_nodes.hpp"
#include "duckdb/planner/expression/bound_aggregate_expression.hpp"
#include "duckdb/planner/expression/bound_cast_expression.hpp"
#include "duckdb/planner/expression/bound_decide_frame_expression.hpp"
#include "duckdb/parser/expression/decide_frame_expression.hpp"
#include "duckdb/common/enums/decide.hpp"
#include "duckdb/parser/expression/function_expression.hpp"
#include "duckdb/parser/expression/cast_expression.hpp"
#include "duckdb/parser/expression/columnref_expression.hpp"
#include "duckdb/parser/expression/constant_expression.hpp"
#include "duckdb/parser/expression/subquery_expression.hpp"
#include "duckdb/parser/keyword_helper.hpp"
#include "duckdb/parser/parsed_expression_iterator.hpp"
#include "duckdb/planner/decide/decide_source_provenance.hpp"
#include "duckdb/planner/expression/bound_columnref_expression.hpp"
#include "duckdb/planner/expression/bound_constant_expression.hpp"
#include "duckdb/planner/expression/bound_reference_expression.hpp"
#include "duckdb/planner/binder.hpp"
#include "duckdb/planner/table_binding.hpp"
#include "duckdb/function/function_binder.hpp"
#include "duckdb/catalog/catalog_entry/aggregate_function_catalog_entry.hpp"
#include "duckdb/catalog/catalog_entry/table_catalog_entry.hpp"
#include "duckdb/catalog/catalog.hpp"
#include "duckdb/execution/expression_executor.hpp"
#include <unordered_set>
#include <algorithm>
#include <cmath>

#include "duckdb/main/client_context.hpp"
#include "duckdb/planner/decide/decide_canonicalizer.hpp"
#include "duckdb/planner/decide/decide_shape_check.hpp"

namespace duckdb {

bool IsVariableExpression(const ParsedExpression &expr, const case_insensitive_map_t<idx_t> &variables) {
	if (expr.GetExpressionClass() != ExpressionClass::COLUMN_REF) {
		return false;
	}
	const auto &colref = expr.Cast<const ColumnRefExpression>();
	// A decision is referenced by its bare name; the declarations binder refuses `D.x`.
	return !colref.IsQualified() && variables.count(colref.GetColumnName()) > 0;
}

string DecideWrittenSql(const ParsedExpression &expr, const DecideSourceText &text) {
	string written;
	if (text.Cut(expr.GetQueryLocation(), DecideSpanRole::EXPR, written)) {
		return written;
	}
	// A node with no span reprints.
	return expr.ToString();
}

//! ParsedExpressionIterator::EnumerateChildren, plus the body (SELECT list, WHERE,
//! FROM, ...) of a subquery, which EnumerateChildren does not enter. A DECIDE nested in
//! the subquery keeps its clauses to itself: its own binder checks them.
static void EnumerateChildrenAndSubqueries(const ParsedExpression &expr,
                                           const std::function<void(const ParsedExpression &child)> &callback) {
	if (expr.GetExpressionClass() == ExpressionClass::SUBQUERY) {
		auto &subquery_expr = expr.Cast<const SubqueryExpression>();
		// const_cast: EnumerateQueryNodeChildren requires non-const but we only read
		ParsedExpressionIterator::EnumerateQueryNodeChildren(
		    const_cast<QueryNode &>(*subquery_expr.subquery->node),
		    [&](unique_ptr<ParsedExpression> &child) { callback(*child); }, [&](TableRef &ref) {},
		    /*decide_clauses=*/false);
	}
	ParsedExpressionIterator::EnumerateChildren(expr, callback);
}

bool ExpressionContainsDecideVariable(const ParsedExpression &expr, const case_insensitive_map_t<idx_t> &variables) {
	bool found = IsVariableExpression(expr, variables);
	EnumerateChildrenAndSubqueries(expr, [&](const ParsedExpression &child) {
		found = found || ExpressionContainsDecideVariable(child, variables);
	});
	return found;
}

void ValidateDecideNoExplicitDecisionCasts(const ParsedExpression &expr, const case_insensitive_map_t<idx_t> &variables,
                                           const DecideSourceText &text) {
	if (expr.GetExpressionClass() == ExpressionClass::CAST) {
		auto &cast = expr.Cast<const CastExpression>();
		// Transformer::TransformTypeCast stamps CAST, TRY_CAST and :: with their
		// source location. CastExpression nodes synthesized by the parser itself
		// (for example for a boolean test) have no location and are not user casts.
		if (cast.GetQueryLocation().IsValid() && ExpressionContainsDecideVariable(*cast.child, variables)) {
			throw BinderException(cast, "'%s' casts a decision", DecideWrittenSql(cast, text));
		}
	}

	// Subquery bodies too, so a correlated decision reference cannot hide an
	// explicit cast inside one.
	EnumerateChildrenAndSubqueries(
	    expr, [&](const ParsedExpression &child) { ValidateDecideNoExplicitDecisionCasts(child, variables, text); });
}

//===--------------------------------------------------------------------===//
// Where when, per and by may stand
//===--------------------------------------------------------------------===//

//! Refuses every `when`, `per` and `by` inside `expr`, subquery bodies included, as not bound
//! there: a `when` condition, a key, a `by` key and an ordinary SQL subquery written in
//! the clause (which is lexed with the clause's keywords) take data only.
static void ValidateNoScopeSpelling(const ParsedExpression &expr) {
	if (expr.GetExpressionClass() == ExpressionClass::DECIDE_REDUCER) {
		auto &reducer = expr.Cast<DecideReducerExpression>();
		if (reducer.has_by) {
			throw NotImplementedException(expr, "'by' inside a subquery is not supported");
		}
		// The outer keyword names the scope: its `per`, else its `when`.
		const char *spelling = reducer.scope.per == DecidePer::KEY   ? "per"
		                       : reducer.scope.per == DecidePer::ALL ? "per ()"
		                       : reducer.scope.per == DecidePer::ROW ? "per row"
		                                                             : "when";
		throw NotImplementedException(reducer.scope.location,
		                              StringUtil::Format("'%s' inside a subquery is not supported", spelling));
	}
	EnumerateChildrenAndSubqueries(expr, [](const ParsedExpression &child) { ValidateNoScopeSpelling(child); });
}

//! `call`, a reducer or a norm, reads a body that holds the same value on every row.
static BinderException NoRowsToReduce(const FunctionExpression &call, const DecideSourceText &text) {
	return BinderException(call, "'%s' is a query-wide decision, so '%s' has no rows to reduce",
	                       DecideWrittenSql(*call.children[0], text), DecideWrittenSql(call, text));
}

//! The kind of the reducer the catalog aggregate `name` is: `count_star` is the COUNT of every row.
static DecideReducerKind ReducerKindOf(const string &name) {
	return name == "count_star" ? DecideReducerKind::COUNT
	                            : EnumUtil::FromString<DecideReducerKind>(StringUtil::Upper(name));
}

//! SUM, AVG, MIN, MAX or COUNT (`count(*)` is parsed as `count_star()`): the reducers a scope may stand inside.
static bool IsDecideAggregateName(const string &name) {
	auto lname = StringUtil::Lower(name);
	return lname == "sum" || lname == "avg" || lname == "min" || lname == "max" || lname == "count" ||
	       lname == "count_star";
}

//! A call a `by` may follow: a reducer, or `norm`, which is lowered onto one and keeps the key (D34, D35).
static bool TakesReducerBy(const ParsedExpression &expr) {
	if (expr.GetExpressionClass() != ExpressionClass::FUNCTION) {
		return false;
	}
	auto &func = expr.Cast<FunctionExpression>();
	return !func.is_operator &&
	       (IsDecideAggregateName(func.function_name) || StringUtil::CIEquals(func.function_name, "norm"));
}

//! The call of a reducer written with a scope or a `by`, else `expr` itself.
static const ParsedExpression &ReducerCall(const ParsedExpression &expr) {
	return expr.GetExpressionClass() == ExpressionClass::DECIDE_REDUCER ? *expr.Cast<DecideReducerExpression>().call
	                                                                    : expr;
}

//! The first reference to a decision in `expr`, subquery bodies included, or null: `when`, `per` and `by` take data.
static optional_ptr<const ParsedExpression> FindDecision(const ParsedExpression &expr,
                                                         const case_insensitive_map_t<idx_t> &variables) {
	if (IsVariableExpression(expr, variables)) {
		return &expr;
	}
	optional_ptr<const ParsedExpression> found;
	EnumerateChildrenAndSubqueries(expr, [&](const ParsedExpression &child) {
		if (!found) {
			found = FindDecision(child, variables);
		}
	});
	return found;
}

//! The first node of `expr`, outside its subqueries, that `matches`, or null.
static optional_ptr<const ParsedExpression> FindNode(const ParsedExpression &expr,
                                                     const std::function<bool(const ParsedExpression &)> &matches) {
	if (matches(expr)) {
		return &expr;
	}
	optional_ptr<const ParsedExpression> found;
	ParsedExpressionIterator::EnumerateChildren(expr, [&](const ParsedExpression &child) {
		if (!found) {
			found = FindNode(child, matches);
		}
	});
	return found;
}

namespace {
//! Where in a clause a node stands, for the placement rules.
struct ScopePlacement {
	const case_insensitive_map_t<idx_t> &variables;
	BindContext &bind_context;
	//! The query's text, which a message quotes.
	const DecideSourceText &text;
	//! Inside a reducer's argument.
	bool in_reducer = false;

	//! Whether `expr` is `D.x`, where D is a relation of the FROM clause and x a decision, which no relation has a
	//! column of the name of. `[catalog.][schema.]D.x` is at most four names; the SQL binder reads the names after the
	//! fourth as struct fields, and a decision has none.
	bool IsQualifiedDecision(const ParsedExpression &expr) const {
		if (expr.GetExpressionClass() != ExpressionClass::COLUMN_REF) {
			return false;
		}
		auto &colref = expr.Cast<ColumnRefExpression>();
		ErrorData error;
		return colref.IsQualified() && colref.column_names.size() <= 4 && variables.count(colref.GetColumnName()) &&
		       bind_context.GetBinding(colref.GetTableName(), error);
	}
};
} // namespace

//! The positions only data may stand in, as a message names them (DecisionInDataMessage).
static const char *const IN_SCOPE = "when, per and by";
static const char *const IN_FRAME = "a frame's offset, order key and within";

//! A `when` condition, a key, a `by` key and a frame's offsets and order key, `where`: data only. They select the rows a
//! scope or a frame reads, so they hold no window function, reducer or frame selector (D80), which read rows not chosen
//! yet, and no `when`, `per` or `by`.
static void ValidateData(const ParsedExpression &expr, const ScopePlacement &placement, const char *where) {
	auto decision = FindDecision(expr, placement.variables);
	if (!decision) {
		// Not in a subquery's body, whose names are its own.
		decision = FindNode(expr, [&](const ParsedExpression &node) { return placement.IsQualifiedDecision(node); });
	}
	if (decision) {
		throw BinderException(*decision, "%s",
		                      DecisionInDataMessage(DecideWrittenSql(*decision, placement.text), where));
	}
	auto window = FindNode(
	    expr, [](const ParsedExpression &node) { return node.GetExpressionClass() == ExpressionClass::WINDOW; });
	if (window) {
		throw BinderException(*window,
		                      "a window function is not allowed in when, per, by or a frame's offset or order key");
	}
	auto reducer = FindNode(expr, [](const ParsedExpression &node) { return TakesReducerBy(ReducerCall(node)); });
	if (reducer) {
		throw BinderException(*reducer, "a reducer is not allowed in when, per, by or a frame's offset or order key");
	}
	auto frame = FindNode(
	    expr, [](const ParsedExpression &node) { return node.GetExpressionClass() == ExpressionClass::DECIDE_FRAME; });
	if (frame) {
		throw BinderException(*frame,
		                      "a frame selector is not allowed in when, per, by, within, an offset or an order key");
	}
	ValidateNoScopeSpelling(expr);
}

//! A frame's payload and fallback are read at one row, so neither holds a reducer or
//! another frame (D80).
static void ValidateFramePayload(const ParsedExpression &expr, const DecideFrameExpression &frame,
                                 const DecideSourceText &text) {
	if (expr.GetExpressionClass() == ExpressionClass::DECIDE_FRAME) {
		throw BinderException(expr, "a frame selector inside '%s' is not allowed", DecideWrittenSql(frame, text));
	}
	if (TakesReducerBy(ReducerCall(expr))) {
		throw BinderException(expr, "a reducer inside '%s' is not allowed", DecideWrittenSql(frame, text));
	}
	ParsedExpressionIterator::EnumerateChildren(
	    expr, [&](const ParsedExpression &child) { ValidateFramePayload(child, frame, text); });
}

static void ValidateFrame(const DecideFrameExpression &frame, const ScopePlacement &placement) {
	for (auto *data : {frame.from_offset.get(), frame.to_offset.get(), frame.stride.get(), frame.order.get()}) {
		if (data) {
			ValidateData(*data, placement, IN_FRAME);
		}
	}
	for (auto &key : frame.within) {
		ValidateData(*key, placement, IN_FRAME);
	}
	for (auto *value : {frame.payload.get(), frame.fallback.get()}) {
		if (value) {
			ValidateFramePayload(*value, frame, placement.text);
			ValidateNoScopeSpelling(*value);
		}
	}
	// A frame reads a decision through its payload: the layers below see a frame's payload,
	// not its fallback, so one whose fallback alone reads a decision is not formulated yet.
	if (frame.fallback && ExpressionContainsDecideVariable(*frame.fallback, placement.variables) &&
	    !ExpressionContainsDecideVariable(*frame.payload, placement.variables)) {
		throw NotImplementedException(*frame.fallback,
		                              "else '%s' reads a decision while the payload reads none, which is not supported",
		                              DecideWrittenSql(*frame.fallback, placement.text));
	}
}

//! `[when c] [per K]:` in front of a clause or a reducer's argument: the key elements and the condition are data.
static void ValidateScope(const DecideScope &scope, const ScopePlacement &placement) {
	for (auto &element : scope.key) {
		ValidateData(*element, placement, IN_SCOPE);
	}
	if (scope.when) {
		ValidateData(*scope.when, placement, IN_SCOPE);
	}
}

static void ValidateScopePlacement(const ParsedExpression &expr, ScopePlacement placement) {
	if (expr.GetExpressionClass() == ExpressionClass::SUBQUERY) {
		ValidateNoScopeSpelling(expr);
		return;
	}
	if (expr.GetExpressionClass() == ExpressionClass::DECIDE_FRAME) {
		ValidateFrame(expr.Cast<DecideFrameExpression>(), placement);
		return;
	}
	if (expr.GetExpressionClass() == ExpressionClass::DECIDE_REDUCER) {
		auto &reducer = expr.Cast<DecideReducerExpression>();
		auto &call = *reducer.call;
		if (reducer.has_by && !TakesReducerBy(call)) {
			throw BinderException(expr, "by (...) does not follow a reducer");
		}
		bool aggregate = call.GetExpressionClass() == ExpressionClass::FUNCTION &&
		                 IsDecideAggregateName(call.Cast<FunctionExpression>().function_name);
		if (!reducer.scope.IsEmpty() && !aggregate) {
			throw BinderException(expr, "when or per inside '%s', which is not a reducer",
			                      DecideWrittenSql(expr, placement.text));
		}
		for (auto &element : reducer.by) {
			ValidateData(*element, placement, IN_SCOPE);
		}
		ValidateScope(reducer.scope, placement);
		ValidateScopePlacement(call, placement);
		return;
	}
	if (expr.GetExpressionClass() != ExpressionClass::FUNCTION) {
		ParsedExpressionIterator::EnumerateChildren(
		    expr, [&](const ParsedExpression &child) { ValidateScopePlacement(child, placement); });
		return;
	}
	auto &func = expr.Cast<const FunctionExpression>();
	bool reducer = TakesReducerBy(func);
	// A reducer over decisions may not stand inside a norm (D80), which has no tree lowering yet; one over data alone
	// is a number. Under an ABS, a POWER or a product with a decision it stays at its written position and the tree
	// lowers it beneath its reader.
	if (StringUtil::CIEquals(func.function_name, "norm") && !func.children.empty() &&
	    FindNode(*func.children[0], [&](const ParsedExpression &node) {
		    return TakesReducerBy(node) && ExpressionContainsDecideVariable(node, placement.variables);
	    })) {
		throw BinderException(expr, "a reducer inside norm is not allowed");
	}
	// A reducer nests in another to any depth (language/guide.md §5.5), a norm aside (D80). One over data alone is a
	// value of its path's group, which the bound-side rewrite computes (RewriteRhsAggregates).
	if (reducer && placement.in_reducer && StringUtil::CIEquals(func.function_name, "norm")) {
		throw BinderException(expr, "norm inside a reducer is not allowed");
	}
	auto inner = placement;
	if (reducer) {
		inner.in_reducer = true;
	}
	for (auto &child : func.children) {
		ValidateScopePlacement(*child, reducer ? inner : placement);
	}
	if (func.filter) {
		ValidateNoScopeSpelling(*func.filter);
	}
}

//! Whether `name`, written unqualified, is a column of the FROM clause. An ambiguous one is still a column, left for
//! the ordinary binder to report.
static bool NamesColumn(BindContext &bind_context, const string &name) {
	if (bind_context.GetUsingBinding(name)) {
		return true;
	}
	for (auto &binding : bind_context.GetBindingsList()) {
		if (binding->HasMatchingBinding(name)) {
			return true;
		}
	}
	return false;
}

DecideSelectNames::DecideSelectNames(BindContext &bind_context, const case_insensitive_map_t<idx_t> &variables,
                                     const vector<unique_ptr<ParsedExpression>> &select_list) {
	for (auto &item : select_list) {
		auto &name = item->GetAlias();
		ErrorData error;
		if (name.empty() || variables.count(name) > 0 || NamesColumn(bind_context, name) ||
		    bind_context.GetBinding(BindingAlias(name), error)) {
			continue;
		}
		// The last of two items with one name, as in DuckDB's WHERE.
		items[name] = item.get();
	}
}

void DecideSelectNames::Replace(unique_ptr<ParsedExpression> &expr) {
	if (expr->GetExpressionClass() == ExpressionClass::LAMBDA) {
		return;
	}
	if (expr->GetExpressionClass() != ExpressionClass::COLUMN_REF) {
		ParsedExpressionIterator::EnumerateChildren(*expr,
		                                            [&](unique_ptr<ParsedExpression> &child) { Replace(child); });
		return;
	}
	auto &reference = expr->Cast<ColumnRefExpression>();
	if (reference.IsQualified()) {
		return;
	}
	auto name = reference.GetColumnName();
	auto entry = items.find(name);
	if (entry == items.end() || !open.insert(name).second) {
		return;
	}
	auto item = entry->second->Copy();
	item->ClearAlias();
	Replace(item);
	open.erase(name);
	// Last, as an item that is itself a name of the list was replaced by its own.
	item->SetQueryLocation(expr->GetQueryLocation());
	expr = std::move(item);
}

void DecideBinder::ValidateClause(const DecideClause &clause) {
	const ScopePlacement placement {variables, binder.bind_context, decide.source_text};
	ValidateScope(clause.scope, placement);
	// Every clause follows the scope rules (D30).
	ValidateScopePlacement(*clause.body, placement);
}

//! Column `column_index` of `binding` as a key column. A base table's goes through
//! GetColumnBinding, which also forces the column into the scan and returns its
//! position there; any other relation's binding is (table index, column).
static ColumnBinding RegisterKeyColumn(Binding &binding, column_t column_index) {
	if (binding.binding_type == BindingType::TABLE) {
		return binding.Cast<TableBinding>().GetColumnBinding(column_index);
	}
	return ColumnBinding(binding.index, column_index);
}

//! Whether column `column_index` of `binding` stores a value per row: false for `rowid`
//! and for a generated column, which a key would only repeat.
static bool IsStoredColumn(Binding &binding, column_t column_index) {
	if (column_index == COLUMN_IDENTIFIER_ROW_ID) {
		return false;
	}
	auto entry = binding.GetStandardEntry();
	if (!entry || entry->type != CatalogType::TABLE_ENTRY) {
		return true;
	}
	return !entry->Cast<TableCatalogEntry>().GetColumn(LogicalIndex(column_index)).Generated();
}

DecideKeyElement DecideBinder::KeyColumn(Binding &binding, column_t column_index, string name,
                                         DecideKeyNullMode null_mode) {
	return DecideKeyElement::Bind(context,
	                              make_uniq<BoundColumnRefExpression>(binding.names[column_index],
	                                                                  binding.types[column_index],
	                                                                  RegisterKeyColumn(binding, column_index)),
	                              std::move(name), null_mode);
}

void DecideBinder::AddRelationColumns(Binding &relation, vector<DecideKeyElement> &elements) {
	for (column_t column_index = 0; column_index < relation.names.size(); column_index++) {
		if (IsStoredColumn(relation, column_index)) {
			// A message quotes the column by its relation: `D.depotID`.
			auto name = KeywordHelper::WriteOptionallyQuoted(relation.GetAlias()) + "." +
			            KeywordHelper::WriteOptionallyQuoted(relation.names[column_index]);
			elements.push_back(KeyColumn(relation, column_index, std::move(name), DecideKeyNullMode::VALUE));
		}
	}
}

//! The relation named by up to three parts: `alias`, `schema.alias`, `catalog.schema.alias`.
static BindingAlias RelationAlias(const vector<string> &parts) {
	switch (parts.size()) {
	case 1:
		return BindingAlias(parts[0]);
	case 2:
		return BindingAlias(parts[0], parts[1]);
	default:
		D_ASSERT(parts.size() == 3);
		return BindingAlias(parts[0], parts[1], parts[2]);
	}
}

//! The column `name` written unqualified, as it binds anywhere else in the query: a USING
//! column means its primary relation's, and after a FULL OUTER JOIN, which has none, the
//! key must say which side it means. Null when no relation has the column.
static optional_ptr<Binding> UnqualifiedColumnBinding(BindContext &bind_context, const ColumnRefExpression &element,
                                                      const DecideSourceText &text) {
	auto &name = element.GetColumnName();
	auto using_set = bind_context.GetUsingBinding(name);
	if (!using_set) {
		return bind_context.GetMatchingBinding(name);
	}
	if (!using_set->primary_binding.IsSet()) {
		throw BinderException(element, "'%s' is merged by FULL OUTER JOIN USING", DecideWrittenSql(element, text));
	}
	ErrorData error;
	return bind_context.GetBinding(using_set->primary_binding, error);
}

string OuterQueryColumnMessage(const string &column_name) {
	return StringUtil::Format("'%s' refers to an outer query", column_name);
}

string DecisionInDataMessage(const string &decision, const string &where) {
	return StringUtil::Format("'%s' is a decision, which %s cannot read", decision, where);
}

string ArgumentCountMessage(const string &call, idx_t count) {
	return StringUtil::Format("'%s' has %llu argument%s", call, count, count == 1 ? "" : "s");
}

string SubqueryNotScalarMessage() {
	return "a subquery in a DECIDE clause is not scalar";
}

string SubqueryReadsDecisionMessage() {
	return "a subquery in a DECIDE clause reads a decision";
}

static string NotAKeyElementMessage(const string &element) {
	return StringUtil::Format("'%s' is not a column or a relation of the FROM clause", element);
}

//! A frame's `else` that is not a number.
static string NotANumberMessage(const string &fallback_text) {
	return StringUtil::Format("else '%s' is not a number", fallback_text);
}

//! Throws the refusal of an outer query's column, naming `column` as written, when `column`, which did not resolve in
//! `binder`'s own query, resolves in an outer one. The outer binders are asked only to qualify the name, as DuckDB's
//! retry does, and bind nothing. A DECIDE clause is rebound in the outer binder by that retry, which knows no DECIDE
//! construct, so the refusal is raised here, at the column, before any retry. A name that resolves nowhere is left to
//! its caller's own "not found".
static void ThrowIfOuterColumn(Binder &binder, const ColumnRefExpression &column) {
	for (auto &outer : binder.GetActiveBinders()) {
		auto probe = column.Copy();
		ErrorData error;
		// The base lookup: an outer DECIDE binder would come back here.
		if (outer.get().ExpressionBinder::QualifyColumnName(probe->Cast<ColumnRefExpression>(), error)) {
			throw BinderException(column, "%s", OuterQueryColumnMessage(column.ToString()));
		}
	}
}

unique_ptr<ParsedExpression> DecideBinder::QualifyColumnName(ColumnRefExpression &col_ref, ErrorData &error) {
	auto qualified = ExpressionBinder::QualifyColumnName(col_ref, error);
	if (!qualified) {
		ThrowIfOuterColumn(binder, col_ref);
	}
	return qualified;
}

// The way SQL resolves the same name: a column (`c`, `R.c`, `S.R.c`, `C.S.R.c`), else a relation (`R`, `S.R`, `C.S.R`).
void DecideBinder::ResolveKeyElement(const ColumnRefExpression &element, vector<DecideKeyElement> &elements) {
	auto &bind_context = binder.bind_context;
	auto &names = element.column_names;
	auto written = DecideWrittenSql(element, decide.source_text);
	if (IsVariableExpression(element, variables)) {
		throw BinderException(element, "%s", DecisionInDataMessage(written, IN_SCOPE));
	}
	ErrorData error;
	optional_ptr<Binding> binding;
	if (names.size() == 1) {
		binding = UnqualifiedColumnBinding(bind_context, element, decide.source_text);
	} else if (names.size() <= 4) {
		binding =
		    bind_context.GetBinding(RelationAlias(vector<string>(names.begin(), names.end() - 1)), names.back(), error);
	}
	if (binding) {
		const auto column_index = binding->GetBindingIndex(names.back());
		if (!IsStoredColumn(*binding, column_index)) {
			throw BinderException(element, "'%s' is not a stored column", written);
		}
		elements.push_back(KeyColumn(*binding, column_index, std::move(written), DecideKeyNullMode::NO_GROUP));
		return;
	}
	auto relation = names.size() <= 3 ? bind_context.GetBinding(RelationAlias(names), error) : nullptr;
	if (!relation) {
		ThrowIfOuterColumn(binder, element);
		throw BinderException(element, "%s", NotAKeyElementMessage(written));
	}
	AddRelationColumns(*relation, elements);
}

idx_t DecideBinder::BindKey(const vector<unique_ptr<ParsedExpression>> &key, const string &key_text) {
	vector<DecideKeyElement> elements;
	for (auto &element : key) {
		// The parser admits names alone; one of the SELECT list may stand for an expression.
		if (element->GetExpressionClass() != ExpressionClass::COLUMN_REF) {
			throw BinderException(*element, "%s",
			                      NotAKeyElementMessage(DecideWrittenSql(*element, decide.source_text)));
		}
		ResolveKeyElement(element->Cast<ColumnRefExpression>(), elements);
	}
	return FindOrCreateDecideKey(std::move(elements), key_text, decide.keys);
}

idx_t DecideBinder::BindKeyScope(const vector<unique_ptr<ParsedExpression>> &key) {
	const auto key_index = BindKey(key, DecideKeyToString(key));
	auto &scopes = decide.keyed_scopes;
	for (idx_t scope_idx = 0; scope_idx < scopes.size(); scope_idx++) {
		if (scopes[scope_idx].key == key_index) {
			return scope_idx;
		}
	}
	KeyedScopeInfo scope_info;
	scope_info.key = key_index;
	scopes.push_back(std::move(scope_info));
	return scopes.size() - 1;
}

//! The relation `element` names when it names no column of the FROM clause: `by (D)`
//! stands for D's stored columns, as `per D` does. Null for a column or an unknown name.
static optional_ptr<Binding> ResolveRelationName(BindContext &bind_context, const ColumnRefExpression &element) {
	auto &names = element.column_names;
	ErrorData error;
	// A column wins, as it does in SQL.
	bool column = false;
	if (names.size() == 1) {
		column = NamesColumn(bind_context, names[0]);
	} else if (names.size() <= 4) {
		column = bind_context.GetBinding(RelationAlias(vector<string>(names.begin(), names.end() - 1)), names.back(),
		                                 error) != nullptr;
	}
	if (column || names.size() > 3) {
		return nullptr;
	}
	return bind_context.GetBinding(RelationAlias(names), error);
}

DecideBinder::DecideBinder(Binder &binder, ClientContext &context, const case_insensitive_map_t<idx_t> &variables,
                           BoundDecide &decide)
    : ExpressionBinder(binder, context), variables(variables), decide(decide) {
}

unique_ptr<Expression> DecideBinder::BindOperand(unique_ptr<ParsedExpression> &expr) {
	ErrorData error;
	BindChild(expr, 0, error);
	if (error.HasError()) {
		error.Throw();
	}
	return std::move(BoundExpression::GetExpression(*expr));
}

unique_ptr<Expression> DecideBinder::BindData(unique_ptr<ParsedExpression> &expr) {
	binding_data = true;
	auto result = BindOperand(expr);
	binding_data = false;
	return result;
}

unique_ptr<Expression> DecideBinder::BindCondition(unique_ptr<ParsedExpression> &when) {
	return BoundCastExpression::AddCastToType(context, BindData(when), LogicalType::BOOLEAN);
}

bool DecideBinder::IsScalarDecideVariable(const ParsedExpression &expr) const {
	// `expr` is a decision reference (IsVariableExpression): a bare column name.
	return decide.variable_scopes[variables.at(expr.Cast<const ColumnRefExpression>().GetColumnName())].IsGlobal();
}

//! Whether `expr`, or a subquery body in it, names a decision that is not query-wide.
bool DecideBinder::ReadsRowDecision(const ParsedExpression &expr) const {
	bool reads = IsVariableExpression(expr, variables) && !IsScalarDecideVariable(expr);
	EnumerateChildrenAndSubqueries(expr, [&](const ParsedExpression &child) { reads |= ReadsRowDecision(child); });
	return reads;
}

bool DecideBinder::IsRowInvariantExpression(const ParsedExpression &expr) const {
	if (expr.GetExpressionClass() == ExpressionClass::SUBQUERY) {
		// A subquery's body is a query of its own, whose tables' columns are not this row's; it varies with the row
		// only through the per-row decisions it names.
		return !ReadsRowDecision(expr);
	}
	if (expr.GetExpressionClass() == ExpressionClass::COLUMN_REF) {
		if (!IsVariableExpression(expr, variables)) {
			return false; // a plain data column varies per row
		}
		return IsScalarDecideVariable(expr); // row/keyed decisions vary; scalars don't
	}
	bool invariant = true;
	ParsedExpressionIterator::EnumerateChildren(expr, [&](const ParsedExpression &child) {
		if (invariant && !IsRowInvariantExpression(child)) {
			invariant = false;
		}
	});
	return invariant;
}

void DecideBinder::ValidateReducer(const FunctionExpression &call, const string &name) const {
	if (name == "count_star") {
		return;
	}
	// A reducer takes one argument: MAX(x, n) and MIN(x, n) are DuckDB's top-n aggregates, which return a list.
	if (call.children.size() != 1) {
		throw BinderException(call, "%s",
		                      ArgumentCountMessage(DecideWrittenSql(call, decide.source_text), call.children.size()));
	}
	// A reducer whose body holds the same value on every row (`sum(y)` over a query-wide `y`) reads one of two ways,
	// once or once per row, which are different problems. A norm and a frame's range reduce as any reducer does.
	if (ExpressionContainsDecideVariable(*call.children[0], variables) && IsRowInvariantExpression(*call.children[0])) {
		throw NoRowsToReduce(call, decide.source_text);
	}
}

unique_ptr<BoundDecideReducerExpression> DecideBinder::BindReducerOver(AggregateFunctionCatalogEntry &func,
                                                                       vector<unique_ptr<Expression>> children,
                                                                       const ParsedExpression &location) {
	vector<LogicalType> types;
	for (auto &child : children) {
		types.push_back(child->return_type);
	}
	ErrorData error;
	FunctionBinder function_binder(binder);
	auto overload = function_binder.BindFunction(func.name, func.functions, types, error);
	if (!overload.IsValid()) {
		error.AddQueryLocation(location);
		error.Throw();
	}
	return make_uniq<BoundDecideReducerExpression>(
	    ReducerKindOf(func.name), function_binder.BindAggregateFunction(
	                                  func.functions.GetFunctionByOffset(overload.GetIndex()), std::move(children)));
}

BindResult DecideBinder::BindAggregate(FunctionExpression &aggr, AggregateFunctionCatalogEntry &func, idx_t depth) {
	// DECIDE clauses only accept SUM, AVG, MIN, MAX, and COUNT as aggregates. Reject anything
	// else (STRING_AGG, BIT_AND, MEDIAN, HISTOGRAM, etc.) at the canonical DuckDB hook,
	// mirroring WhereBinder::UnsupportedAggregateMessage.
	const bool reducer = IsDecideAggregateName(func.name);
	if (reducer) {
		ValidateReducer(aggr, func.name);
	}
	if (!reducer || aggr.filter || aggr.distinct) {
		return BindResult(NotImplementedException(aggr, "'%s' is not supported in a DECIDE clause",
		                                          DecideWrittenSql(aggr, decide.source_text)));
	}
	vector<unique_ptr<Expression>> children;
	for (auto &child : aggr.children) {
		children.push_back(BindOperand(child));
	}
	// Returned directly: no BoundSelectNode holds this aggregate.
	auto result = BindReducerOver(func, std::move(children), aggr);
	result->alias = aggr.alias;
	result->written_name = aggr.written_name;
	return BindResult(std::move(result));
}

BindResult DecideBinder::BindReducer(DecideReducerExpression &reducer, idx_t depth) {
	auto &scope = reducer.scope;
	// Read before the key elements bind in place: the key as the user wrote it, when the parser kept it.
	string key_text;
	if (!decide.source_text.Cut(reducer.GetQueryLocation(), DecideSpanRole::BY, key_text)) {
		key_text = DecideKeyToString(reducer.by);
	}
	auto result = BindFunction(reducer.call, depth);
	if (result.HasError()) {
		return result;
	}
	auto &aggregate = result.expression->Cast<BoundDecideReducerExpression>();
	if (scope.when) {
		aggregate.filter = BindCondition(scope.when);
	}
	// `per row`, the default written out, is one value per row, as without it.
	if (scope.per == DecidePer::ALL || scope.per == DecidePer::KEY) {
		aggregate.per = BindKeyScope(scope.key);
	}
	if (reducer.by.empty()) {
		return result; // no `by`, or `by ()`: every kept row, the default
	}
	// Each element is a data expression, or a relation standing for its stored columns.
	vector<DecideKeyElement> key;
	for (auto &element : reducer.by) {
		if (element->GetExpressionClass() == ExpressionClass::COLUMN_REF) {
			auto relation = ResolveRelationName(binder.bind_context, element->Cast<ColumnRefExpression>());
			if (relation) {
				AddRelationColumns(*relation, key);
				continue;
			}
		}
		auto name = DecideWrittenSql(*element, decide.source_text);
		key.push_back(DecideKeyElement::Bind(context, BindData(element), std::move(name), DecideKeyNullMode::NO_GROUP));
	}
	// Every relation stores a column, so a `by` that lists anything is a key (not INVALID_INDEX).
	aggregate.by = FindOrCreateDecideKey(std::move(key), key_text, decide.keys);
	D_ASSERT(aggregate.by != DConstants::INVALID_INDEX);
	return result;
}

unique_ptr<Expression> DecideBinder::BindFrameFallback(DecideFrameExpression &frame, const string &fallback_text) {
	if (!frame.fallback) {
		return nullptr;
	}
	// Read before the fallback binds in place.
	auto location = frame.fallback->GetQueryLocation();
	auto fallback = BindOperand(frame.fallback);
	// The fallback stands in for the payload at a missing position: a number, as the
	// payload is a number to the model.
	auto &type = fallback->return_type;
	if (!type.IsNumeric() && type.id() != LogicalTypeId::BOOLEAN && type.id() != LogicalTypeId::SQLNULL) {
		throw BinderException(location, "%s", NotANumberMessage(fallback_text));
	}
	// A fallback that is NULL before the query runs is the default, `else NULL` (D86): a
	// missing position selects nothing.
	Value value;
	if (fallback->IsFoldable() && ExpressionExecutor::TryEvaluateScalar(context, *fallback, value) && value.IsNull()) {
		return nullptr;
	}
	return fallback;
}

unique_ptr<Expression> DecideBinder::BindFrameCount(unique_ptr<ParsedExpression> &count) {
	if (!count) {
		return nullptr;
	}
	auto text = DecideWrittenSql(*count, decide.source_text);
	auto location = count->GetQueryLocation();
	auto bound = BindData(count);
	if (bound->return_type.id() != LogicalTypeId::SQLNULL && !DecideTypeIsWholeNumbered(bound->return_type)) {
		throw BinderException(location, "'%s' in a frame is not a whole number", text);
	}
	// 32 bits: a position plus or less an offset stays inside the 64 bits positions are counted in.
	return BoundCastExpression::AddCastToType(context, std::move(bound), LogicalType::INTEGER);
}

BindResult DecideBinder::BindDecideFrame(DecideFrameExpression &frame) {
	// Read before the parts bind in place. ValidateClause has already held the order key and the within key to data,
	// and the payload and fallback to one row each.
	auto &source_text = decide.source_text;
	DecideFrameSpec spec;
	spec.range = frame.IsRange();
	spec.from = frame.from;
	spec.to = frame.to;
	spec.all = frame.all;
	spec.descending = frame.descending;
	spec.cyclic = frame.cyclic;
	spec.text = DecideWrittenSql(frame, source_text);
	spec.spelling = frame.ToString();
	// None where the query text holds no span for the frame (a table macro's tail).
	spec.location = DecideSpanLocation(source_text, frame.GetQueryLocation());
	spec.order_name = DecideWrittenSql(*frame.order, source_text);
	auto payload_text = DecideWrittenSql(*frame.payload, source_text);
	auto fallback_text = frame.fallback ? DecideWrittenSql(*frame.fallback, source_text) : string();
	// The fallback's own place, which its refusals point at.
	auto fallback_location = frame.fallback ? frame.fallback->GetQueryLocation() : optional_idx();
	spec.from_offset = BindFrameCount(frame.from_offset);
	spec.to_offset = BindFrameCount(frame.to_offset);
	spec.stride = BindFrameCount(frame.stride);

	auto name = StringUtil::Lower(frame.reducer);
	if (spec.range) {
		if (!IsDecideAggregateName(name)) {
			throw NotImplementedException(frame, "a range frame reducing with '%s' is not supported", frame.reducer);
		}
		vector<unique_ptr<ParsedExpression>> arguments;
		arguments.push_back(std::move(frame.payload));
		FunctionExpression call(name, std::move(arguments));
		call.SetQueryLocation(frame.GetQueryLocation());
		ValidateReducer(call, name);
		frame.payload = std::move(call.children[0]);
	}
	// The frame reads its payload where it selects a row and its fallback at a missing position, so both take a type
	// that holds both: `else 0.5` over a whole-numbered payload is 0.5 there, and a range sums it.
	vector<unique_ptr<Expression>> children;
	children.push_back(BindOperand(frame.payload));
	auto fallback = BindFrameFallback(frame, fallback_text);
	if (fallback) {
		auto &payload_type = children[0]->return_type;
		LogicalType common;
		if (!LogicalType::TryGetMaxLogicalType(context, payload_type, fallback->return_type, common)) {
			throw BinderException(fallback_location, "else '%s' and the payload '%s' have no common type",
			                      fallback_text, payload_text);
		}
		children[0] = BoundCastExpression::AddCastToType(context, std::move(children[0]), common);
	}
	auto value_type = children[0]->return_type;
	if (spec.range) {
		auto &func = Catalog::GetEntry<AggregateFunctionCatalogEntry>(context, SYSTEM_CATALOG, DEFAULT_SCHEMA, name);
		auto reducer = BindReducerOver(func, std::move(children), frame);
		children = std::move(reducer->children);
		// The frame holds what the reducer reads; its record holds the reducer, over those positions.
		vector<unique_ptr<Expression>> positions;
		for (idx_t i = 0; i < children.size(); i++) {
			positions.push_back(make_uniq<BoundReferenceExpression>(children[i]->return_type, i));
		}
		value_type = reducer->return_type;
		spec.reducer = reducer->kind;
		spec.reduce = make_uniq<BoundAggregateExpression>(*reducer->function, std::move(positions), nullptr,
		                                                  std::move(reducer->bind_info), AggregateType::NON_DISTINCT);
		spec.reduce->return_type = value_type;
	}
	if (fallback) {
		// The type read, which a range's overload may have widened the payload to (`sum` of a FLOAT reads a DOUBLE).
		spec.fallback = BoundCastExpression::AddCastToType(context, std::move(fallback), children[0]->return_type);
	}

	// The order key binds as plain SQL, as a `when` condition does.
	spec.order = BindData(frame.order);
	// A frame orders peers as ORDER BY does (D74): under the key's collation, or the session's default where it has
	// none, settled here as a bound ORDER BY's and a key's are.
	unique_ptr<Expression> collated = make_uniq<BoundReferenceExpression>(spec.order->return_type, 0U);
	if (ExpressionBinder::PushCollation(context, collated, spec.order->return_type)) {
		spec.order_collation = std::move(collated);
	}
	// The within key resolves as a per key does -- columns, and relations standing for theirs -- into the key table,
	// so a row whose written `within` column is NULL is in no timeline (D5, D75). Messages name its elements and the
	// order key as written (DecideFrameSpec::timeline_names, order_name).
	vector<string> within_text;
	for (auto &element : frame.within) {
		within_text.push_back(DecideWrittenSql(*element, source_text));
	}
	spec.within_key = BindKey(frame.within, StringUtil::Join(within_text, ", "));

	auto node = make_uniq<BoundDecideFrameExpression>(std::move(value_type), decide.frames.size(), std::move(children));
	decide.frames.push_back(std::move(spec));
	return BindResult(std::move(node));
}

//! The order and bound `norm(e, order[, bound])` writes.
static DecideNorm ReadNorm(const FunctionExpression &function, const DecideSourceText &text) {
	auto &arguments = function.children;
	if (arguments.size() < 2 || arguments.size() > 3) {
		throw BinderException(function, "%s", ArgumentCountMessage(DecideWrittenSql(function, text), arguments.size()));
	}
	auto &order_argument = *arguments[1];
	if (order_argument.GetExpressionClass() != ExpressionClass::CONSTANT) {
		throw BinderException(order_argument, "the order of '%s' is not a constant", DecideWrittenSql(function, text));
	}
	auto &value = order_argument.Cast<ConstantExpression>().value;
	const bool text_order = value.type().id() == LogicalTypeId::VARCHAR;
	const auto name = text_order ? StringUtil::Lower(StringValue::Get(value)) : string();
	const auto number = value.type().IsNumeric() ? value.GetValue<double>() : -1.0;
	DecideNorm norm;
	if (name == "inf" || name == "infinity" || name == "max") {
		norm.order = DecideNorm::Order::INF;
	} else if (number == 0.0) {
		norm.order = DecideNorm::Order::L0;
	} else if (number == 1.0) {
		norm.order = DecideNorm::Order::L1;
	} else if (number == 2.0) {
		norm.order = DecideNorm::Order::L2;
	} else {
		throw NotImplementedException(order_argument, "norm order '%s' is not supported",
		                              text_order ? StringValue::Get(value) : DecideWrittenSql(order_argument, text));
	}
	if (arguments.size() == 2) {
		return norm;
	}
	auto &bound = *arguments[2];
	if (norm.order != DecideNorm::Order::L0) {
		throw BinderException(bound, "only norm order 0 takes a bound");
	}
	if (bound.GetExpressionClass() != ExpressionClass::CONSTANT ||
	    !(bound.Cast<ConstantExpression>().value.GetValue<double>() > 0.0)) {
		throw BinderException(bound, "the bound of '%s' is not a positive constant", DecideWrittenSql(function, text));
	}
	norm.bound = bound.Cast<ConstantExpression>().value.GetValue<double>();
	return norm;
}

BindResult DecideBinder::BindNorm(FunctionExpression &function) {
	auto &text = decide.source_text;
	auto norm = ReadNorm(function, text);
	// A norm reduces as any reducer does: its body has rows to reduce.
	auto &written_body = *function.children[0];
	if (ExpressionContainsDecideVariable(written_body, variables) && IsRowInvariantExpression(written_body)) {
		throw NoRowsToReduce(function, text);
	}
	auto body_text = DecideWrittenSql(written_body, text);
	auto body_location = written_body.GetQueryLocation();
	auto body = BindOperand(function.children[0]);
	if (!body->return_type.IsNumeric()) {
		throw BinderException(body_location, "'%s' is not a number", body_text);
	}
	// The norm's value is its definition's, which what reads it binds to. Its type needs only the body's: a body
	// holding a subquery cannot be copied until planning has run.
	auto type =
	    DecideNormDefinition(context, make_uniq<BoundReferenceExpression>(body->return_type, 0U), norm)->return_type;
	vector<unique_ptr<Expression>> children;
	children.push_back(std::move(body));
	auto marker = make_uniq<BoundDecideReducerExpression>(DecideReducerKind::NORM, std::move(type), nullptr,
	                                                      std::move(children), nullptr, nullptr);
	marker->norm = norm;
	marker->alias = function.alias;
	return BindResult(std::move(marker));
}

BindResult DecideBinder::BindFunction(unique_ptr<ParsedExpression> &expr_ptr, idx_t depth) {
	auto &function = expr_ptr->Cast<FunctionExpression>();
	// NORM is DECIDE syntax, not a catalog function.
	if (!function.is_operator && StringUtil::CIEquals(function.function_name, "norm")) {
		return BindNorm(function);
	}
	// Check if this is an aggregate function
	QueryErrorContext error_context(expr_ptr->GetQueryLocation());
	auto &catalog_entry = *GetCatalogEntry(CatalogType::SCALAR_FUNCTION_ENTRY, function.catalog, function.schema,
	                                       function.function_name, OnEntryNotFound::THROW_EXCEPTION, error_context);

	if (catalog_entry.type == CatalogType::AGGREGATE_FUNCTION_ENTRY) {
		// It's an aggregate function, bind it using our custom aggregate logic
		return BindAggregate(function, catalog_entry.Cast<AggregateFunctionCatalogEntry>(), depth);
	}
	return ExpressionBinder::BindExpression(expr_ptr, depth);
}

BindResult DecideBinder::BindExpression(unique_ptr<ParsedExpression> &expr_ptr, idx_t depth, bool root_expression) {
	if (binding_data || depth > 0) {
		return ExpressionBinder::BindExpression(expr_ptr, depth, root_expression);
	}
	if (!ExpressionContainsDecideVariable(*expr_ptr, variables)) {
		return BindOperandNode(expr_ptr, depth);
	}
	// Read before the node binds in place.
	auto text = DecideWrittenSql(*expr_ptr, decide.source_text);
	auto location = expr_ptr->GetQueryLocation();
	auto result = BindOperandNode(expr_ptr, depth);
	if (result.HasError()) {
		return result;
	}
	if (result.expression->GetExpressionClass() == ExpressionClass::BOUND_CONSTANT) {
		// DuckDB folded the node, and the decisions it read are gone: a value is data (`typeof(x)`), and a NULL
		// argument made the whole NULL.
		if (result.expression->Cast<BoundConstantExpression>().value.IsNull()) {
			throw BinderException(location, "'%s' is NULL whatever the decisions are", text);
		}
	} else if (!result.expression->return_type.IsNumeric()) {
		// The model computes with numbers: not with a truth value (`x <= (x > 1)`), a text or a list.
		throw BinderException(location, "'%s' reads a decision and is not a number", text);
	}
	return result;
}

BindResult DecideBinder::BindOperandNode(unique_ptr<ParsedExpression> &expr_ptr, idx_t depth) {
	auto &expr = *expr_ptr;
	switch (expr.GetExpressionClass()) {
	case ExpressionClass::FUNCTION:
		return BindFunction(expr_ptr, depth);
	case ExpressionClass::DECIDE_REDUCER:
		// ValidateClause has already refused a scope on anything but a reducer, and a `by` after anything
		// but a reducer.
		return BindReducer(expr.Cast<DecideReducerExpression>(), depth);
	case ExpressionClass::DECIDE_FRAME:
		return BindDecideFrame(expr.Cast<DecideFrameExpression>());
	case ExpressionClass::WINDOW:
		return BindUnsupportedExpression(expr, depth, "a window function is not allowed in a DECIDE clause");
	case ExpressionClass::SUBQUERY:
		// Standard binding handles both correlated and uncorrelated scalar subqueries.
		// Uncorrelated: PlanSubqueries evaluates them as cross-joined scalars.
		// Correlated: PlanSubqueries decorrelates them into joins, producing
		//             per-row values that the DECIDE operator evaluates normally.
		if (expr.Cast<SubqueryExpression>().subquery_type != SubqueryType::SCALAR) {
			return BindResult(BinderException(expr, "%s", SubqueryNotScalarMessage()));
		}
		if (ExpressionContainsDecideVariable(expr, variables)) {
			return BindResult(BinderException(expr, "%s", SubqueryReadsDecisionMessage()));
		}
		break;
	default:
		// In what shape a clause reads a decision is judged on the bound tree after canonicalization
		// (DecideShapeCheck): a CASE over a decision binds as SQL here.
		break;
	}
	return ExpressionBinder::BindExpression(expr_ptr, depth);
}

} // namespace duckdb
