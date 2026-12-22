//===----------------------------------------------------------------------===//
//                         DeciDB
//
// duckdb/optimizer/decide/decide_singleton_row_folding.hpp
//
// A bound on one decision: the values it admits, and which bounds fold into a variable's box.
//===----------------------------------------------------------------------===//

#pragma once

#include "duckdb/common/decide_numeric_policy.hpp"
#include "duckdb/planner/expression.hpp"

namespace duckdb {

class BoundComparisonExpression;
class ClientContext;
class LogicalDecide;

//! A comparison that bounds one decision (`x <= 10`, `2 * x >= cap`, `0.1 * x <= c`, an easy `min(x) >= K`), read as
//! the interval of values it admits. The solver path folds a bound known before the query runs into the column box
//! here, the linear form hands a data bound's interval to stage 08, and direct solve projects the same interval, so
//! the paths cannot disagree about which values a bound admits.
struct DecideSingletonRow {
	//! The decision, an index into decide_variables.
	idx_t var_idx = DConstants::INVALID_INDEX;
	//! The clause read as `a * x <comparison> r`: `a` the decision's coefficient and `r` the right side moved onto it,
	//! DOUBLE expressions over the source row.
	unique_ptr<Expression> a;
	unique_ptr<Expression> r;
	//! An easy extremum's reducer filter, or null: a row it leaves out is no member and admits every value, and its
	//! `a` and `r` are never read.
	unique_ptr<Expression> member;
	//! The admitted interval of a member as DOUBLE expressions over the source row and the inputs `a` and `r`
	//! (DecideAdmittedInput): ±infinity on a side the clause leaves open, and `lower > upper` when no value holds. A
	//! whole-numbered decision admits exactly the whole numbers for which the written comparison holds as DuckDB
	//! evaluates it. Both ends read `a` and `r` many times, so a reader evaluates the two once per row and the ends
	//! over them (two projections, the second over the first's columns); RowLower and RowUpper put them back in. An
	//! input that is a constant is in the ends already.
	unique_ptr<Expression> lower;
	unique_ptr<Expression> upper;
	//! True when the bound folds into the decision's box (D41): the interval is known before the query runs, the
	//! coefficient is not 0, and the side it binds is within the solvers' infinity. A folded bound replaces the default
	//! floor of 0, while one that stays a model row only intersects with it, except a constant floor under a `when` or
	//! a reducer filter (LiftsDefaultFloor). The fields below are set only then.
	bool folds = false;
	//! The side the clause binds: '<' above, '>' below, '=' both.
	char sense = '<';
	double lower_value = 0.0;
	double upper_value = 0.0;
	//! True when the interval is a constant on every row the clause reads: `folds` without the reducer filter of an
	//! easy extremum, whose rows are only the members. The other fields above are set then, as for `folds`. A filtered
	//! easy extremum (`min(x) filter (where p) >= -5`) does not fold, since a row the filter leaves out admits every
	//! value, but it bounds each member by a constant.
	bool constant_on_read_rows = false;
	//! True when the bound replaces the default floor of 0 on the rows its clause keeps: a constant lower bound (D41,
	//! applied per row). A bound under a `when` or a reducer filter replaces it on those rows alone, so the decision's
	//! floor is the bound's on the instances those rows reach, and 0 on the others. A data bound and an upper bound
	//! never lift it. The solver path (DecideConstraint::lifted_floor) and direct solve (A1) both ask this, so they
	//! cannot disagree.
	bool LiftsDefaultFloor() const {
		return constant_on_read_rows && sense != '<';
	}

	//! The admitted interval over the source row alone: the ends with `a` and `r` put in, and -infinity / +infinity on
	//! a row that is no member.
	unique_ptr<Expression> RowLower() const;
	unique_ptr<Expression> RowUpper() const;
};

//! Input `index` of the admitted ends: 0 is `a`, 1 is `r`. A reference to a column no plan has, so nothing but
//! DecideBindAdmittedInputs reads it.
unique_ptr<Expression> DecideAdmittedInput(idx_t index);

//! `end` with input 0 replaced by a copy of `a` and input 1 by a copy of `r`.
unique_ptr<Expression> DecideBindAdmittedInputs(const Expression &end, const Expression &a, const Expression &r);

//! Reads `comparison` as a bound on one decision. False when it is not one: its decision side is not linear terms of
//! one decision over coefficients that hold no decision (nor an easy `min`/`max` over such terms), or the decision
//! is not numeric. `minmax_easy` is the clause's (BoundDecideClause::minmax_easy). The caller owns the `when` question:
//! a clause that carries one bounds only the rows it keeps.
bool DecideReadSingletonRow(ClientContext &context, const LogicalDecide &decide,
                            const BoundComparisonExpression &comparison, bool minmax_easy, DecideSingletonRow &out);

} // namespace duckdb
