//===----------------------------------------------------------------------===//
//                         DeciDB
//
// src/optimizer/decide/decide_rewrite_square.cpp
//
// The square lift: a square of shared decisions read through a helper, for a backend that declares no singular
// quadratic. See decide_optimizer.cpp.
//
//===----------------------------------------------------------------------===//
#include "duckdb/optimizer/decide/decide_optimizer.hpp"

#include "duckdb/common/enums/decide.hpp"
#include "duckdb/decidb/solver/solver_registry.hpp"
#include "duckdb/optimizer/decide/decide_optimizer_internal.hpp"
#include "duckdb/optimizer/optimizer.hpp"
#include "duckdb/planner/decide/decide_canonicalizer.hpp"
#include "duckdb/planner/decide/decide_product_form.hpp"
#include "duckdb/planner/decide/decide_term_split.hpp"
#include "duckdb/planner/decide/decide_tree_terms.hpp"
#include "duckdb/planner/expression_iterator.hpp"
#include "duckdb/planner/operator/decide/logical_decide.hpp"

#include <algorithm>

namespace duckdb {

using namespace decide_rewrite; // NOLINT: internal DECIDE rewrite helpers

// ---------------------------------------------------------------------------
// The square lift (a residual variable)
// ---------------------------------------------------------------------------
//
// A square of a linear form over two or more decisions puts a rank-one block in Q (`POWER(y - a - b*c, 2)` couples a
// and b), which a backend that declares no `singular_quadratic` answers wrong, so the model-class gate refuses it. A
// least-squares fit over parameters shared by rows is that shape. Where the chosen backend declares none, each such
// square of the objective is read through a residual: a helper decision `z` defined by the row `z = e`, so the
// objective squares one decision and Q is diagonal. This is how a conic modeller canonicalizes `sum_squares(A x - b)`
// (CVXPY's residual variable), and the same definition PrepareDefinitionFunctions makes for a reducer's non-linear
// body (DecideHelperKind::DEFINITION with `=`): the call stays where it is written and names the definition, which the
// term splitter, the tree and the emitter read as the helper. The model-class gate then reads the square of one
// decision and admits it.
//
// Only a square whose decisions are all shared by rows (query-wide or keyed) is lifted. A square that reads a row
// decision keeps the gate's refusal: its rewrite keeps the flat valley of each row's optimum, the segment of row
// values one residual allows, and the backend fails on it. A frame read is another row's instance, and a term the
// splitter does not open has no decision to judge, so neither is lifted.
//
// The helper has one instance per instance of the scopes the form reads (ScopeOf): per row when the form reads a row
// value, as a fit's residual does; per class when it reads only keyed decisions and constants. It is continuous, so it
// adds no integral column, and signed, so it has no floor. The square's weight stays outside the form, so the gate
// still reads its sign: a square that is non-convex or beside a whole-number value is refused as before.
//
// Only the objective is lifted: `singular_quadratic` is a class of the objective, and a square in a constraint is a
// quadratic constraint, which such a backend takes in no form.

namespace {

//! Whether `form`, the base of a square, reads two or more decisions, every one of them shared by rows. A term the
//! splitter does not open, a frame's included, names no decision (DecideSplitTerm::var_a) and is not shared.
bool ReadsSharedDecisionsOnly(const DecideTermSplitter &splitter, const LogicalDecide &decide, const Expression &form) {
	vector<DecideSplitTerm> terms;
	splitter.Split(form, 1, terms);
	const auto &scopes = decide.bound.variable_scopes;
	vector<idx_t> decisions;
	for (auto &term : terms) {
		if (term.IsConstant()) {
			continue;
		}
		if (term.var_a >= scopes.size() || !(scopes[term.var_a].IsGlobal() || scopes[term.var_a].IsKeyed())) {
			return false;
		}
		if (std::find(decisions.begin(), decisions.end(), term.var_a) == decisions.end()) {
			decisions.push_back(term.var_a);
		}
	}
	return decisions.size() >= 2;
}

class SquareLift {
public:
	SquareLift(ClientContext &context, LogicalDecide &decide)
	    : context(context), decide(decide), splitter(context, decide),
	      canonicalizer(context, decide.decide_index, decide.bound) {
	}

	//! Lifts every square of shared decisions under `expr`, read on `rows` (null for every row). Returns whether any
	//! was.
	bool Walk(Expression &expr, const Expression *rows) {
		// A term of a reducer with its own `when` reads only the rows that `when` keeps.
		unique_ptr<Expression> reducer_rows;
		if (expr.GetExpressionClass() == ExpressionClass::BOUND_DECIDE_REDUCER) {
			auto &reducer = expr.Cast<BoundDecideReducerExpression>();
			if (reducer.filter) {
				reducer_rows = DecideRowsKeptByBoth(rows, reducer.filter.get());
				rows = reducer_rows.get();
			}
		}
		if (!IsDecideProductNode(context, expr, decide.decide_index)) {
			bool lifted = false;
			ExpressionIterator::EnumerateChildren(expr, [&](Expression &child) { lifted |= Walk(child, rows); });
			return lifted;
		}
		// A product in the one spelling: a square is a factor of power 2, whose base the shape check keeps linear. Any
		// other factor may hold a reducer with a square of its own.
		bool lifted = false;
		for (auto &factor : ReadDecideProduct(context, expr, decide.decide_index).factors) {
			// The factor is borrowed from `expr`, which this walk holds to rewrite.
			auto &base = const_cast<Expression &>(*factor.base);
			if (factor.power == 2 && ReadsSharedDecisionsOnly(splitter, decide, base)) {
				Lift(base, rows);
				lifted = true;
			} else {
				lifted |= Walk(base, rows);
			}
		}
		return lifted;
	}

private:
	//! `form` read through a helper decision `z` defined by `z = form` on `rows`.
	void Lift(Expression &form, const Expression *rows) {
		const string text = RenderForPlan(form, decide);
		const auto scope = ScopeOf(decide, canonicalizer, form);
		const auto name = string(BODY_NAME_PREFIX) + to_string(decide.helper_definitions.size()) + "__";
		const idx_t helper = AddAuxiliaryDecision(decide, name, LogicalType::DOUBLE, false, scope, text);
		const auto clause = decide.bound.objective.origin.source_clause_id;
		AddRewriteAccount(decide, clause, LogicalDecide::RewriteAccount::Kind::BODY_EQUAL, text);

		auto definition = make_uniq<DecideBodyDefinition>();
		definition->helper = helper;
		definition->relation = ExpressionType::COMPARE_EQUAL;
		definition->body = form.Copy();
		definition->when = rows ? rows->Copy() : nullptr;
		definition->origin = DecideRowOrigin::OfClause(clause);
		decide.helper_definitions.push_back(std::move(definition));
		decide.NameDefinition(form, decide.helper_definitions.size() - 1);
	}

	ClientContext &context;
	LogicalDecide &decide;
	DecideTermSplitter splitter;
	DecideCanonicalizer canonicalizer;
};

} // namespace

void DecideOptimizer::LiftSharedSquares(LogicalDecide &decide) {
	if (!decide.bound.objective.body ||
	    SolverRegistry::Find(decide.solver_backend_name).ModelClasses().singular_quadratic) {
		return;
	}
	SquareLift lift(optimizer.context, decide);
	if (lift.Walk(*decide.bound.objective.body, decide.bound.objective.scope.when.get())) {
		// The objective's squares now name their definitions: it goes back through the boundary, as any rewrite of
		// it does.
		decide.SetObjective(optimizer.context, std::move(decide.bound.objective));
	}
}

} // namespace duckdb
