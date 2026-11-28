#pragma once

#include "duckdb/common/common.hpp"
#include "duckdb/optimizer/decide/direct/direct_bound_reader.hpp"
#include "duckdb/optimizer/decide/direct/direct_plan_fragments.hpp"
#include "duckdb/planner/column_binding.hpp"

namespace duckdb {

class LogicalOperator;
class Optimizer;

//! A budget priced over separable squares (R3): items, each a decision on a row, with a box per item, one budget
//! `L <= SUM(a*x) <= U` over them (DirectReadBudget), and an objective that orients on every row as minimize
//! `K*x^2 + b*x` in each decision, with one constant K > 0 per decision. Every row keeps every square, so no item is
//! free inside the budget, and every item's continuous answer is unique.
struct DirectPricedProblem {
	DirectBudget budget;
	//! Each decision's box before any per-row bound, and the per-row clauses the plan evaluates; a clause names the
	//! decision it bounds.
	DirectBoundReading bounds;
	vector<DirectQuadraticPart> parts;
	//! The objective as a message names it: a number computed from it past a DOUBLE names it.
	DecideClauseRef objective_written;
	//! The decisions are whole-numbered (R2), with whole box ends: the class plan rounds each budget limit to the whole
	//! numbers the sum can take, the unpriced answer of an item is its whole-numbered minimum, and DirectPriceRows
	//! floors each answer at the price and says which units are still owed (DirectPricedRows).
	bool whole = false;
};

//! Reads `objective` into `problem.parts`: `SUM` parts of linear terms, per-row constants and exactly one square per
//! decision, on every row and convex. The squares are what keep a priced budget apart from R1, which reads linear
//! terms alone. A row without the square has no curvature and its spend jumps at one price, which a priced budget does
//! not cover (R3's D3). Each square's factor `k * w^2` is one positive constant (R3's D4), so every row has the same
//! curvature K in the square's decision.
bool DirectReadPricedObjective(const LogicalDecide &decide, const DirectObjective &objective, ClientContext &context,
                               DirectPricedProblem &problem);

//! The class plan of a priced budget over the first read `rows` (DirectPriceRows reads the second): the group key's
//! columns, then the group's price, for whole decisions the group's whole-number target T, and whether its checks
//! held, one row per group.
unique_ptr<LogicalOperator> DirectPriceClasses(const DirectPricedProblem &problem, Optimizer &optimizer,
                                               const vector<ColumnBinding> &source_bindings,
                                               const vector<LogicalType> &source_types,
                                               unique_ptr<LogicalOperator> rows);

//! The second read of a priced budget, joined with its class plan (DirectPriceClasses): the source columns, then each
//! decision's answer, then the column that keeps the class plan's checks live, then for whole decisions the target
//! and each item's next cost.
struct DirectPricedRows {
	unique_ptr<LogicalOperator> plan;
	vector<ColumnBinding> source;
	//! Each decision's answer at its group's price, a DOUBLE: clamped to its box, and for whole decisions floored, or
	//! the whole minimum where the price does not move the item.
	vector<ColumnBinding> answers;
	ColumnBinding valid;
	//! Whole decisions only. The group key's columns (none for a budget over every row), of `key_types`.
	vector<ColumnBinding> keys;
	vector<LogicalType> key_types;
	//! The units the group's items take, T, NULL on a row in no group. The floors fall short of it by fewer units than
	//! the items left with a fraction, and the units owed go one each to the items whose next unit costs least: with
	//! one curvature K on every item, `next_costs` orders them (a DOUBLE per decision, NULL where the item is at its
	//! upper end).
	ColumnBinding target;
	vector<ColumnBinding> next_costs;
};

//! The second read `rows` of a priced budget joined with its class plan `classes`, as group-then-join
//! (DirectJoinClassAnswers): each item's answer at its group's price.
DirectPricedRows DirectPriceRows(const DirectPricedProblem &problem, Optimizer &optimizer,
                                 const vector<ColumnBinding> &source_bindings, const vector<LogicalType> &source_types,
                                 unique_ptr<LogicalOperator> rows, unique_ptr<LogicalOperator> classes);

} // namespace duckdb
