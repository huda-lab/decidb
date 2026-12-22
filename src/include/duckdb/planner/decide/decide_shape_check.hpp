//===----------------------------------------------------------------------===//
//                         DeciDB
//
// duckdb/planner/decide/decide_shape_check.hpp
//
// The one place the algebra of a DECIDE clause is judged.
//===----------------------------------------------------------------------===//
//
// DecideShapeCheck runs in Binder::PlanDecide, right after canonicalization: every
// clause and the objective are in the one spelling (decide_product_form.hpp), so a
// shape has one reading here, whatever way the user wrote it. What canonicalization takes
// out of a clause, a COUNT over decisions, is judged just before it (CheckWritten). It is the semantic-analysis
// pass of a compiler front end, after the parser and the binder have refused only what
// they alone can see. It refuses, for each clause as written:
//   - a function or operator over a decision outside the model's vocabulary (+, -, *,
//     a division by data, a whole-exponent POWER, ABS, the reducers and the markers);
//   - a POWER over a decision whose exponent is not a whole number known before the
//     query runs;
//   - a division by a decision;
//   - a CASE over a decision (a CASE over data is a per-row coefficient);
//   - a term of degree above 2, which no backend takes;
//   - a clause that reads no decision at all (a comparison, or the objective's body);
//   - a square, a product or an ABS of decisions inside a frame.
// Each refusal states what the model does not take and points at the term.
//
//===----------------------------------------------------------------------===//

#pragma once

#include "duckdb/common/common.hpp"
#include "duckdb/planner/decide/decide_source_provenance.hpp"
#include "duckdb/planner/expression.hpp"

namespace duckdb {

class ClientContext;
class BoundComparisonExpression;

//! A strict or <> comparison over a quantity that can take fractional values: `<`, `>` and `<>` step the bound onto
//! the whole numbers, which is exact only on them.
string FractionalComparisonMessage(const string &comparison, const string &operand);

//! Does this type guarantee whole-numbered values?
//!
//! `DECIMAL` carries its scale in the type, so `DECIMAL(15, 0)` qualifies and `DECIMAL(15, 2)` does not, whatever its
//! rows hold. No floating type qualifies: `DOUBLE` can hold `3.0`, but nothing in the type says it must, and a rule
//! that read the stored values would make a query's validity change when a row is inserted.
bool DecideTypeIsWholeNumbered(const LogicalType &type);

//! Whether every value `expr` can take is whole, by declared types, every addend counted: `sum(x + 0.5)` is not,
//! `sum(power(x, 2))` is. The test a helper decision standing for a reducer takes (stage 05's value rewrite), by the
//! same rules as the integer-step check of a comparison.
bool DecideValueIsWholeNumbered(const Expression &expr, idx_t decide_index);

class DecideShapeCheck {
public:
	DecideShapeCheck(ClientContext &context, idx_t decide_index, const BoundDecide &bound);

	//! Judge the clauses and the objective as bound, for what canonicalization leaves no trace of: that each reads a
	//! decision, and the argument of each COUNT, of which it keeps only the NULLs
	//! (DecideCanonicalizer::DefineCounts).
	void CheckWritten() const;
	//! Judge every comparison of the canonical clauses, then the canonical objective.
	void Check() const;

private:
	//! The arguments of the COUNTs under `expr`: their vocabulary and their frames.
	void CheckCounts(const Expression &expr) const;
	//! A `<`, `>` or `<>` compares a side that is whole-numbered by declared types, else it is refused.
	void CheckIntegerStep(const BoundComparisonExpression &comparison) const;
	//! One side of a comparison, or the objective: its vocabulary, its frames, then the degree of each term.
	void CheckSide(const Expression &side) const;
	//! The frames under `expr`: each reads its payload and `else` linearly.
	void CheckFrames(const Expression &expr) const;
	void CheckFramePart(const Expression &part) const;
	//! Refuse the first decision-bearing node under `expr` the model has no reading for.
	void CheckVocabulary(const Expression &expr) const;
	[[noreturn]] void Refuse(const Expression &term, const string &problem) const;

	ClientContext &context;
	idx_t decide_index;
	//! The bound record; a frame's `else` stands in no bound tree but there.
	const BoundDecide &bound;
	//! What a message quotes the user's text with.
	DecideSourceNames names;
};

} // namespace duckdb
