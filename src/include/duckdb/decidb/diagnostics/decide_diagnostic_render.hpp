//===----------------------------------------------------------------------===//
//                         DeciDB
//
// duckdb/decidb/diagnostics/decide_diagnostic_render.hpp
//
// Clause rendering for DECIDE diagnostics: turn a solved model row back into the
// SQL text the user wrote, and build the LOOSEN / offset edits quoted against it.
// Split out of decide_diagnostic_engines so the engines file holds only search
// and repair logic. Internal to the diagnostics layer — the nested namespace
// keeps these deliberately generic names (FormatNum, SenseStr, ...) out of
// `duckdb`.
//
//===----------------------------------------------------------------------===//

#pragma once

#include "duckdb/decidb/diagnostics/decide_diagnostic.hpp"
#include "duckdb/decidb/formulation/ilp_model.hpp"

namespace duckdb {
namespace decide_render {

//! Compact numeric formatting for user-facing constraint text (drops trailing
//! zeros: 12.5 not 12.500000, 10 not 10.0).
string FormatNum(double v);

//! Clean the sub-tolerance noise of a value the diagnosis reports or compares but that
//! is no edit (the achievable objective, a repair cost): snap to the nearest integer when
//! within the feasibility tolerance (plus arithmetic noise) of one, otherwise trim a
//! genuinely fractional value to a fixed absolute precision. Never applied to an edit's
//! amount, which SnapToPrecision alone rounds.
double SnapDiagnosticValue(double v);

//! Which way an amount rounds to its printed precision: to the nearest tick, or to the
//! nearest tick at least as far from zero as the amount.
enum class RoundDirection : uint8_t { NEAREST, OUTWARD };

//! Round a repair amount to the last decimal that is meaningful at its own magnitude, in
//! `direction`. The one rounding an amount gets.
double SnapToPrecision(double v, RoundDirection direction);

//! Render a row's LHS as the user wrote it when the model carries a source
//! spelling, falling back to rebuilding it from the row's own coefficients.
string SourceAwareLhs(const SolverModel &model, const ModelConstraint &row, const vector<ColumnProvenance> &columns);

//! The written RHS spelling for a row, or empty when the model has none to honour.
string SourceWrittenRhs(const SolverModel &model, const ConstraintProvenance &provenance);

//! SourceAwareLhs for a quadratic row.
string SourceAwareQuadraticLhs(const SolverModel &model, const SolverModel::QuadraticConstraint &row,
                               const vector<ColumnProvenance> &columns);

//! The source clause a row came from, or null for a row with no clause. A label quotes it
//! (QuoteWrittenClause, QuoteEditedClause) so it reads as the clause the user typed.
const ConstraintSourceInfo *FindConstraintSource(const SolverModel &model, const ConstraintProvenance &provenance);

//! Render a row's RHS from its source spelling, falling back to `fallback`.
string SourceAwareRhs(const SolverModel &model, const ConstraintProvenance &provenance, double fallback);

//! Whether a row of `source` is one end of a range clause the user wrote as one: a half of a BETWEEN, or an arm of an
//! `=` that stage 05 split into `<=` and `>=`. A message quotes the whole clause (QuoteWrittenClause), and an edit
//! spells it back as a BETWEEN with the end moved (SpellRangeEdits). A BETWEEN whose halves do not read as one range
//! (a canonicalization that turned one half around) is not.
bool IsRangeEnd(const SolverModel &model, idx_t source_clause_id, char sense);

//! A class's key values as `applies_to` lists them: a key's one value as its text (`D1`), a composite key's in
//! parentheses (`(D1, R2)`), a NULL as `NULL`, and a value whose bare text would be misread as SQL writes it
//! (`'a, b'`, `''`, `'NULL'`).
string KeyValuesText(const vector<Value> &values);

//! Replace the edits of a range clause's ends by one edit of the clause: `x BETWEEN lo AND hi` with the moved ends
//! spelled and the other end as written; both ends moved make one edit, an `add offset` when either end reads data
//! and a `change literal` when both are constants. Other edits pass through. Ends merge when they apply to the same
//! instances.
vector<ClauseEdit> SpellRangeEdits(vector<ClauseEdit> edits, const SolverModel &model);

//! The `change literal` edit of a constraint, from its rendered LHS + sense + RHS and the solved slack `amount`
//! (signed; for `=` it is the net s⁺−s⁻).
ClauseEdit MakeLoosenEdit(const ConstraintProvenance &prov, const ConstraintSourceInfo *source, const string &lhs,
                          double rhs, char sense, double amount);

//! The findings one emitted row stands for (D28), each with the instances it applies to. In the query slack scope,
//! the edit itself, applying to `all`. In the expanded one: one per class of its group's `per` key (the class's key
//! values); the kept row a per-row row of a clause with no `per` key was emitted at; the group a group's row of a
//! clause with no `per` key states one constraint in; `all` for `per ()` and a row that names no group.
vector<ClauseEdit> FanOutByClass(ClauseEdit edit, const ConstraintProvenance &prov, const SolverModel &model,
                                 bool expanded);

//! Name the clauses whose rows can never be satisfied by any assignment, each as a `change literal` edit whose
//! repair leaves the bound to the user (`sum(x) >= <bound>`). `expanded` reports a grouped clause once per class
//! (FanOutByClass), as the elastic readback does in that scope.
vector<ClauseEdit> CollectUnreachableClauses(const SolverModel &model, const vector<ColumnProvenance> &columns,
                                             bool expanded);

//! The `add offset` edit of a clause whose bound reads data: its slack folded into one offset over the bound as
//! written (`x <= col + delta`; `>=` loosens downward → `col - delta`; `=` by its signed slack), a strict `<` / `>`
//! keeping its operator.
ClauseEdit MakeVirtualOffsetEdit(const ConstraintProvenance &prov, const ConstraintSourceInfo *source,
                                 const string &lhs, const string &rhs_text, char sense, double delta);

} // namespace decide_render
} // namespace duckdb
