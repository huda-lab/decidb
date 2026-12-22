//===----------------------------------------------------------------------===//
//                         DeciDB
//
// duckdb/planner/decide/decide_canonicalizer.hpp
//
// The single home for DECIDE constraint and objective canonicalization.
//===----------------------------------------------------------------------===//
//
// CANONICAL FORM
// --------------
// A bound DECIDE constraint is canonical when it is a BoundComparisonExpression
// `L <op> R` where R contains no decision-variable reference, and every
// decision-bearing term lives in L. Canonicalization decides that shape once;
// nothing downstream re-decides it.
//
// THE CONTRACT. Every rule is an identity for every input. There are five:
//   - additive decomposition of each side;
//   - moving a term across the relation by whether it references a decision;
//   - distributing a factor known before the query runs over an additive spine
//     (`2 * (x - 1)` is `2 * x - 2`);
//   - merging like terms under such factors, over products as over atoms (`x + x` is
//     `2 * x`, `x*x + x*x` is `2 * POWER(x, 2)`);
//   - writing each product of decisions as a coefficient on the left times powers of
//     its decision factors (NormalizeProducts, decide_product_form.hpp).
// The pass never multiplies out a power or a product of sums, never folds constants,
// and never opens ABS, MIN/MAX or a subquery. It is total, one spelling per
// meaning, and a fixed point. Validation of the algebra runs once, right after it
// (DecideShapeCheck), over that spelling.
//
// ONE SPELLING PER MEANING. Two inputs that mean the same thing leave this pass
// spelled the same way, so no consumer has to know both. A reducer factor is always
// `factor * AGG` or `AGG / factor` (see PeelScale). `norm(e, p)` arrives from the
// binder as a reducer of kind NORM and leaves as its definition: `SUM(ABS(e))` for
// p = 1, `SUM(POWER(e, 2))` for p = 2, `MAX(ABS(e))` for 'inf', each keeping the
// order it was written with (BoundDecideReducerExpression::norm) so its text still reads as written. This
// replaces one atom with another and opens nothing. The L0 order needs indicator
// variables, which are formulation rather than meaning, so its marker stays for
// DecideOptimizer::RewriteNorm.
//
// What the contract leaves out is the whole design. A quadratic `POWER(x-t,2)`, a
// `MAX(x*v)`, and a filtered `sum(when c: x)` are decision-bearing terms
// here, moved and merged as `x` is; the product rule respells a product's factors
// and opens none of them. The symbolic layer this replaced had to carve out
// structural bypasses -- quadratic bodies, nested aggregates, opaque placeholders for
// ABS/MIN/MAX/subqueries -- precisely because it expanded terms to do its algebra. A
// pass that never expands a term has nothing to bypass, and can therefore be TOTAL.
// Totality is what lets this be the single home: a pass that may decline forces
// every consumer downstream to handle the declined case, which is precisely how
// canonicalization came to be spread across five sites.
//
// IN PLACE: CanonicalizeClause and CanonicalizeObjective rewrite the record they are
// given. The planner, which shows a plan's written and canonical layers side by side
// (context/docs/language/explain.md), records the written one before it calls them.
//
// CALL SITES. Every clause takes the same function:
//   1. Binder::PlanDecide           -- everything the user wrote
//   2. LogicalDecide::AddClause, RewriteBodies, SetObjective
//                                   -- what the optimizer emits or rewrites
//   3. DecideTreeConstruction       -- the rows a helper definition owns
//
// OBJECTIVES SHARE THIS BOUNDARY. An objective is one SIDE of a comparison: no
// relation to orient, no bound to separate, so the two side-partitioning rules do
// not apply to it. Every other rule does, and CanonicalizeObjective reuses the same
// Decompose / PeelScale / BuildAdditive machinery rather than restating it. What it
// adds is peeling additive constants into objective_constant_offset.
//
// CAST AUTHORSHIP IS SETTLED BEFORE THIS PASS. The parsed boundary rejects every
// user-authored cast whose child contains decision algebra. Bound casts over a
// decision-bearing subtree are therefore DuckDB's type-reconciliation noise and
// are transparent on the additive spine. A data-only cast is an ordinary SQL
// computation and remains an atomic term; this pass never distributes or reapplies
// it. BindOp may add new reconciliation casts while rebuilding, so decision-aware
// cast descent is also required for the pass to remain a fixed point.
//
// SCALE IS PART OF THE ATOM, NOT OF THE TREE SHAPE. The additive spine peels a
// query-wide factor outward off a decision-bearing reducer, so a term is
// {sign, scale, expr} and every consumer reads one spelling: `scale * term`, with
// the scale on the left (or `term / scale` for a division, which is left as a
// division rather than reciprocated). This replaced a parsed-level fold that
// pushed the factor INWARD, which was unsound for MIN/MAX under a negative factor.
// Peeling is also where the scale-specific rule "a factor on a reducer must be
// one value for the whole query" is enforced.
//
// SHAPE IS DECIDED AT THIS BOUNDARY, each time it canonicalizes a clause, and stored on it
// (BoundDecideClause::shape, group_key; ClassifyClause), which reads the
// decision side as one of three shapes: PER_ROW (no decision reducer: one row per kept
// row or class), AGGREGATE (decision reducers sharing one `by` key beside query-wide
// terms: one row per group) or VALUE (a decision reducer beside a per-row or keyed
// decision, a row-varying factor or a second `by` key: the value rewrite replaces each
// reducer by a helper decision). Only the shape ClassifyClause names in its refusal is
// rejected.
//
// Decisions left, data right is load-bearing: the physical operator has no partition
// logic of its own, and a check throws when a decision variable reaches the RHS. So a
// rewrite that breaks it fails loudly instead of being silently folded. Any new
// optimizer pass that mutates a constraint in place must go through
// LogicalDecide::AddClause (which canonicalizes) rather than editing the
// tree directly.
//
//===----------------------------------------------------------------------===//

#pragma once

#include "duckdb/common/enums/decide.hpp"
#include "duckdb/common/unordered_set.hpp"
#include "duckdb/planner/decide/decide_reducer_path.hpp"
#include "duckdb/planner/decide/decide_source_provenance.hpp"
#include "duckdb/planner/expression.hpp"
#include "duckdb/planner/operator/decide/logical_decide.hpp"
#include "duckdb/common/unordered_map.hpp"

namespace duckdb {

class ClientContext;
class BoundDecideReducerExpression;
class BoundComparisonExpression;
class BoundConjunctionExpression;
struct DecideProductForm;
class BoundColumnRefExpression;
class BoundFunctionExpression;

//! One-level reducer scale consumed after canonicalization. Exactly two spellings
//! reach any consumer -- `factor * AGG` and `AGG / factor` -- because BuildAdditive
//! re-attaches every peeled factor on the LEFT; objectives go through CanonicalizeObjective, so
//! `AGG * factor` (an unnormalized clause) never reaches a consumer.
struct ScaledAggregateMatch {
	const BoundDecideReducerExpression *aggregate = nullptr;
	const Expression *scale = nullptr;
	const BoundFunctionExpression *function = nullptr;
	//! Which child of `function` the reducer is, beneath its casts.
	idx_t aggregate_child = 0;
	bool divides = false;
};

//! One additive term of a canonical side, read back as canonicalization decomposed it.
struct CanonicalAtom {
	int sign;
	//! Borrowed from the side that was read.
	const Expression *term;
	//! True when canonicalization left a factor on a reducer; `scale` then names the reducer and the factor.
	bool scaled = false;
	ScaledAggregateMatch scale;
};

//! The additive terms of a canonical constraint side or objective body, without rebuilding anything. It descends
//! through `+`, `-` and binder casts over decision algebra by the same rule canonicalization decomposes with, so a
//! reader of canonical trees cannot disagree with the pass that built them.
vector<CanonicalAtom> ReadCanonicalAtoms(const Expression &side, idx_t decide_index);

//! What a norm of `body` and order `order` stands for (language/guide.md §5): 1 `SUM(ABS(e))`, 2 `SUM(POWER(e, 2))`,
//! 'inf' `MAX(ABS(e))`, and 0 of data the count of its nonzero rows. Its type is the norm's: the binder gives it to the
//! marker, so what reads the norm reads the value it holds.
unique_ptr<Expression> DecideNormDefinition(ClientContext &context, unique_ptr<Expression> body,
                                            const DecideNorm &norm);

//! Whether `expr` is NULL exactly when one of its columns is, so that a NULL test of its columns is a NULL test of
//! it: a column, a constant other than NULL, or `+`, `-`, `*`, casts and a division by a constant other than 0 over
//! such. DecideCanonicalizer::SkipNullData tests such a value's columns, and direct solve reads a source projection's
//! output of NOT NULL columns as NOT NULL by it (DirectSourceFacts).
bool DecideNullOnlyFromColumns(ClientContext &context, const Expression &expr);

class DecideCanonicalizer {
public:
	//! Whether `expr` holds a reducer anywhere, itself included. A frame's marker is none: `at(F: e)` is a point
	//! selection evaluated once per tuple (D80). A definition's body is none: the F node owns it, and its readers see
	//! the helper decision it defines.
	static bool ContainsReducer(const Expression &expr);
	//! Whether `expr` holds a reducer over a decision, as ContainsReducer reads it. A reducer over data alone is a
	//! value like any column, so `abs(x - max(t.v) by (t.g))` holds none.
	bool ContainsDecisionReducer(const Expression &expr) const;

	//! Reads everything from `bound`, where it is, so what is added to the record later is seen. Which values are one
	//! for the whole query (BoundDecide::computed_values, IsQueryWideConstant) is a FAIL-SAFE list: anything not on
	//! it is treated as row-varying. The reverse framing (a deny-list of the relation's own bindings) reads the same
	//! for `weight` but silently admits a CORRELATED subquery, which also flattens onto a fresh table index while
	//! being per-row by construction.
	DecideCanonicalizer(ClientContext &context, idx_t decide_index, const BoundDecide &bound);

	//! Gives every COUNT whose argument reads a decision its definition: the same COUNT over data, a value like any
	//! other. COUNT reads only whether its argument is NULL, and the model's vocabulary (DecideShapeCheck::CheckWritten
	//! has judged the argument) is NULL exactly when an operand is, so each decision is read as its presence. Called
	//! once, by the planner, before any clause is canonicalized: a COUNT over decisions exists in no later stage.
	void DefineCounts(BoundDecide &decide) const;

	//! Canonicalize a clause of SUCH THAT, or a row a helper definition owns (an ABS envelope, an L0 link), in place:
	//! its body, its `query_wide_bound`, its shape and its `group_key`. A `when` carries no algebra and is only
	//! rewritten to the one spelling. Refuses a bound that is NULL before the query runs.
	void CanonicalizeClause(BoundDecideClause &clause) const;

	//! The variant signature of every scoped expression of the canonical clauses and objective with a field
	//! (language/guide.md §7.1; D70), appended to `decide`, the record this canonicalizer reads: each `per K:` clause,
	//! which names it (DecideClauseScope::signature); each relation-qualified reducer over decisions, given a scope of
	//! its own (KeyedScopeInfo::signature); and the objective, which is produced once (D72), so execution refuses a
	//! field of it with a second value. The fields are the columns its tuple terms read (D83), its frames (D82) and
	//! decisions outside reducers, and the reducers' `by` keys; a field the key holds by construction is none. Called
	//! once, by the planner.
	void BuildSignatures(BoundDecide &decide) const;

	//! The signature fields `expr` reads (D70, D82, D83), appended to `fields` unless there or held by `key` already: a
	//! decision by instance, a reducer's `by` key, a frame by its keys, and data by each column it reads.
	void CollectSignatureFields(const Expression &expr, idx_t key, vector<DecideSignatureField> &fields) const;

	//! Whether the classes of `per` key `key` that agree on every field `clause` reads are one instance. Not where it
	//! reads a field the key holds by construction (a column of the key, or a function of its columns), which the
	//! signature leaves out though its value differs between classes, or a frame, which reads another row.
	bool MergesClasses(const Expression &clause, idx_t key) const;

	//! Where every frame selector of the canonical clauses and objective stands (language/guide.md §5.6), written to
	//! `decide`, the record this canonicalizer reads: the rows its timelines read, which are its scoped expression's
	//! path rows (§5.5), and the key they are grouped by, the path's `by` keys then `within` (DecideFrameSpec::rows,
	//! timeline_key). Records the partition check (D75) of each frame a `per` key reads directly -- a clause's
	//! `per K:`, a reducer's own `per`, or the objective's one class (D72) -- unless the key determines its timeline
	//! already (DecideFrameSpec::partition_key). Called once, by the planner, before BuildSignatures.
	void PlaceFrames(BoundDecide &decide) const;

	//! True when `expr` evaluates to a single value for the entire query, so it may
	//! scale a reducer. Constants qualify by folding; a column ref qualifies only by
	//! being listed in `computed_values`, because after flattening a
	//! `(SELECT max(w) FROM p)` is shape-identical to `weight` -- and, importantly, to
	//! a CORRELATED subquery, which is per-row and must not qualify.
	bool IsQueryWideConstant(const Expression &expr) const;

	//! Canonicalize a bound DECIDE objective in place: its body and its shape; its `when` as a clause's.
	//!
	//! An objective is structurally ONE SIDE of a comparison. There is no relation to
	//! orient and no bound to separate, so the two side-partitioning rules (decisions
	//! left, data right) have no analogue here. Everything else this boundary owns
	//! applies unchanged -- additive decomposition, decision-aware
	//! cast transparency, and one spelling for a reducer scale -- and is SHARED with
	//! CanonicalizeClause rather than reimplemented, which is the whole reason
	//! objectives get a boundary instead of their own normalizer.
	//!
	//! Additive decision-free terms are folded into `out_constant_offset`, which is
	//! ADDED to rather than assigned, so re-canonicalizing through
	//! LogicalDecide::SetObjective accumulates correctly. Such a term shifts the
	//! objective without moving its argmax/argmin, but must be added back to report an
	//! objective VALUE.
	//!
	//! An objective with no decision content at all is returned unchanged.
	//!
	//! The result is always a minimization. `sense` is the direction the objective was written in: MAXIMIZE writes
	//! `f` as `-f`, the flip carried by the sign of each term, never by a factor, and it is the last step (the
	//! objective is canonicalized as written, so like terms merge as in a MINIMIZE). Every stage after this one reads a
	//! minimization; what the user wrote is BoundDecide::sense, which only messages, EXPLAIN and a shown
	//! value read. An objective an optimizer rewrite hands back (LogicalDecide::SetObjective) is a minimization
	//! already.
	void CanonicalizeObjective(BoundDecideClause &objective, double &out_constant_offset,
	                           DecideSense sense = DecideSense::MINIMIZE) const;

	//! A reducer skips a row whose data it reads is NULL, as SQL's does (deck p. 50): for each
	//! reducer over decisions, every data value its body reads where a NULL makes the summand
	//! NULL is tested `IS NOT NULL` in the reducer's own `when`. A function that handles NULL
	//! itself (`COALESCE`) is not looked into. Runs on the canonical tree, before any rewrite
	//! copies a reducer's `when`, and after the clause's texts are recorded. A keyed decision
	//! the body reads has no value on a row whose written key column is NULL, so that column
	//! is tested too.
	void SkipNullData(Expression &expr) const;

	//! Assert the structural invariant owned by this boundary. This is deliberately
	//! non-mutating and throws InternalException: once binding/canonicalization has
	//! accepted a constraint, a non-canonical clause is an engine bug rather than a
	//! user-input error.
	//!
	//! DEBUG-ONLY, like LogicalOperator::Verify: the body re-canonicalizes the
	//! clause to check idempotency, which is too expensive to pay on every DECIDE query
	//! in release. Call sites call it unconditionally. Build `debug` or `relassert`
	//! to exercise it.
	void VerifyCanonical(const BoundDecideClause &clause) const;

	//! The objective counterpart of VerifyCanonical, against the canonical form
	//! CanonicalizeObjective gives an objective. Non-mutating, and throws InternalException for the same reason:
	//! past this boundary a non-canonical objective is an engine bug, not user input.
	//!
	//! DEBUG-ONLY -- see VerifyCanonical.
	void VerifyCanonicalObjective(const BoundDecideClause &objective) const;

private:
	//! Which clause a term was written in. It picks the wording of a rejection -- a
	//! message that calls the objective a constraint sends the user to the wrong line of
	//! their query -- and whether a row-varying factor on a reducer is a tuple term (a
	//! constraint, whose comparison then takes the VALUE shape) or refused (the objective,
	//! produced once).
	enum class Clause : uint8_t { CONSTRAINT, OBJECTIVE };

	//! DefineCounts for the COUNTs under `expr`.
	void DefineCountsIn(unique_ptr<Expression> &expr, BoundDecide &decide) const;
	//! `count(per K: e)` counts one member per class of K and instance of each decision `e` reads (D70), which a count
	//! over data cannot tell apart. So its key takes in those decisions' keys; beside a per-row decision every row of a
	//! class is a member, and it needs no key.
	void KeepInstances(BoundDecideReducerExpression &count, BoundDecide &decide) const;

	//! Where a term is required to sit.
	//!   LEFT    decision-bearing -- must be on the model side
	//!   RIGHT   everything else: constants, per-row columns, and data-only
	//!           reducers alike -- must be on the bound side
	//!
	//! A data-only reducer is RIGHT: the right-hand side evaluates any DuckDB aggregate over its
	//! groups, so there is no third case.
	enum class Placement : uint8_t { LEFT, RIGHT };

	//! The one writer of a clause's shape and of the `by` key of its aggregate shape (BoundDecideClause::shape,
	//! group_key): a function of the canonical body and the scope, set each time the boundary canonicalizes the
	//! clause (R29, language/guide.md §6.4). An AVG in a `<>` clause beside another term is refused.
	void ClassifyClause(BoundDecideClause &clause) const;

	//! One additive term of a comparison side. `expr` is borrowed from the input
	//! tree and is only ever copied, never mutated. Binder-inserted casts over the
	//! decision spine are transparent; data-only casts remain inside `expr`.
	//!
	//! `scale` is a factor peeled off a reducer-bearing term: `2 * SUM(x)` becomes
	//! {scale=2, expr=SUM(x)} rather than one opaque term. Peeling moves the factor
	//! OUTWARD and is the opposite of the fold it replaces -- folding inward
	//! (`2 * MAX(x)` -> `MAX(2*x)`) is unsound for MIN/MAX under a negative factor,
	//! since `MAX(-2x)` is `-2*MIN(x)`. Crucially, peeling does not open the term:
	//! this pass still cannot tell `SUM(x)` from `POWER(x-t,2)`, so totality survives.
	//!
	//! An Atom is move-only because `scale` owns its expression. Nested factors
	//! (`2 * (3 * SUM(x))`) compose into a single new node that exists nowhere in the
	//! input tree, so the slot cannot borrow the way the other members do.
	struct Atom {
		int sign;
		const Expression *expr;
		Placement placement;
		//! The composed factor on `expr`, or nullptr. Owned: see the note above.
		unique_ptr<Expression> scale;
		//! false: the term rebuilds as `scale * expr`. true: as `expr / scale`.
		bool scale_divides = false;
		//! The term when Decompose built it rather than borrowed it (a MIN or MAX whose constant addends moved
		//! beside it); `expr` points into it.
		unique_ptr<Expression> owned;
		//! Where the user wrote what the atom is the value of, set where it is that value alone (no factor distributed
		//! onto it, no sign peeled off it): the rebuilt `scale * expr` is equal to it, so it stands there
		//! (DecideReplaces). Like atoms merged into one stand where the least expression holding them all does.
		optional_idx written;
	};

	//! Split an expression into signed additive terms. Descends through `+`,
	//! binary `-`, unary `-`, and binder-inserted casts over decision algebra, and
	//! distributes a factor known before the query runs over an additive child
	//! (`2 * (min(x) - 1)` is `2 * min(x) - 2 * 1`), carried down as `factor`; every
	//! other node, including a data-only cast, is a term boundary.
	void Decompose(const Expression &expr, int sign, vector<Atom> &out, Clause clause = Clause::CONSTRAINT,
	               const Expression *factor = nullptr, bool factor_divides = false) const;

	//! Merge like decision atoms -- the same term, each under a factor known before the
	//! query runs -- into one atom scaled by the sum of their signed factors: `x + x` is
	//! `2 * x`, `x - 3 * x` is `-2 * x`, `2 * min(x) + min(x)` is `3 * min(x)`. A group
	//! whose factors cancel is left as written. Returns whether anything merged.
	bool MergeLikeAtoms(vector<Atom> &atoms) const;
	//! The term `atom` is a multiple of -- its product form without the constant -- and that multiple as a number
	//! known before the query runs: its sign, the factor PeelScale peeled off a reducer (a divisor its reciprocal),
	//! its constant divisors' reciprocals and the product's constant coefficient. False when a factor is data or a
	//! subquery, which is not summable here.
	bool ReadLikeTermMultiple(const Atom &atom, DecideProductForm &term, double &multiple) const;
	//! Make `atom` the merged group: `multiple` times `term`.
	void ScaleAtomBy(Atom &atom, const DecideProductForm &term, double multiple) const;

	//! A MIN or MAX term with a constant addend in its body (SplitExtremumBody), pushed as the reducer over the rest
	//! and each constant beside it under the reducer's factor. False, pushing nothing, for any other term.
	bool DecomposeExtremumAddends(int sign, const Expression &term, const Expression &whole,
	                              unique_ptr<Expression> &scale, bool divides, vector<Atom> &out) const;

	//! The one factor `outer` stands for when applied outside a term already scaled by
	//! `inner`: `M`, `D` or `M / D`, in the spelling PeelScale emits. Either may be null.
	unique_ptr<Expression> ComposeScale(const Expression *outer, bool outer_divides, unique_ptr<Expression> inner,
	                                    bool inner_divides, bool &out_divides) const;

	//! If `expr` is a decision-bearing reducer with factors on it, split them out into
	//! `out_scale` / `out_divides` and return the bare reducer term. Returns `expr`
	//! unchanged when there is nothing to peel.
	//!
	//! Peels to exhaustion, not one level: `2 * (3 * SUM(x))` and `(SUM(x) / 2) / 3`
	//! yield ONE factor each. That is what totality means here -- every consumer
	//! downstream matches a single-level `factor * AGG` / `AGG / factor` shape, so a
	//! partially peeled term is a term nothing downstream can read. Multipliers and
	//! divisors compose into one node (`M`, `D`, or `M / D`) rather than a chain,
	//! which reassociates in double arithmetic; that is deliberate and accepted --
	//! the model is double end to end and the difference is last-ULP.
	//!
	//! Throws when a factor is not a legal scale, which is the single place that
	//! judgement is made. A factor multiplying a reducer must be ONE value for the
	//! whole query: `weight * SUM(x)` asks which row's weight scales a number that has
	//! no row, and `s * SUM(x)` is a product of two decisions (bilinear), not a scale.
	//! In a constraint a factor that varies by row is a tuple term of the row's constraint
	//! (language/guide.md §6.4): it is peeled like any other and the comparison takes the
	//! VALUE shape, where the reducer becomes a helper decision the row's factor multiplies.
	//!
	//! A minus over a factor that reads a decision (`-b * SUM(x)`) is the term's sign, not part of the factor: it is
	//! taken off the factor and `out_negated` says the term is negated. A minus over data stays where it is, since
	//! DuckDB evaluates it and can raise.
	const Expression &PeelScale(const Expression &expr, unique_ptr<Expression> &out_scale, bool &out_divides,
	                            bool &out_negated, Clause clause = Clause::CONSTRAINT) const;
	//! A copy of `factor` without the minus signs over what it reads of a decision (`-b`, `-(2 * b)`, `2 * -b`), with
	//! `negated` toggled for each.
	unique_ptr<Expression> WithoutDecisionNegation(const Expression &factor, bool &negated) const;

	//! True when `expr` is one decision declared BOOL, under the binder's casts, and factors known before the query
	//! runs: `b`, `2 * b`. A reducer under such a factor takes the VALUE shape.
	bool IsBooleanFactor(const Expression &expr) const;
	//! The scope of a tuple term, as a key of the key lattice (JoinDecideKeys): the join of its factors' scopes. A
	//! decision has its own key; data `data_key` -- the enclosing `per` key -- where that key holds it
	//! by construction (one of its elements), else DECIDE_ROW_KEY, since a value the key does not hold may take several
	//! values in a class (D70); and a value known for the whole query the empty key.
	idx_t ScopeKeyOf(const Expression &expr, idx_t data_key) const;

	//! Whether `body` is a comparison whose bound is one value the query states for itself: every component of the
	//! complete canonical bound is query-wide and none is a reducer over the rows, which is data
	//! (BoundDecideClause::query_wide_bound). Read from the bound each time a clause is canonicalized, since a
	//! rewrite may have replaced its children.
	bool BoundIsQueryWide(const Expression &body) const;

	//! The refusal of a decision-bearing `factor` on a reducer: the decision's type when `positive` (the factor without
	//! its minus signs) is one decision, else that it reads one. `divides` says it divides the reducer.
	string DecisionScalesReducerMessage(const Expression &factor, const Expression &positive, bool divides) const;

	//! The one question this pass asks of a term. Never inspects further.
	Placement Classify(const Expression &expr) const;

	bool ReferencesDecideVar(const Expression &expr) const;
	//! Refuse `right`, a bound of `clause`, where it is NULL before the query runs.
	void RefuseNullBound(const BoundDecideClause &clause, const Expression &right) const;
	//! Replace every norm marker with an expression for a definition by that definition.
	void DesugarNorms(unique_ptr<Expression> &expr) const;
	unique_ptr<Expression> BindAggregate(DecideReducerKind kind, unique_ptr<Expression> child) const;
	//! `from`'s kind over `child`, carrying its alias, facts and `when`.
	unique_ptr<Expression> RebindReducer(const BoundDecideReducerExpression &from, unique_ptr<Expression> child) const;
	void CanonicalizeComparison(BoundComparisonExpression &comparison) const;

	void VerifyCanonicalComparison(const BoundComparisonExpression &comparison) const;

	//! Whether the key `key` holds `field` by construction: one class shows one value of it.
	bool KeyHoldsField(idx_t key, const DecideSignatureField &field) const;
	//! Gives every relation-qualified reducer over decisions in `expr` whose body has a field its signature and a
	//! scope of its own, counted over the rows its path keeps (language/guide.md §5.5).
	void SignQualifiedReducers(Expression &expr, const DecideReducerPath &path, idx_t source_clause_id,
	                           BoundDecide &decide) const;
	//! A clause's `per K` as the user wrote it.
	string PerText(const BoundDecideClause &clause) const;

	//! The `per` key a scoped expression is read under, for its frames' partition check (D75):
	//! its key and the key as written.
	struct FramePerKey {
		//! Into BoundDecide::keys; INVALID_INDEX for `per ()`, one class.
		idx_t key = DConstants::INVALID_INDEX;
		//! The scope as a message names it: `per D.depotID`, `the objective (per ())`.
		string text;
	};
	//! The frames of `expr` along `path`: one outside every reducer of its comparison
	//! stands at the comparison's root, one in a reducer's argument reads that reducer's
	//! members. `per` is the key of the scoped expression `expr` is the body of; null for
	//! `per row`, which no frame's timeline can span. `placed` marks each frame, which stands in one place.
	void PlaceFramesIn(const Expression &expr, const DecideReducerPath &path, const FramePerKey *per,
	                   BoundDecide &decide, vector<bool> &placed) const;

	//! Rebuild an additive chain from terms.
	unique_ptr<Expression> BuildAdditive(const vector<Atom> &atoms) const;
	//! Whether `side` spells one term with signs around it (`-(-max(e))`): its canonical
	//! form is the bare term, which only a rebuild gives.
	bool IsSignedSpine(const Expression &side, const vector<Atom> &atoms) const;

	//! `written_name` is what a plan prints for a function with aliases (`power` for `**`), empty for its primary.
	unique_ptr<Expression> BindOp(const string &name, unique_ptr<Expression> left, unique_ptr<Expression> right,
	                              const string &written_name = string()) const;
	//! Unary form, for the leading negative term of a rebuilt spine.
	unique_ptr<Expression> BindOp(const string &name, unique_ptr<Expression> operand,
	                              const string &written_name = string()) const;

	ClientContext &context;
	idx_t decide_index;
	//! The bound record, read where it is.
	const BoundDecide &bound;
	//! What a message quotes the user's text with.
	DecideSourceNames names;

	//! `expr` as a scope refusal quotes it: the text the user wrote for it, parenthesized where it binds looser than
	//! the operator it is an operand of (`parent_precedence`, as in RenderDecideSource).
	string Quote(const Expression &expr, int parent_precedence = 0) const;
};

} // namespace duckdb
