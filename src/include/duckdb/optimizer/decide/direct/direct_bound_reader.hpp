#pragma once

#include <limits>

#include "duckdb/common/common.hpp"
#include "duckdb/common/decide_value_messages.hpp"
#include "duckdb/optimizer/decide/direct/direct_expression.hpp"
#include "duckdb/optimizer/decide/direct/direct_rule.hpp"
#include "duckdb/optimizer/decide/direct/direct_runtime_checks.hpp"
#include "duckdb/planner/column_binding.hpp"
#include "duckdb/planner/expression.hpp"

namespace duckdb {

class ClientContext;

// The shared reader of what a direct rule takes from a clause or the objective. The file is named for its first half,
// the per-row bounds on a decision. It also reads the terms of an objective part or a budget: linear terms
// (DirectReadLinearPart), per-row constants (DirectReadConstantTerm), squares (DirectReadSquareTerm) and the rows a
// part reads (DirectObjectivePartKept), composed into DirectReadQuadraticPart. It reads the limit of an aggregate
// constraint too (DirectReadLimit). DirectNamesOf and DirectIsFiniteWhereKept, which name and test a value those
// readers produce, stand here too.

//! The solver's infinite ends of a box, written once for every rule that builds or reads one.
constexpr double POSITIVE_INFINITY = std::numeric_limits<double>::infinity();
constexpr double NEGATIVE_INFINITY = -std::numeric_limits<double>::infinity();

//===--------------------------------------------------------------------===//
// Per-row bounds on one decision
//===--------------------------------------------------------------------===//
//
// A bound on one decision reads, on each row, as the lower and upper end of the values it admits: the solver path's
// own classifier (DecideReadSingletonRow) builds both ends. The reader has two halves that a rule composes. At plan
// time, DirectReadBounds separates what the solver folds into the decision's static box from the clauses the plan
// evaluates per row. In the plan, DirectClauseBounds reads one clause's two ends and DirectRowBox intersects them with
// the box.

//! A numeric expression over the source, read as DOUBLE and multiplied by `sign`.
struct DirectSignedValue {
	int sign = 1;
	unique_ptr<Expression> expr;
};

//! One bound the plan evaluates per row, under an optional `when`. A bound the solver folds into the variable's box is
//! not a clause, it is part of the decision's static box.
struct DirectBoundClause {
	idx_t decision = 0;
	//! The clause's coefficient and right side, which the plan checks as the solver path checks them.
	vector<DirectSignedValue> coefficient;
	unique_ptr<Expression> rhs;
	//! What a message calls them: the coefficient's values and its clause (DirectNamesOf), and the right side as the
	//! user wrote it and where (DirectRender, DirectPlace).
	DecideNumberNames coefficient_names;
	string rhs_text;
	optional_idx rhs_place;
	//! The values of the decision the clause admits (DecideSingletonRow): DOUBLE, ±infinity on an open side.
	unique_ptr<Expression> lower;
	unique_ptr<Expression> upper;
	unique_ptr<Expression> when;
	//! True when the clause replaces the default floor of 0 on the rows its `when` keeps (DecideSingletonRow::
	//! LiftsDefaultFloor): a constant lower bound under a `when`, on a decision with no lower bound written.
	//! The decision's static floor is then -infinity where any such `when` holds (DirectStaticFloor).
	bool lifts_floor = false;
};

//! A decision's box before any per-row bound: its default, replaced or tightened by the bounds the solver folds into
//! the variable. An end of magnitude 1e20 or more is infinite. A default lower end of 0 is lowered, on the rows a
//! clause with `lifts_floor` keeps, by DirectStaticFloor.
struct DirectDecisionBox {
	double lower = 0.0;
	double upper = std::numeric_limits<double>::infinity();
};

struct DirectBoundReading {
	//! The per-row clauses, in the order the constraints came.
	vector<DirectBoundClause> clauses;
	//! One static box per decision.
	vector<DirectDecisionBox> boxes;
};

//! Reads every per-row constraint of `clauses` as a bound on one decision. An aggregate constraint is not a bound and
//! is skipped: the rule reads it, and A1, which has none, declines it. The rule's CheckCondition has checked each
//! per-row constraint as a bound on one decision (`singleton_row`). A bound the solver folds into the variable
//! (`variable_bound`) replaces the default lower bound of 0 and tightens the upper one; every other bound is a clause.
//! Returns false when a value cannot be proved or the box as written contradicts the decision's built-in domain, which
//! the solver reports.
bool DirectReadBounds(const LogicalDecide &decide, const vector<DirectClause> &clauses, ClientContext &context,
                      DirectBoundReading &reading);

//! True when the bounds the solver folds into a decision (`variable_bound`), as written, contradict its built-in domain
//! (DecideWrittenBox): the solver raises that error before it reads a row, so a rule that answers the query declines.
bool DirectContradictsDomain(const LogicalDecide &decide, const vector<DirectClause> &clauses);

//! The columns of one clause's values, evaluated on every row.
struct DirectBoundColumns {
	ColumnBinding lower;
	ColumnBinding upper;
	bool has_when = false;
	ColumnBinding when;
};

//! The lower and upper bound one clause puts on its decision on one row: the admitted ends where the clause keeps the
//! row, and no bound elsewhere.
void DirectClauseBounds(const ExpressionBuilder &calc, const DirectBoundColumns &columns, ExprPtr &lower,
                        ExprPtr &upper);

//! A decision's static lower end on one row: `static_lower` where none of `lowering_whens` holds, and -infinity where
//! one does. `lowering_whens` are the `when` columns of the clauses with `lifts_floor`; a NULL `when` keeps no row, as
//! in DirectClauseBounds, so the static end stays.
ExprPtr DirectStaticFloor(const ExpressionBuilder &calc, double static_lower,
                          const vector<ColumnBinding> &lowering_whens);

//! A decision's box on one row: the static box intersected with the bounds of its clauses. `static_lower` is the
//! decision's static lower end on the row (DirectStaticFloor). A static end that is infinite is left out of the
//! LEAST/GREATEST, so a box with no finite static end clamps nothing it does not need to. A lower end above the upper
//! by rounding alone (DECIDE_ROUNDED_BOX_RELATIVE_TOLERANCE) is closed onto it, as the model builder closes the box.
void DirectRowBox(const ExpressionBuilder &calc, const ExprPtr &static_lower, double static_upper,
                  const vector<ColumnBinding> &clause_lowers, const vector<ColumnBinding> &clause_uppers,
                  ExprPtr &lower, ExprPtr &upper);

//! DirectStaticFloor of `decision`: its static lower end, lowered by the `when` of each of its clauses with
//! `lifts_floor`. `columns` are the clauses' columns, one per clause in `clauses`.
ExprPtr DirectDecisionFloor(const ExpressionBuilder &calc, const vector<DirectBoundClause> &clauses,
                            const vector<DirectBoundColumns> &columns, idx_t decision, double static_lower);

//! DirectRowBox of `decision`: `floor` (DirectDecisionFloor) and its static upper end, intersected with the ends of
//! the clauses that name it. `clause_lowers` and `clause_uppers` hold one end per clause in `clauses`.
void DirectDecisionRowBox(const ExpressionBuilder &calc, const vector<DirectBoundClause> &clauses,
                          const vector<ColumnBinding> &clause_lowers, const vector<ColumnBinding> &clause_uppers,
                          idx_t decision, const ExprPtr &floor, double static_upper, ExprPtr &lower, ExprPtr &upper);

//! True on a row where no value of the decision satisfies its box: the lower end is above the upper, the lower end is
//! +infinity, or the upper end is -infinity.
ExprPtr DirectBoxIsEmpty(const ExpressionBuilder &calc, const ExprPtr &lower, const ExprPtr &upper);

//===--------------------------------------------------------------------===//
// The limit of an aggregate constraint
//===--------------------------------------------------------------------===//

//! A limit read from the data: an expression over source columns and the bound-side rewrite's side tables, which has
//! one value on every row of its clause's group (the rewrite reads a bound that may differ within a group as the
//! group's tightest value). A NULL skips its instance.
struct DirectDataLimit {
	ExpressionType comparison = ExpressionType::INVALID;
	unique_ptr<Expression> value;
};

//! The limit of one aggregate constraint: a constant, or a value of the data.
struct DirectLimit {
	//! True when the limit is the constant `number`; `data` is then empty.
	bool constant = false;
	double number = 0;
	DirectDataLimit data;
};

//! Reads the right side of an aggregate constraint: a constant the solver reads as a number, of magnitude below
//! DECIDE_EFFECTIVE_INFINITY (from there the solver stops reading a right side as a number, so those stay with it), or
//! a value of the data, which is read at run time instead. A value of the data is a numeric, deterministic expression
//! over source columns that mentions at least one and may raise (the plan evaluates it on the rows that read it, as the
//! solver does, so both raise on the same inputs). False when it is neither.
bool DirectReadLimit(const LogicalDecide &decide, ClientContext &context, const DirectClause &constraint,
                     DirectLimit &limit);

//! The limit of a count constraint `SUM(x) <comparison> B`, or `SUM(-x) <comparison> B`, read as a limit on the count
//! `SUM(x)` itself: `SUM(-x) <= B` is `SUM(x) >= -B`, so a negated body flips the comparison and negates the limit.
struct DirectCountLimit {
	//! The comparison on the count: the constraint's, flipped when `negated`.
	ExpressionType comparison = ExpressionType::INVALID;
	//! The count body is `-x`. A constant `limit.number` is already the limit on the count (`-B`); a limit of the data
	//! holds `B` as written, and the plan negates it.
	bool negated = false;
	DirectLimit limit;
};

//! Reads the right side of a count constraint (DirectReadLimit) as a limit on the count `SUM(x)`; `negated` says the
//! constraint's body is `SUM(-x)`. A constant is rounded to whole rows by DirectInclusiveRows, a limit of the data by
//! DirectInclusiveRowsExpr. False when DirectReadLimit reads no limit, which includes a constant of magnitude
//! DECIDE_EFFECTIVE_INFINITY or more.
bool DirectReadCountLimit(const LogicalDecide &decide, ClientContext &context, const DirectClause &constraint,
                          bool negated, DirectCountLimit &count);

//===--------------------------------------------------------------------===//
// Linear terms of a part
//===--------------------------------------------------------------------===//

//! One linear term of a part: `sign * coefficient * x[decision]`, the coefficient a numeric value of the source row.
struct DirectLinearTerm {
	idx_t decision = 0;
	int sign = 1;
	unique_ptr<Expression> coefficient;
};

//! One part `sign * scale * SUM(...)` of an objective or of a constraint's left side, with the part's constant factor
//! (`2 * SUM(...)`, `SUM(...) / 2`) and its linear terms in the order they came. A term of any other kind is left to
//! the rule.
struct DirectLinearPart {
	int sign = 1;
	DirectFactor factor;
	vector<DirectLinearTerm> terms;
	//! For each decision, what a message names for the part's like terms on it (DirectNamesOf): the values of the
	//! solver path's one coefficient of the decision, and the part's clause.
	vector<DecideNumberNames> names;
};

//! `number` oriented as a minimum: times the part's sign and its factor (DirectFactor). The canonicalizer writes every
//! objective as a minimization, so a part's orientation is its sign times its factor and nothing else.
inline double DirectOriented(const DirectLinearPart &part, double number) {
	return part.sign * part.factor.ApplyTo(number);
}

//! The terms of `part` that name `decision`, each as a signed value.
vector<DirectSignedValue> DirectValuesOn(const DirectLinearPart &part, idx_t decision);

//! What a message names for a number computed from `values` (DecideNumberNames): each value printed as the user wrote
//! it, in reading order, and `clause`; the value's place when there is one value. A constant the query text holds no
//! place for is no value of the user's: a number made of only those names the clause.
DecideNumberNames DirectNamesOf(const LogicalDecide &decide, const vector<DirectSignedValue> &values,
                                const DecideClauseRef &clause);

//! Whether a number computed from `values` (with the part's `factor`) needs no invalid-value check: the
//! sum of the magnitude bounds of the values (DirectMagnitudeBound), each read as a row its NULL guard keeps reads it
//! and times the factor, is below the range of a DOUBLE. A value of an exact numeric type is bounded by its type, so
//! only a FLOAT or DOUBLE column, or an expression of one, keeps its check. A row the guard skips reads 0, so the
//! number is finite on every row. A constant that is not finite keeps its check, which raises at run time as the solver
//! path does.
bool DirectIsFiniteWhereKept(Optimizer &optimizer, const vector<DirectSignedValue> &values,
                             const DirectFactor &factor = DirectFactor());

//! A bound on the magnitude of one term of a number DirectIsFiniteWhereKept judges: the bound of `value`
//! (DirectMagnitudeBound, through its NULL guard) times the part's factor. A rule whose number is made
//! of terms with factors of their own sums these and asks DirectSumIsFinite.
double DirectScaledMagnitude(Optimizer &optimizer, const Expression &value, const DirectFactor &factor);

//! Whether a number whose terms' magnitudes sum to at most `total` is below the range of a DOUBLE, whatever the
//! rounding of its sums.
bool DirectSumIsFinite(double total);

//! True when every term is linear: a coefficient times one decision. DirectReadLinearPart skips any other term and
//! leaves this check to the rule.
bool DirectOnlyLinearTerms(const vector<DecideSplitTerm> &terms);

//! Reads the sign and constant factor of one part and each of its linear terms. Returns false when the factor is not a
//! finite constant (or divides by zero) or when a linear term's coefficient is not a numeric value of the source row.
//! A term that is not linear is skipped, and so are the part's reducer, filter and qualifier: the rule checks those,
//! and which decision a term names. `clause` is the clause (or the objective) the part belongs to, which a message
//! names.
bool DirectReadLinearPart(const LogicalDecide &decide, ClientContext &context, const DirectPart &part,
                          const DecideClauseRef &clause, DirectLinearPart &out);

//===--------------------------------------------------------------------===//
// Terms of a part that are not linear
//===--------------------------------------------------------------------===//

//! A per-row constant of a part, and what a message names for it (DirectNamesOf).
struct DirectConstantTerm {
	int sign = 1;
	unique_ptr<Expression> value;
	DecideNumberNames value_names;
};

//! A linear form in one decision, `SUM(linear) * x[decision] + SUM(constant)`: its slopes and its constants, each a
//! numeric value of the source row.
struct DirectLinearForm {
	idx_t decision = 0;
	vector<DirectSignedValue> linear;
	vector<DirectSignedValue> constant;
	//! What a message names for the sums of the two (DirectNamesOf).
	DecideNumberNames linear_names;
	DecideNumberNames constant_names;
};

//! `weight * f(inner)`, where `f` is set by the reader that fills it: DirectReadSquareTerm reads `f(x) = x^2` and
//! DirectReadAbsTerm reads `f(x) = ABS(x)`. The weight is the term's sign times its coefficient, a numeric value of the
//! source row (a constant, or read from the data).
struct DirectWeightedForm {
	//! The values whose sum is the weight: one, the term's sign and its coefficient (1 when it has none).
	vector<DirectSignedValue> weight;
	//! What a message names for the weight (DirectNamesOf).
	DecideNumberNames weight_names;
	DirectLinearForm inner;
};

//! Reads a CONSTANT term of a part. False when its value is not a numeric value of the source row.
bool DirectReadConstantTerm(const LogicalDecide &decide, const DecideSplitTerm &term, const DecideClauseRef &clause,
                            DirectConstantTerm &out);

//! Reads the terms of a linear form (the factor of a square, or what an absolute value holds): linear terms of one
//! declared decision, and constants, each with a coefficient that is a numeric value of the source row. False when the
//! form names two decisions or a value cannot be proved.
bool DirectReadLinearForm(const LogicalDecide &decide, const vector<DecideSplitTerm> &form,
                          const DecideClauseRef &clause, DirectLinearForm &out);

//! Reads a square of a part: a linear form squared under a coefficient. False when the form is not linear in one
//! decision, or the coefficient or a value in the form is not a numeric value of the source row. A weight read from the
//! data is read like any other; a rule that needs a constant one folds it (DirectFoldConstantSum).
bool DirectReadSquareTerm(const LogicalDecide &decide, const DecideSplitTerm &term, const DecideClauseRef &clause,
                          DirectWeightedForm &out);

//! Reads an absolute value of a part, `ABS(inner)` under a coefficient, into the same form a square is read into.
//! DirectReadQuadraticPart does not call it, so a rule that does not take an absolute loss declines one without a check
//! of its own. `term` is an `ABS`. False when its form or coefficient cannot be read.
bool DirectReadAbsTerm(const LogicalDecide &decide, const DecideSplitTerm &term, const DecideClauseRef &clause,
                       DirectWeightedForm &out);

//! `weight * left * right`: a product of two linear forms in two different decisions, under a weight read as a
//! square's is (DirectWeightedForm). With either decision fixed, the product is linear in the other.
struct DirectProductForm {
	vector<DirectSignedValue> weight;
	DecideNumberNames weight_names;
	DirectLinearForm left;
	DirectLinearForm right;
};

//! Reads a product of a part: two linear forms multiplied under a coefficient. False when the term is no product of
//! two factors, a factor is not linear in one decision (`(x + y) * z`), both factors name the same decision
//! (`(x - 1) * (x + 2)`), or a value cannot be proved. DirectReadQuadraticPart does not call it, so a rule that takes
//! no product declines one without a check of its own.
bool DirectReadProductTerm(const LogicalDecide &decide, const DecideSplitTerm &term, const DecideClauseRef &clause,
                           DirectProductForm &out);

//! The signed sum of `values` as one constant, with a NULL guard read through (a row it skips reads 0, as coefficient
//! 0), so a term's weight `DirectWeightedForm::weight` or slope `DirectLinearForm::linear` folds to the number every
//! row shares. False when a value is not a finite constant.
bool DirectFoldConstantSum(ClientContext &context, const vector<DirectSignedValue> &values, double &total);

//! One part of an objective that holds linear terms, per-row constants and squares: its sign and factor with its linear
//! terms (`linear`), the rows it reads (`kept`), and its constants and squares in the order they came.
struct DirectQuadraticPart {
	DirectLinearPart linear;
	//! The rows the part reads (DirectObjectivePartKept), null for every row.
	unique_ptr<Expression> kept;
	vector<DirectConstantTerm> constants;
	//! The squares of the part. A2 lays its `ABS` here too.
	vector<DirectWeightedForm> squares;
};

//! Reads a part of an objective into its linear terms, constants and squares (DirectReadLinearPart,
//! DirectReadConstantTerm, DirectReadSquareTerm, DirectObjectivePartKept). False when any of them cannot be read, a
//! linear term names a decision the query does not declare, or a term is of another kind. How many squares the rule
//! admits, and which signs, is the rule's to check on `out`.
bool DirectReadQuadraticPart(const LogicalDecide &decide, ClientContext &context, const DirectPart &part,
                             const DecideClauseRef &clause, DirectQuadraticPart &out);

//! `weight * w^2` of a square, where its weight and its inner slope `w` fold to constants (DirectFoldConstantSum);
//! false otherwise, or when the product is not finite. A weight read from the data is not one.
bool DirectFoldSquareFactor(ClientContext &context, const DirectWeightedForm &square, double &factor);

//! The square of `part`, oriented as a minimization (DirectOriented), has one positive constant factor: every row has
//! the same curvature in the square's decision.
bool DirectSquareIsConvex(ClientContext &context, const DirectQuadraticPart &part, const DirectWeightedForm &square);

//! The square may be absent on some rows the objective reads: its part has a `when` (its own or the objective's), or a
//! NULL guard wraps its slope. The guard of a value that may be NULL in the square's part wraps every coefficient of
//! the term, the slope `w` of `k*(w*x + t)^2` among them (GuardCoefficients), so a guarded `w` is how a row without the
//! square shows here: a guard that spared `w` would leave this blind.
bool DirectSquareOnSomeRows(const DirectQuadraticPart &part, const DirectWeightedForm &square);

//! The rows an objective part reads: those the objective's `when` and the part's own both keep, over the source, or
//! null for every row. A row they drop (a false or NULL `when`) has no coefficient in the part, which a rule reads as
//! 0. False when a `when` is not a predicate of the source that cannot raise.
bool DirectObjectivePartKept(const LogicalDecide &decide, const DirectPart &part, unique_ptr<Expression> &kept);

//===--------------------------------------------------------------------===//
// Fixed values of a BOOL decision
//===--------------------------------------------------------------------===//

//! The signed sum of the terms' coefficients, as the solver's like-term collection sums them; false when one is not a
//! finite constant.
bool DirectConstantSlope(ClientContext &context, const vector<DecideSplitTerm> &terms, double &slope);

//! Whether the sum of `terms` counts the selected rows: every term linear with a finite constant coefficient, the
//! signed coefficients adding up to exactly +1 or -1, as the solver's like-term collection sums them. `negated` is set
//! when they add up to -1 (the sum is `-x`). Any other term, a constant included, reads no count: a constant term
//! shifts the limit by an amount that depends on the group's row count, and the solver answers that. S1 solves a count,
//! and a rule that must not take one (S3) declines it by this test.
bool DirectReadCountBody(ClientContext &context, const vector<DecideSplitTerm> &terms, bool &negated);

//! The decision's terms on a per-row left side, as in a fixed value `x = 1`; null for an aggregate constraint or a
//! left side with a term that is not linear. A membership constraint (`x IN (...)`) is the caller's to decline.
const vector<DecideSplitTerm> *DirectFixedTerms(const DirectClause &constraint);

//! Whether the problem declares one decision of `domain`, one per row, and no keyed scope: the shape
//! S1, S2, S3, N1 and O1 read.
bool DirectIsOneRowDecision(const LogicalDecide &decide, DirectDomain domain);

//! Whether every decision of the problem is of `domain`, one per row, with no keyed scope: an item is one decision on
//! one row, the shape R1 and R3 read.
bool DirectAreRowDecisions(const LogicalDecide &decide, DirectDomain domain);

//! Splits the constraints in order: the per-row clauses on the decision (DirectFixedTerms), which DirectReadFixedValues
//! reads, go to `fixes`, and every other constraint goes to `others`.
void DirectSplitFixes(const vector<DirectClause> &clauses, vector<const DirectClause *> &fixes,
                      vector<const DirectClause *> &others);

//! A value from the row that fixes `x`: it must be neither NULL nor, for a floating point value, NaN; a coefficient
//! must also be finite.
struct DirectSourceFixedValue {
	unique_ptr<Expression> value;
	bool reject_nan = false;
	//! The clause's `when`; the value is read only on the rows it keeps. Null for every row.
	unique_ptr<Expression> when;
	bool coefficient = false;
	//! The value as the user wrote it, which the error names, and where it stands.
	string written;
	optional_idx place;
};

//! What the per-row clauses on a BOOL decision fix, read as the set of {0, 1} each row allows: a condition per clause
//! under which a row is fixed to 1 and one under which it is fixed to 0 (a row that allows neither satisfies both: the
//! problem is infeasible), over the source, and the values the plan checks. All are over the source's bindings.
struct DirectFixedValues {
	vector<unique_ptr<Expression>> one_conditions;
	vector<unique_ptr<Expression>> zero_conditions;
	vector<DirectSourceFixedValue> source_values;

	bool Any() const {
		return !one_conditions.empty() || !zero_conditions.empty();
	}
};

//! Reads each clause of `fixes` (per-row constraints of `clauses` with DirectFixedTerms) as a fixed value: `x = 1`, `2
//! * x >= 1`, `x <= flag`, `x <> c`, under an optional `when`. False when a clause is not one the plan can read, or
//! when a bound the solver folds contradicts the decision's built-in domain (DirectContradictsDomain: the solver raises
//! that error before it reads a row).
bool DirectReadFixedValues(const LogicalDecide &decide, const vector<DirectClause> &clauses, ClientContext &context,
                           const vector<const DirectClause *> &fixes, DirectFixedValues &fixed);

//! True on a row where any of `conditions` is true; false for none. `Any` tests its first condition first and this
//! tests the last first, the solver's order.
unique_ptr<Expression> DirectAnyCondition(const ExpressionBuilder &calc,
                                          const vector<unique_ptr<Expression>> &conditions);

} // namespace duckdb
