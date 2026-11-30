#pragma once

#include <functional>

#include "duckdb/common/common.hpp"
#include "duckdb/optimizer/decide/direct/direct_bound_reader.hpp"
#include "duckdb/optimizer/decide/direct/direct_plan_fragments.hpp"
#include "duckdb/optimizer/decide/direct/direct_rule.hpp"
#include "duckdb/planner/column_binding.hpp"

namespace duckdb {

class Optimizer;

//! The reading and the plan frame of a problem over the pairs of a cross product, each side's classes summed per
//! `per` key and the pairs priced by a cost of one position of each side (O1 and O2). The rules differ in the right
//! side of their two constraints, the decision's domain, the costs they admit and what they compute on each side's
//! rows; the rest is here.

//! One side of the cross product: the key its constraint classes the pairs by, and the column of that key the cost
//! reads.
struct DirectPairSide {
	//! The key's columns in key order, as the source has them. A relation key names every column of its relation, so
	//! its classes are the distinct rows of the side.
	vector<ColumnBinding> key;
	//! The key's column types, and how the join to the classes compares them (a NULL is a value of a relation).
	DirectClassKey class_key;
	//! The position column the cost reads and its type. The key determines it: it is a column of the key, or the key
	//! holds a key of the position's table.
	ColumnBinding position;
	LogicalType position_type;
	//! The constraint of the side, as an index into the clauses read.
	idx_t clause = 0;
};

//! What DirectReadPairs proved: two constraints `per K: SUM(x) by (K) = <right side>`, one of each side, and the
//! objective one `SUM(k * cost * x)`, its cost `ABS(a - b)` or `POWER(a - b, 2)` (a distance) or `a * b` of one
//! position of each side. The right sides, the decision and the direction are the rule's to prove.
struct DirectPairs {
	DirectPairSide left;
	DirectPairSide right;
	//! The written coefficient `k * cost` of the decision and the part's own sign and factor, which the plan evaluates
	//! on every pair as the solver does.
	DirectLinearPart cost;
	//! True for a distance, false for a product.
	bool distance = false;
	//! The sign of the constant factors of the minimized cost (`k`'s): a distance of negative weight is maximized.
	int sign = 1;
	//! The row checks the plan makes on every pair (DirectApplicabilityCondition::checks_on_pairs), copies of
	//! LogicalDecide::value_checks; empty for a rule that leaves them to the rule driver.
	vector<unique_ptr<Expression>> checks;
};

//! Reads a source that is a cross product whose two constraints sum the one decision per a class of each side, and
//! whose objective is one cost of a position of each side. False when the problem is not of that shape:
//! - each constraint is `per K: SUM(x) by (K) = <right side>` with no `when`, the same key on `per` and `by`, every
//!   element of the key a column of one side (one that may hold NULL only when it stands for a relation), and the two
//!   keys on different sides;
//! - the objective is one plain `SUM(k * cost * x)`, with no `when`, `k` folding to a constant;
//! - the positions hold no NULL (DirectSourceFacts::not_null) and each side's key determines its position.
//! `clauses` are the clauses read.
bool DirectReadPairs(ClientContext &context, const LogicalDecide &decide, const DirectSourceFacts &source,
                     vector<DirectClause> &clauses, DirectPairs &pairs);

//! The numeric column `expression` names, looking through the casts that cannot fail to NULL. Null for anything else.
const BoundColumnRefExpression *DirectPairColumnOf(const Expression &expression);

//! Whether the side's key fixes `column` on every row of a class: it is a column of the key, or the key holds a key
//! of the column's table.
bool DirectPairDetermines(const DirectSourceFacts &source, const DirectPairSide &side, ColumnBinding column);

//! A window over one side's `rows` that orders the side's classes: by position (greatest first when `descending`),
//! then every other column of the key, so the rows of one class are peers and the rows of two classes are not. The key
//! determines the position, so the rows that agree on the key agree on it. The window computes the ranking functions
//! `types` in that order, as the columns of the window `index`.
unique_ptr<LogicalOperator> DirectPairClassOrder(Optimizer &optimizer, const DirectPairSide &side, bool descending,
                                                 const vector<ExpressionType> &types, unique_ptr<LogicalOperator> rows,
                                                 idx_t index);

//! Builds the plan of a pair problem as a hand plan does (eager aggregation, applied to windows): the work whose keys
//! come from one side runs on that side's own rows, below the cross product, and the pairs are formed once.
//! `reader` hands back DECIDE's own cross product (`source_reads = 1`); each side gets its own reader, which reads the
//! side's rows twice, once for the checks on every pair (the verdict gates the left side: verify, then stream) and once
//! for `side`. The checks on a pair are the rule's row checks (`pairs.checks`), in the solver's order, then the check
//! of the written coefficient `pairs.cost`. A check is made on the pairs, as the solver makes it, so a side with no
//! rows leaves nothing to check on the other. The right reader is finished outermost, because the left side's
//! verdict reads the right side's copy.
//! - `side` builds one side's plan over its rows, whose columns are the side's own bindings and types, as the
//!   projection `index`; `left` says which side it is.
//! - `assign` builds the substitute over DECIDE's cross-product node, whose children are now the two side plans
//!   (`left` and `right` are their projections' indexes); the first `left_width` source columns are the left side's.
using DirectPairSidePlan = std::function<unique_ptr<LogicalOperator>(unique_ptr<LogicalOperator> rows, bool left,
                                                                     const vector<ColumnBinding> &columns,
                                                                     const vector<LogicalType> &types, idx_t index)>;
using DirectPairAssign =
    std::function<DirectSubstitute(unique_ptr<LogicalOperator> pairs, idx_t left, idx_t right, idx_t left_width)>;
DirectSubstitute DirectBuildPairs(DirectSourceReader &reader, Optimizer &optimizer, const DirectPairs &pairs,
                                  const DirectPairSidePlan &side, const DirectPairAssign &assign);

} // namespace duckdb
