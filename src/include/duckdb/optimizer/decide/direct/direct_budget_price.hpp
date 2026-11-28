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
};

//! Reads `objective` into `problem.parts`: `SUM` parts of linear terms, per-row constants and exactly one square per
//! decision, on every row and convex. The squares are what keep a priced budget apart from R1, which reads linear
//! terms alone. A row without the square has no curvature and its spend jumps at one price, which a priced budget does
//! not cover (R3's D3). Each square's factor `k * w^2` is one positive constant (R3's D4), so every row has the same
//! curvature K in the square's decision.
bool DirectReadPricedObjective(const LogicalDecide &decide, const DirectObjective &objective, ClientContext &context,
                               DirectPricedProblem &problem);

//! The class plan of a priced budget over the first read `rows` (DirectPriceRows reads the second): the group key's
//! columns, then the group's price and whether its checks held, one row per group.
unique_ptr<LogicalOperator> DirectPriceClasses(const DirectPricedProblem &problem, Optimizer &optimizer,
                                               const vector<ColumnBinding> &source_bindings,
                                               const vector<LogicalType> &source_types,
                                               unique_ptr<LogicalOperator> rows);

//! The second read of a priced budget, joined with its class plan (DirectPriceClasses).
struct DirectPricedRows {
	//! The source columns, then each decision's answer, then the column that keeps the class plan's checks live.
	unique_ptr<LogicalOperator> plan;
};

//! The second read `rows` of a priced budget joined with its class plan `classes`, as group-then-join
//! (DirectJoinClassAnswers): each item's answer at its group's price.
DirectPricedRows DirectPriceRows(const DirectPricedProblem &problem, Optimizer &optimizer,
                                 const vector<ColumnBinding> &source_bindings, const vector<LogicalType> &source_types,
                                 unique_ptr<LogicalOperator> rows, unique_ptr<LogicalOperator> classes);

} // namespace duckdb
