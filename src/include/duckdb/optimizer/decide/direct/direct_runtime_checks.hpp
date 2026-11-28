#pragma once

#include <functional>

#include "duckdb/common/common.hpp"
#include "duckdb/common/decide_source_info.hpp"
#include "duckdb/common/decide_value_messages.hpp"
#include "duckdb/optimizer/decide/decide_value_checks.hpp"
#include "duckdb/optimizer/decide/direct/direct_expression.hpp"
#include "duckdb/planner/column_binding.hpp"
#include "duckdb/planner/expression.hpp"

namespace duckdb {

class ExpressionBuilder;
class Optimizer;
struct DirectSignedValue;

//! Runtime checks of direct-solve plans: BOOLEAN expressions that evaluate to true for an acceptable value and raise
//! the solver's error otherwise. A check raises where its value is found, and the call that raises carries its own
//! place in the query (Expression::query_location), so no place travels as row data. None of them knows which problem
//! class it is serving.

//! A BOOLEAN expression that raises the message as an error, with no place, when evaluated.
unique_ptr<Expression> DirectErrorPredicate(Optimizer &optimizer, const string &message);

//! A check that is true when `ok` is true and raises `error` otherwise; a NULL `ok` raises.
unique_ptr<Expression> DirectRaiseUnless(const ExpressionBuilder &calc, unique_ptr<Expression> ok,
                                         unique_ptr<Expression> error);

//! A check that raises `error` when `bad` is true and is true otherwise; a NULL `bad` passes.
unique_ptr<Expression> DirectRaiseIf(const ExpressionBuilder &calc, unique_ptr<Expression> bad,
                                     unique_ptr<Expression> error);

//! A check that prints the number-range warning when `unstable` is true, once per query, and is always true.
unique_ptr<Expression> DirectWarnIf(const ExpressionBuilder &calc, unique_ptr<Expression> unstable);

//! True where the DOUBLE's magnitude is below the normal range (`std::numeric_limits<double>::min()`), 0 included. A
//! nonzero number there holds fewer significant bits, and a product or quotient taken below it may have become 0, so a
//! rule that computed it from a nonzero value has lost precision and passes that to DirectWarnIf.
ExprPtr DirectBelowNormalRange(const ExpressionBuilder &calc, const ExprPtr &value);

//! The check of a number the plan computes from values checked before it: it raises TOO_LARGE at `clause` when
//! `number` (a DOUBLE) is past the DOUBLE range, and passes a NULL.
unique_ptr<Expression> DirectRaiseTooLarge(Optimizer &optimizer, const ExprPtr &number, const DecideClauseRef &clause);

//! The check of a raw value of a projection: `number`, a DOUBLE column. It raises what DecideNumberCheck names.
//! `values` are what the number is made of (with the part's `factor`). Null when they are finite constants, which no
//! row can fail (DirectIsFiniteWhereKept).
unique_ptr<Expression> DirectCheckNumber(Optimizer &optimizer, ColumnBinding number, const DecideNumberNames &names,
                                         const vector<DirectSignedValue> &values,
                                         const DirectFactor &factor = DirectFactor());

//! Joins checks into one BOOLEAN expression that is true when every check is. The checks run in the order given, as a
//! CASE chain, so an earlier check guards the later ones: a row raises the error of the first check it fails. A check
//! that is false or NULL, not an error, makes the whole false. No checks join to true.
unique_ptr<Expression> DirectAllHold(const ExpressionBuilder &calc, vector<unique_ptr<Expression>> checks);

//! `abs(round(value)) <= 2^53`, the SQL spelling of `DecideRoundedAnswerWithin(value, -2^53, 2^53)`: the test the
//! solver path applies to a whole-number answer (a DOUBLE) on its way into a BIGINT column. Callers test finiteness
//! first, so an infinite or NaN value never reaches it.
unique_ptr<Expression> DirectWithinExactRange(const ExpressionBuilder &calc, const ExprPtr &value);

//! The check of a whole-number answer `value` of the decision `name`: true within the exact range
//! (DirectWithinExactRange), and otherwise the solver's error for it, character for character, pointing at the
//! decision's `declaration`, with the value rounded and printed as the solver prints it (`%.0f`).
unique_ptr<Expression> DirectCheckWholeAnswer(const ExpressionBuilder &calc, const ExprPtr &value, const string &name,
                                              optional_idx declaration);

//! DECIDE's infeasibility error, as a BOOLEAN expression that raises it when evaluated.
unique_ptr<Expression> DirectInfeasibleErrorPredicate(Optimizer &optimizer);

//! DECIDE's unboundedness error: some decision can improve the objective without limit.
unique_ptr<Expression> DirectUnboundedErrorPredicate(Optimizer &optimizer);

//! Evaluates to true for a DOUBLE bound that is not NaN, and raises the bound error, naming the bound as the user
//! `written` it, at `place` in the query, otherwise. Infinity is a valid bound (no bound on that side), and a NULL one
//! skips the instance it reaches, which the plan reads as no bound.
unique_ptr<Expression> DirectValidBoundPredicate(Optimizer &optimizer, ColumnBinding bound_binding,
                                                 const string &written, optional_idx place);

} // namespace duckdb
