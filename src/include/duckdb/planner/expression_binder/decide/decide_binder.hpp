//===----------------------------------------------------------------------===//
//                         DuckDB
//
// duckdb/planner/expression_binder/decide/decide_binder.hpp
//
//
//===----------------------------------------------------------------------===//

#pragma once

#include "duckdb/parser/expression/decide_reducer_expression.hpp"
#include "duckdb/planner/expression_binder.hpp"
#include "duckdb/common/enums/decide.hpp"
#include "duckdb/common/exception.hpp" // Required for NotImplementedException
#include "duckdb/planner/operator/decide/logical_decide.hpp"

namespace duckdb {

class BindContext;
class Binder;
class Binding;
class ColumnRefExpression;
class DecideFrameExpression;
class FunctionExpression;

//! The texts several sites raise, one builder each (language/errors.md). Each states what is wrong and stops: the
//! caret names the place, and `q` is a fragment cut from the query.
//!
//! The refusal of a DECIDE that reads a column of an outer query (a LATERAL subquery's or a scalar
//! subquery's outer query): it solves one problem, so it cannot be re-solved per outer row. One message
//! for every way the column is reached.
string OuterQueryColumnMessage(const string &column_name);
//! A decision read where only data may stand: `where` is `when, per and by`, `WHERE`, or `a frame's order key and
//! within`.
string DecisionInDataMessage(const string &decision, const string &where);
//! A call given the wrong number of arguments.
string ArgumentCountMessage(const string &call, idx_t count);
//! A subquery in a clause that is not scalar, or that reads a decision.
string SubqueryNotScalarMessage();
string SubqueryReadsDecisionMessage();
//! Whether `expr` is a decision's bare name: `variables` holds each declared decision, as the user may spell it, with
//! its index.
bool IsVariableExpression(const ParsedExpression &expr, const case_insensitive_map_t<idx_t> &variables);

//! `expr` as a message quotes it: the span of the query the user wrote for it (`text`, which its query location
//! indexes), else, for a node the parser kept no span for, its SQL reprinted.
string DecideWrittenSql(const ParsedExpression &expr, const DecideSourceText &text);

bool ExpressionContainsDecideVariable(const ParsedExpression &expr, const case_insensitive_map_t<idx_t> &variables);

//! Reject a user-written CAST/TRY_CAST/:: whose child contains a DECIDE variable.
//!
//! This must run on the parsed tree before any DECIDE rewrite or binding. After
//! binding, an explicit cast and a cast DuckDB inserted to reconcile types are both
//! BoundCastExpression and authorship can no longer be recovered. Parser-internal
//! casts have no query location and are deliberately ignored here.
void ValidateDecideNoExplicitDecisionCasts(const ParsedExpression &expr, const case_insensitive_map_t<idx_t> &variables,
                                           const DecideSourceText &text);

//! The names the SELECT list gives its expressions, which a DECIDE clause reads as WHERE does (ColumnAliasBinder): a
//! bare name that is no decision, column or relation of the FROM clause stands for its expression. WHERE replaces the
//! name as it binds; a clause is checked on its parsed tree first, so it is replaced there, before any check.
class DecideSelectNames {
public:
	DecideSelectNames(BindContext &bind_context, const case_insensitive_map_t<idx_t> &variables,
	                  const vector<unique_ptr<ParsedExpression>> &select_list);

	//! Replaces each such name in `expr` by a copy of its expression, names inside it included. The copy takes the
	//! name's place in the query, so a message quotes the name as written. A name that reads itself stays, and is not
	//! found. The names inside a subquery or a lambda are its own.
	void Replace(unique_ptr<ParsedExpression> &expr);

private:
	case_insensitive_map_t<const ParsedExpression *> items;
	//! The names whose expressions are being read.
	case_insensitive_set_t open;
};

//! Binds the DECIDE tail's keys, constraints and objective into `decide`, whose keys, key scopes and frames grow as
//! they are read. `variables` holds every declared decision; `decide.variable_scopes` the scope of each.
class DecideBinder : public ExpressionBinder {
public:
	DecideBinder(Binder &binder, ClientContext &context, const case_insensitive_map_t<idx_t> &variables,
	             BoundDecide &decide);

	//! The entry of `decide.keys` for the columns of a key, given its elements as written, created when no key so far
	//! has them. Each resolves against the FROM clause alone, never an outer query: a declared decision is an error;
	//! otherwise it is a column, which compares NULL as SQL's `=` does, else a relation standing for its stored
	//! columns, which compare NULL as a value. INVALID_INDEX for `()`. `key_text` is the key as written.
	idx_t BindKey(const vector<unique_ptr<ParsedExpression>> &key, const string &key_text);
	//! The key scope of `per K: ...`, one per key. A reducer's `per ()` is the empty key: one scope every row belongs
	//! to.
	idx_t BindKeyScope(const vector<unique_ptr<ParsedExpression>> &key);

	//! Where `when`, `per` and `by` may stand, checked on one parsed clause (a constraint or the
	//! objective) before binding. `[when c] [per K]:` stands in front of a clause or
	//! of a SUM/AVG/MIN/MAX/COUNT argument, `by (key)` right after one of them or `norm`; a
	//! condition, a key and a `by` key take data only. A reducer may hold reducers to any depth (§5.5), but not a norm
	//! (D80). Anything else -- a scope inside a condition, a key or an ordinary subquery -- is refused.
	void ValidateClause(const DecideClause &clause);
	//! Binds SUCH THAT into `decide.clauses`: one clause record per row, in the order written.
	void BindConstraints(vector<DecideClause> &constraints);
	//! Binds `[when c] [per ()]: objective` into `decide.objective`: `per ()` is the objective's only key and adds
	//! nothing.
	void BindObjective(DecideClause &objective);

protected:
	//! A column of a clause that its own query does not hold is refused when an outer query does
	//! (ThrowIfOuterColumn); any other missing name keeps DuckDB's error.
	unique_ptr<ParsedExpression> QualifyColumnName(ColumnRefExpression &col_ref, ErrorData &error) override;
	using ExpressionBinder::QualifyColumnName;

	//! An operand of a clause, a number where it reads a decision.
	BindResult BindExpression(unique_ptr<ParsedExpression> &expr_ptr, idx_t depth,
	                          bool root_expression = false) override;
	BindResult BindAggregate(FunctionExpression &aggr, AggregateFunctionCatalogEntry &func, idx_t depth) override;

private:
	//! One node of an operand: a reducer, a frame, `norm` and a subquery by DECIDE's rules, anything else by DuckDB's.
	BindResult BindOperandNode(unique_ptr<ParsedExpression> &expr_ptr, idx_t depth);
	//! Binds `[when c] [per K]: constraint` and appends its rows to `decide.clauses`, each with the scope: a BETWEEN
	//! binds to two comparisons, and an AND to its operands.
	void BindClause(DecideClause &clause);
	//! Binds one row: a comparison or an IN, whose operands BindExpression binds.
	unique_ptr<Expression> BindRow(unique_ptr<ParsedExpression> &row);
	//! `expr`, an operand of a clause, bound; its error is thrown. DuckDB would retry a failed expression in each outer
	//! query, in case it refers to one, and report that retry's error, which knows no DECIDE construct. A clause reads
	//! no outer query (ThrowIfOuterColumn), so its own error is the verdict.
	unique_ptr<Expression> BindOperand(unique_ptr<ParsedExpression> &expr);
	//! A data expression (a `when` condition, a `by` key element, an order key) as plain SQL, past BindExpression's
	//! rules, since it reads no decision.
	unique_ptr<Expression> BindData(unique_ptr<ParsedExpression> &expr);
	//! A `when` condition, a BOOLEAN.
	unique_ptr<Expression> BindCondition(unique_ptr<ParsedExpression> &when);

	//! True when `expr`, a reference to a decision (IsVariableExpression), names a query-wide (`per ()`) one.
	//! A scalar has one solver column, so it needs no reducer to collapse it —
	//! and conversely may not appear inside one on its own.
	bool IsScalarDecideVariable(const ParsedExpression &expr) const;
	//! True when `expr` holds the same value on every input row: every leaf is
	//! either a literal/constant, a subquery that names no per-row decision, or a query-wide
	//! (`per ()`) decision — no data column and no per-row or keyed decision
	//! appears anywhere inside it. A reducer around a row-invariant body has
	//! nothing to reduce over (SUM(cap), SUM(cap1 + cap2)); a reducer whose body
	//! mixes a scalar with row-varying data (SUM(cost * cap)) is not row-invariant
	//! and is legal — the scalar just contributes uniformly to every term.
	bool IsRowInvariantExpression(const ParsedExpression &expr) const;
	//! True when `expr`, or the body of a subquery in it, names a decision that is not query-wide.
	bool ReadsRowDecision(const ParsedExpression &expr) const;

	//! Refuses what no reducer reads, of `call`, SUM, AVG, MIN, MAX or COUNT as written or as a range writes it:
	//! another argument, a body with no rows to reduce.
	void ValidateReducer(const FunctionExpression &call, const string &name) const;
	//! The overload of reducer `func` that takes `children`, over them; its error names `location`.
	unique_ptr<BoundDecideReducerExpression> BindReducerOver(AggregateFunctionCatalogEntry &func,
	                                                         vector<unique_ptr<Expression>> children,
	                                                         const ParsedExpression &location);
	//! Binds `agg([when c] [per K]: e) [BY (key)]`: `agg(e)` with `c` as the aggregate's filter and `K` as the key it
	//! keeps one row of each class by (an exact key scope, tagged like a qualifier; `per ()` is the empty key), then
	//! the `by` key into BoundDecide::keys, named on the reducer by its `by` (none for `BY ()`).
	BindResult BindReducer(DecideReducerExpression &reducer, idx_t depth);
	//! Binds a frame selector (language/guide.md §5.6) to a BoundDecideFrameExpression over its payload, which names
	//! the frame's entry in BoundDecide::frames; the entry holds the order key, the `within` key's columns, the
	//! positions, the fallback and a range's reducer.
	BindResult BindDecideFrame(DecideFrameExpression &frame);
	//! A frame's offset or stride (D77): whole-numbered data, as an INTEGER; null when it is unwritten.
	unique_ptr<Expression> BindFrameCount(unique_ptr<ParsedExpression> &count);
	//! A frame's `else`, a number; null when it is unwritten, or NULL before the query runs (D86).
	unique_ptr<Expression> BindFrameFallback(DecideFrameExpression &frame, const string &fallback_text);
	//! Binds a call: a `norm`, a reducer, or a scalar function.
	BindResult BindFunction(unique_ptr<ParsedExpression> &expr_ptr, idx_t depth);
	//! Binds `norm(e, order[, bound])` to a reducer with no function, which canonicalization or DecideOptimizer
	//! replaces before physical planning. Its body binds as a SUM's does, so a `by (G)` after it reads as on any
	//! reducer.
	BindResult BindNorm(FunctionExpression &function);

	//! One element of a key, into `elements` (BindKey).
	void ResolveKeyElement(const ColumnRefExpression &element, vector<DecideKeyElement> &elements);
	//! Column `column_index` of `binding` as a key element named `name`, registered with the scan.
	DecideKeyElement KeyColumn(Binding &binding, column_t column_index, string name, DecideKeyNullMode null_mode);
	//! Adds the stored columns of `relation`: a relation in a key stands for them.
	void AddRelationColumns(Binding &relation, vector<DecideKeyElement> &elements);

	//! Set while BindData binds.
	bool binding_data = false;
	const case_insensitive_map_t<idx_t> &variables;
	BoundDecide &decide;
};

} // namespace duckdb
