//===----------------------------------------------------------------------===//
//                         DeciDB
//
// duckdb/decidb/decide_settings.hpp
//
// The settings a user has: what the right value depends on is what the user wants, never how DeciDB works
// (language/decisions.md D97). The switches of the tests are registered where they act (decide_debug.hpp,
// direct_solve.hpp).
//
//===----------------------------------------------------------------------===//

#pragma once

#include "duckdb/common/common.hpp"
#include "duckdb/decidb/solver/solver_registry.hpp"

namespace duckdb {

class ClientContext;
struct DBConfig;

//! The default of `decide_time_limit`: the seconds one solve may run, on either backend.
static constexpr double DECIDE_DEFAULT_TIME_LIMIT_SECONDS = 300.0;

//! The most seconds one follow-up solve of a diagnosis may run, below `decide_time_limit`: a query that failed is not
//! followed by several solves of full length before the user sees a result.
static constexpr double DECIDE_DIAGNOSTIC_TIME_LIMIT_SECONDS = 60.0;

//! How finely an infeasible diagnosis reports (`diagnose_detail`).
enum class DiagnoseDetail : uint8_t {
	//! One repair per clause: a bound that reads data moves by one amount over all its rows (`x <= col + delta`).
	SUMMARY,
	//! One repair per row or group that needs it: which instances of a clause are in conflict, and by how much each.
	FULL
};

//! Register the settings. Each refuses a value out of its range when it is set, and one given when the database opened
//! when a query first reads it.
void RegisterDecideSettings(DBConfig &config);

//! The solver `decide_solver` names; an invalid handle for `auto`, which leaves the choice to DeciDB.
SolverBackend GetDecideSolver(ClientContext &context);

double GetDecideTimeLimit(ClientContext &context);

//! `decide_optimality_gap`: how far from the best possible an answer may be, as a fraction of it. 0 proves the optimum.
double GetDecideOptimalityGap(ClientContext &context);

DiagnoseDetail GetDiagnoseDetail(ClientContext &context);

//! The most values one range frame may read across its ranges (`decide_frame_limit`, default 10,000,000;
//! language/guide.md §5.6).
idx_t GetDecideFrameLimit(ClientContext &context);

} // namespace duckdb
