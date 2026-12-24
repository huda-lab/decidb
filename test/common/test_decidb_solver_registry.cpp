#include "catch.hpp"

#include "duckdb/decidb/solver/ilp_solver.hpp"
#include "duckdb/decidb/solver/solver_registry.hpp"
#include "duckdb.hpp"
#include "duckdb/main/config.hpp"

#include <string>

using namespace duckdb;

// The registry is the single table naming every backend DeciDB can run. These
// assertions are about the TABLE, not about any solve: that every entry answers
// every question, that the invariant making selection total holds (the last entry
// is always available), and that capability declarations are present rather than
// left to a default nobody wrote down.
//
// Constructs come back BY VALUE from SolverBackend::Constructs(), which is where the
// DECIDB_NATIVE_CONSTRUCTS mask is applied for every backend, so these read the same
// table the pipeline reads.
TEST_CASE("DeciDB solver registry", "[decidb][solver][registry]") {
	auto &backends = SolverRegistry::Backends();

	SECTION("every registered backend answers every question") {
		REQUIRE(!backends.empty());
		for (auto &backend : backends) {
			REQUIRE(backend.IsValid());
			CHECK(std::string(backend.Name()).size() > 0);
			// Both probes must be callable on any host. IsAvailable() may answer
			// false — that is a fact about the machine, not a gap in the table.
			(void)backend.IsAvailable();
			(void)backend.ModelClasses();
			(void)backend.Constructs();
		}
	}

	SECTION("selection is total: the last entry is always available") {
		// SelectSolverBackend walks the table in order and takes the first available
		// entry. It can only be total because the fallback backend is unconditional.
		CHECK(backends.back().IsAvailable());
	}

	SECTION("lookup by name is case-insensitive and rejects unknown names") {
		for (auto &backend : backends) {
			std::string name = backend.Name();
			CHECK(SolverRegistry::Find(name) == backend);
			std::string shouted = name;
			for (auto &c : shouted) {
				c = static_cast<char>(::toupper(static_cast<unsigned char>(c)));
			}
			CHECK(SolverRegistry::Find(shouted) == backend);
		}
		CHECK(!SolverRegistry::Find("no-such-solver").IsValid());
	}

	SECTION("both backends declare their capability table") {
		SolverBackend gurobi = SolverRegistry::Find("gurobi");
		SolverBackend highs = SolverRegistry::Find("highs");
		REQUIRE(gurobi.IsValid());
		REQUIRE(highs.IsValid());

		// HiGHS is the floor: plain linear and convex quadratic objectives only.
		// Every model-class flag false means a query needing one is refused, and
		// every construct flag false means everything arrives fully lowered.
		auto highs_classes = highs.ModelClasses();
		CHECK(!highs_classes.quadratic_constraints);
		CHECK(!highs_classes.nonconvex_quadratic);
		CHECK(!highs_classes.miqp);
		CHECK(!highs_classes.singular_quadratic);
		auto highs_constructs = highs.Constructs();
		CHECK(!highs_constructs.abs);
		CHECK(!highs_constructs.min_max);
		CHECK(!highs_constructs.not_equal);

		// Gurobi takes every model class DeciDB can build. Its construct flags are
		// declared as they are implemented, each with the loader symbol behind it,
		// so this only asserts the model-class gates it must always satisfy.
		auto gurobi_classes = gurobi.ModelClasses();
		CHECK(gurobi_classes.quadratic_constraints);
		CHECK(gurobi_classes.nonconvex_quadratic);
		CHECK(gurobi_classes.miqp);
	}

	SECTION("the backend DeciDB picks is the first available one") {
		for (auto &backend : backends) {
			if (backend.IsAvailable()) {
				CHECK(SelectSolverBackend() == backend);
				break;
			}
		}
	}
}

// DuckDB stores a setting given when the database opens without running its callback, so the query that reads it is
// what refuses a value out of its range (decide_settings.cpp).
TEST_CASE("DeciDB settings given when the database opens", "[decidb][settings]") {
	struct Case {
		const char *name;
		const char *refused;
		const char *message;
	};
	const Case cases[] = {
	    {"decide_solver", "cplex", "decide_solver must be one of 'auto', 'gurobi', 'highs'; got 'cplex'"},
	    {"decide_time_limit", "0", "decide_time_limit must be > 0; got 0"},
	    {"decide_optimality_gap", "-1", "decide_optimality_gap must be >= 0; got -1"},
	    {"diagnose_detail", "x", "diagnose_detail must be 'summary' or 'full'; got 'x'"},
	};
	const std::string infeasible = "DIAGNOSE SELECT x FROM range(2) t(i) DECIDE x(BOOL) SUCH THAT sum(x) >= 3";
	for (auto &item : cases) {
		DBConfig config;
		config.SetOptionByName(item.name, Value(item.refused));
		DuckDB db(nullptr, &config);
		Connection con(db);
		auto result = con.Query(infeasible);
		REQUIRE(result->HasError());
		CHECK(result->GetError() == std::string("Invalid Input Error: ") + item.message);
	}

	DBConfig config;
	config.SetOptionByName("decide_solver", Value("HiGHS"));
	config.SetOptionByName("decide_time_limit", Value("10"));
	DuckDB db(nullptr, &config);
	Connection con(db);
	auto result = con.Query(infeasible);
	REQUIRE(!result->HasError());
	CHECK(result->RowCount() == 1);
}
