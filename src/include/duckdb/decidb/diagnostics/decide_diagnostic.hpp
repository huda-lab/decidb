//===----------------------------------------------------------------------===//
//                         DeciDB
//
// duckdb/decidb/diagnostics/decide_diagnostic.hpp
//
// The shared, structured diagnostic reporting surface. A state engine (unbounded or
// infeasible) populates a DecideDiagnostic, the DECIDE operator places it in a
// statement-scoped handoff, and the DIAGNOSE operator above reads it back as a flat,
// fixed-schema relation. Nothing else
// starts an engine: a query with no DIAGNOSE prefix never builds one of these. See
// context/docs/diagnostics/.
//
//===----------------------------------------------------------------------===//

#pragma once

#include "duckdb/common/common.hpp"
#include "duckdb/common/types/value.hpp"
#include "duckdb/decidb/solver/solver_result.hpp"
#include "duckdb/main/client_context_state.hpp"

namespace duckdb {

class ClientContext;
class DataChunk;
class DBConfig;
struct SolverResult;
struct ColumnProvenance;

//! One row of the relation DIAGNOSE returns: one finding, real columns, real types.
//! Empty strings (but `applies_to`, see there) and the `has_*` flag render as SQL NULL.
//!
//! The relation is
//!   outcome | clause | repair | kind | applies_to | objective
//! and `outcome` is carried once by the owning DecideDiagnostic, not per finding.
struct DiagnosticFinding {
	//! The constraint rule to edit as the user wrote it (`x <= 10`, `per depotID: sum(ship) by (depotID) <= stock`),
	//! or the declaration of an unbounded decision (`per routeID: ship(INT)`). Empty => NULL.
	string clause;
	//! The rule after the edit (`x <= 12.5`, `ship <= capacity + 25`), or the rule to add (`per routeID: ship <=
	//! <cap>`). Empty => NULL: a rule that can only be removed.
	string repair;
	//! What the edit is: `add offset` (a bound computed from data), `change literal` (a constant in the query),
	//! `remove rule` (a rule that cannot be loosened) or `add bound` (a decision nothing bounds). Empty => NULL.
	string kind;
	//! The instances the edit changes: `all`, the values of a rule's constraint key or of a decision's key (`D1`,
	//! `(D1, R2)`, listed with `, `), or rows counted from 1. NULL when `clause` is: a key value may be empty.
	string applies_to;
	//! The final row of an infeasible diagnosis: the objective once every edit applies, `+inf` / `-inf` when the
	//! edited query is unbounded. `has_objective` false => NULL.
	bool has_objective = false;
	double objective = 0.0;
};

//! Direction in which an unbounded decision variable escapes. Keep this typed across
//! the engine/builder boundary so presentation spellings cannot disagree.
enum class EscapeDirection : uint8_t { POSITIVE, NEGATIVE };

//! One escaping decision, assembled by the engine and formatted by BuildUnboundedDiagnostic into its finding.
struct VarEscape {
	//! The decision's declaration as written (`per routeID: ship(INT)`), and the left side of the bound to add, its
	//! name under the same `per` (`per routeID: ship`).
	string declaration;
	string bound_lhs;
	EscapeDirection direction = EscapeDirection::POSITIVE;
	//! The escaping instances: `all`, else the decision-key values or the rows counted from 1, in instance order.
	string applies_to;
};

//! The infeasible engine's setting. Read once per solve.
struct DecideDiagParams {
	//! Infeasible slack-scope policy (T3). "query" (default): one slack per SQL-level
	//! knob — a data-backed RHS (`x <= col`) reports a virtual query offset
	//! (`x <= col + delta`). "expanded": one slack per emitted
	//! relaxable row/group — a diagnostic profile, not a directly pasteable SQL edit.
	string slack_scope = "query";
};

//! Structured diagnosis produced by a state engine and rendered by the DIAGNOSE
//! operator. Shared across all diagnosis states so output stays consistent.
struct DecideDiagnostic {
	bool valid = false; //!< false => nothing diagnosed
	//! "infeasible" / "unbounded" / "feasible" / "infeasible or unbounded". The whole `outcome` column, in one place:
	//! every finding of one diagnosis shares it.
	string outcome;
	vector<DiagnosticFinding> findings;
};

//! Statement-scoped handoff backed by ClientContextState. The DECIDE operator writes it
//! during Finalize; the DIAGNOSE operator sitting above it in the same plan consumes it
//! once the child pipeline is done. Written ONLY under DIAGNOSE — an unprefixed query
//! never diagnoses, and the value is cleared on read.
class DecideDiagnosticState : public ClientContextState {
public:
	DecideDiagnostic latest;
};

//! Key under which DecideDiagnosticState is registered on the ClientContext.
static constexpr const char *DECIDE_DIAGNOSTIC_STATE_KEY = "decide_diagnostics";

//! Build the unbounded diagnosis: one finding per escaping decision, `clause` its declaration, `repair` the bound to
//! add without inventing it (`per routeID: ship <= <cap>`, `>= <floor>` for one falling), `kind` `add bound` and
//! `applies_to` its escaping instances. Precondition: `escapes` is non-empty; the caller reports the outcome alone
//! when the ray names nothing.
DecideDiagnostic BuildUnboundedDiagnostic(const vector<VarEscape> &escapes);

//! The kinds of an infeasible edit (the `kind` column).
static constexpr const char *REPAIR_ADD_OFFSET = "add offset";
static constexpr const char *REPAIR_CHANGE_LITERAL = "change literal";
static constexpr const char *REPAIR_REMOVE_RULE = "remove rule";

//! One least-change edit the infeasible (elastic) engine found: the clause as the user wrote it (`label`), the rule
//! after the edit (`suggestion`, empty for a rule that can only be removed), what kind of edit it is and the
//! instances it changes. All fields are pre-formatted strings so the builder is pure layout.
struct ClauseEdit {
	//! The edit of one end of a range clause (a BETWEEN half, or an arm of an `=` that stage 05 split in two), as the
	//! row it was read from states it. `SpellRangeEdits` turns the ends of one clause into one edit of the whole.
	struct MovedEnd {
		idx_t source_clause_id = DConstants::INVALID_INDEX; //!< INVALID_INDEX => an edit of a whole clause
		char sense = '=';                                   //!< the row's sense: '>' moves a lower end, '<' an upper
		string lhs;                                         //!< the clause's left side
		string bound;                                       //!< the end's bound after the move
	};
	string kind = REPAIR_CHANGE_LITERAL; //!< REPAIR_ADD_OFFSET, REPAIR_CHANGE_LITERAL or REPAIR_REMOVE_RULE
	string label;                        //!< the constraint as the user wrote it
	string suggestion;                   //!< the constraint after the edit; empty for a removal
	//! The instances the edit changes (DiagnosticFinding::applies_to): `all` in the `query` slack scope.
	string applies_to = "all";
	MovedEnd moved;
};

//! Build the infeasible diagnosis from the minimal edit list the elastic engine produced: exactly one finding per
//! edit, keyed by the clause as written, then, when `has_objective`, a final row holding only `objective`: the
//! optimum once every edit applies, `+inf` / `-inf` when the edited query is unbounded.
//! Precondition: `edits` non-empty (the caller reports the outcome alone otherwise).
DecideDiagnostic BuildInfeasibleDiagnostic(const vector<ClauseEdit> &edits, bool has_objective = false,
                                           double objective = 0.0);

//! Build the one-row diagnosis that holds only its outcome: a query that solved (`feasible`), and a failure whose
//! state is known but whose cause no engine could name.
DecideDiagnostic BuildOutcomeDiagnostic(const string &outcome);

//! The columns of the relation DIAGNOSE returns. One definition, read by the logical
//! operator (to resolve its types) and by the physical operator (to fill the chunk).
void GetDecideDiagnoseSchema(vector<string> &names, vector<LogicalType> &types);

//! Write `diag` into `output` starting at finding `offset`, advancing it past what fit.
//! The single renderer of the DIAGNOSE relation.
void RenderDecideDiagnostic(const DecideDiagnostic &diag, idx_t &offset, DataChunk &output);

//! Store `diag` in the statement-scoped handoff so the DIAGNOSE operator above this
//! DECIDE can consume it once the child pipeline finishes. Written only under DIAGNOSE.
void StashDecideDiagnostic(ClientContext &context, DecideDiagnostic diag);

//! Invalidate any waiting diagnosis, so a DIAGNOSE can never report a finding belonging
//! to an earlier statement.
void ClearDecideDiagnostic(ClientContext &context);

//! Read back (and consume) the diagnosis the DECIDE operator handed off during this
//! statement. An invalid result means the solve succeeded and nothing was diagnosed.
DecideDiagnostic TakeDecideDiagnostic(ClientContext &context);

//===----------------------------------------------------------------------===//
// Engine TUNING settings. Nothing here starts a diagnosis — only the DIAGNOSE
// prefix does that. These configure how the engine works once it is running.
//===----------------------------------------------------------------------===//

//! Register the sticky DECIDE session settings: the infeasible slack scope and the L0 tolerance. Called once at
//! DBConfig setup; each set-callback validates its value so a typo fails fast at SET
//! time.
void RegisterDecideDiagnosticOptions(DBConfig &config);

//! Read the L0 (norm(e, 0)) nonzero threshold from the session settings (default
//! 1e-4). Clamped to the floor (>= 1e-5) so the indicator link is always enforced.
double GetDecideL0Tolerance(ClientContext &context);

//! The most values one range frame may read across its ranges (`decide_frame_limit`, default 10,000,000;
//! language/guide.md §5.6).
idx_t GetDecideFrameLimit(ClientContext &context);

//! Read the relative MIP gap a query's solve may stop at (`decide_mip_gap`, default 0: prove the optimum).
double GetDecideMipGap(ClientContext &context);

//! Read the infeasible engine's slack scope from the session settings, falling back to the default.
DecideDiagParams GetDecideDiagnosticParams(ClientContext &context);

} // namespace duckdb
