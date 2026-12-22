#include "duckdb/planner/binder.hpp"
#include "duckdb/planner/decide/decide_tree_nodes.hpp"
#include "duckdb/planner/expression/bound_subquery_expression.hpp"
#include "duckdb/planner/operator/list.hpp"
#include "duckdb/planner/decide/decide_canonicalizer.hpp"
#include "duckdb/planner/decide/decide_product_form.hpp"
#include "duckdb/planner/decide/decide_shape_check.hpp"
#include "duckdb/planner/decide/decide_source_provenance.hpp"
#include "duckdb/planner/query_node/bound_select_node.hpp"
#include "duckdb/planner/expression_iterator.hpp"
#include "duckdb/common/enums/decide.hpp"
#include <functional>

namespace duckdb {

unique_ptr<LogicalOperator> Binder::PlanDecide(BoundSelectNode &statement, unique_ptr<LogicalOperator> root) {
	// Which column refs will be ONE value for the whole query once flattening is
	// done. Canonicalization needs this to tell a legal factor on a reducer
	// (`(SELECT k FROM p) * SUM(x)`) from an illegal one (`weight * SUM(x)`, which
	// has no answer to "which row's weight?"). After PlanSubqueries all three of
	// `weight`, an uncorrelated subquery and a CORRELATED subquery are plain column
	// refs — the flattened subquery is even named "SUBQUERY" — so only correlation
	// information captured HERE separates them, and it exists only before
	// flattening. Hold the owning slots: PlanSubqueries replaces the node in place,
	// so the slot is what survives to be read afterward.
	struct SourceSubquerySlot {
		unique_ptr<Expression> &slot;
		//! Where the subquery was written: flattening replaces the node, and the replacement is the same value.
		optional_idx location;
		//! False for a correlated one, recorded only so a rejection can call it a subquery.
		bool query_wide;
	};
	auto &decide = statement.decide;
	vector<SourceSubquerySlot> subqueries;
	std::function<void(unique_ptr<Expression> &)> collect_subqueries = [&](unique_ptr<Expression> &slot) {
		if (slot->GetExpressionClass() == ExpressionClass::BOUND_SUBQUERY) {
			auto &subquery = slot->Cast<BoundSubqueryExpression>();
			if (subquery.subquery_type == SubqueryType::SCALAR) {
				subqueries.push_back({slot, slot->GetQueryLocation(), !subquery.IsCorrelated()});
			}
			return;
		}
		ExpressionIterator::EnumerateChildren(*slot, collect_subqueries);
	};
	decide.EnumerateExpressions(collect_subqueries);

	// Flatten now, even when this select node is itself being planned inside an
	// outer subquery's flattening. Ordinary clauses tolerate PlanSubqueries'
	// `is_outside_flattened` deferral because nothing reads their expressions
	// again until RecursiveDependentJoinPlanner has peeled the outer subquery.
	// A DECIDE clause does: canonicalization runs a few lines below, in this same
	// function, and copies the clauses -- and copying a
	// BoundSubqueryExpression throws. Deferring here therefore fails any subquery
	// written inside a nested DECIDE, whether that subquery is itself a DECIDE or
	// a plain SELECT. Layer 4's input contract is a subquery-free bound tree, so
	// the flattening is not optional at this point.
	const bool outer_flatten_state = is_outside_flattened;
	is_outside_flattened = true;
	// The clauses, and the data expressions beside them: a `by` key, a frame's order key and its fallback.
	decide.EnumerateExpressions([&](unique_ptr<Expression> &expression) { PlanSubqueries(expression, root); });
	is_outside_flattened = outer_flatten_state;

	// Read back what every scalar subquery became: the value a clause reads in its place, recorded with whether it
	// is one value for the whole query (BoundDecide::computed_values).
	for (auto &subquery : subqueries) {
		subquery.slot->SetQueryLocation(subquery.location);
		DecideComputedValue computed;
		computed.value = subquery.slot->Copy();
		computed.query_wide = subquery.query_wide;
		computed.subquery = true;
		decide.computed_values.push_back(std::move(computed));
	}

	// Canonicalization: the point at which the shape of what the user wrote is decided (decision terms left, data
	// right). Runs here rather than during binding because it needs bound expressions -- a decision
	// variable is exactly a BoundColumnRefExpression on decide_index -- and
	// because it must see the flattened form PlanSubqueries just produced.
	DecideShapeCheck shape_check(context, statement.decide_index, decide);
	shape_check.CheckWritten();
	DecideCanonicalizer canonicalizer(context, statement.decide_index, decide);
	canonicalizer.DefineCounts(decide);
	for (auto &clause : decide.clauses) {
		auto written = clause.body->Copy();
		canonicalizer.CanonicalizeClause(clause);
		if (written->GetExpressionClass() == ExpressionClass::BOUND_COMPARISON) {
			decide.constraint_sources[clause.origin.source_clause_id].canonical_differs =
			    !Expression::Equals(*written, *clause.body);
		}
	}
	// The plan's two layers of the objective, as bound and as canonicalized: the text the user wrote, cut at the
	// parser's OBJECTIVE span, and DeciDB's renderings before and after, which tell whether canonicalization changed
	// it. The first rendering stands in for the text only for a statement built without the parser's text.
	DecideSourceNames objective_names {decide.source_text, decide.keyed_scopes, decide.keys};
	objective_names.decide_index = statement.decide_index;
	objective_names.written = false;
	objective_names.frames = &decide.frames;
	string rendered_objective;
	if (decide.objective.body) {
		rendered_objective = RenderDecideObjective(decide.objective, objective_names);
		if (!decide.source_text.Cut(decide.source_text.tail_start, DecideSpanRole::OBJECTIVE,
		                            decide.written_objective)) {
			decide.written_objective = rendered_objective;
		}
		canonicalizer.CanonicalizeObjective(decide.objective, decide.objective_constant_offset, decide.sense);
	}
	// The algebra of every clause, judged once on the one spelling canonicalization wrote, and before the walks below,
	// which read a comparison that holds a decision.
	shape_check.Check();
	canonicalizer.PlaceFrames(decide);
	canonicalizer.BuildSignatures(decide);
	for (auto &clause : decide.clauses) {
		canonicalizer.VerifyCanonical(clause);
	}
	FinalizeConstraintSourceInfo(decide.clauses, decide.constraint_sources, decide.source_text, decide.keyed_scopes,
	                             statement.decide_index, &decide.keys, decide.frames, decide.computed_values);
	if (decide.objective.body) {
		canonicalizer.VerifyCanonicalObjective(decide.objective);
		// The canonical objective is a minimization; its layer reads in the sense the user wrote, so the flip
		// alone is no difference to show.
		decide.canonical_objective =
		    RenderDecideObjective(decide.objective, objective_names, decide.sense == DecideSense::MAXIMIZE);
		decide.objective_canonical_differs = decide.canonical_objective != rendered_objective;
	}
	auto skip_null_data = [&](unique_ptr<Expression> &expression) {
		canonicalizer.SkipNullData(*expression);
	};
	for (auto &clause : decide.clauses) {
		clause.EnumerateExpressions(skip_null_data);
	}
	decide.objective.EnumerateExpressions(skip_null_data);

	auto decide_op = make_uniq<LogicalDecide>(statement.decide_index, std::move(decide));
	// ABS aux vars, MIN/MAX indicator links and objective types are created by DecideOptimizer (runs after plan
	// creation)
	decide_op->AddChild(std::move(root));
	root = std::move(decide_op);
	return root;
}

} // namespace duckdb
