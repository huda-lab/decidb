#include "catch.hpp"
#include "test_helpers.hpp"

#include "duckdb/common/serializer/binary_deserializer.hpp"
#include "duckdb/common/serializer/binary_serializer.hpp"
#include "duckdb/common/serializer/memory_stream.hpp"
#include "duckdb/optimizer/decide/decide_expression_builder.hpp"
#include "duckdb/parser/expression/columnref_expression.hpp"
#include "duckdb/parser/expression/comparison_expression.hpp"
#include "duckdb/parser/parser.hpp"
#include "duckdb/parser/query_node/select_node.hpp"
#include "duckdb/parser/statement/select_statement.hpp"
#include "duckdb/planner/operator/decide/logical_decide.hpp"
#include "duckdb/planner/expression/bound_constant_expression.hpp"
#include "duckdb/planner/expression/bound_columnref_expression.hpp"
#include "duckdb/planner/expression/bound_decide_null_test_expression.hpp"
#include "duckdb/planner/expression/bound_decide_reducer_expression.hpp"
#include "duckdb/planner/expression/bound_function_expression.hpp"
#include "duckdb/planner/expression/bound_operator_expression.hpp"
#include "duckdb/planner/expression/bound_reference_expression.hpp"
#include "duckdb/planner/expression_iterator.hpp"

#include <functional>

using namespace duckdb;

namespace {

//! The key table came through a round trip whole: every key's text and elements.
void RequireSameKeys(const LogicalDecide &after, const LogicalDecide &before) {
	REQUIRE(after.bound.keys.size() == before.bound.keys.size());
	for (idx_t i = 0; i < before.bound.keys.size(); i++) {
		auto &key = before.bound.keys[i];
		auto &copy = after.bound.keys[i];
		REQUIRE(copy.text == key.text);
		REQUIRE(copy.elements.size() == key.elements.size());
		for (idx_t e = 0; e < key.elements.size(); e++) {
			REQUIRE(copy.elements[e].name == key.elements[e].name);
			REQUIRE(copy.elements[e].null_mode == key.elements[e].null_mode);
			REQUIRE(copy.elements[e].expression->Equals(*key.elements[e].expression));
		}
	}
}

//! The index of the key written as `text`.
idx_t KeyWritten(const LogicalDecide &decide, const string &text) {
	for (idx_t i = 0; i < decide.bound.keys.size(); i++) {
		if (decide.bound.keys[i].text == text) {
			return i;
		}
	}
	FAIL("no key written as " << text);
	return DConstants::INVALID_INDEX;
}

//! The DECIDE node inside an extracted plan, wherever the projection put it.
LogicalDecide *FindDecide(LogicalOperator &op) {
	if (op.type == LogicalOperatorType::LOGICAL_DECIDE) {
		return &op.Cast<LogicalDecide>();
	}
	for (auto &child : op.children) {
		if (auto *found = FindDecide(*child)) {
			return found;
		}
	}
	return nullptr;
}

//! A bound (unoptimized) plan for `query`, plus a copy of it made by round-tripping
//! through serialization. `LogicalOperator::Copy` is the round trip: it serializes to
//! a stream and deserializes back, so anything the wire format drops is missing from
//! the copy. Extraction runs the optimizer unless it is switched off, and stage 05's
//! output is deliberately not serializable, so it must be off here.
void SetUp(Connection &con) {
	REQUIRE_NO_FAIL(con.Query("SET disabled_optimizers TO 'decide_optimizer'"));
	REQUIRE_NO_FAIL(con.Query("CREATE TABLE region(r_key INTEGER, r_name VARCHAR)"));
	REQUIRE_NO_FAIL(con.Query("INSERT INTO region VALUES (1, 'east'), (2, 'west')"));
	REQUIRE_NO_FAIL(con.Query("CREATE TABLE site(s_key INTEGER, r_key INTEGER, cap INTEGER)"));
	REQUIRE_NO_FAIL(con.Query("INSERT INTO site VALUES (10, 1, 40), (11, 1, 25), (12, 2, 60)"));
}

//! The DIAGNOSE wrapper inside a plan, wherever the projection put it.
LogicalOperator *FindDiagnose(LogicalOperator &op) {
	if (op.type == LogicalOperatorType::LOGICAL_DECIDE_DIAGNOSE) {
		return &op;
	}
	for (auto &child : op.children) {
		if (auto *found = FindDiagnose(*child)) {
			return found;
		}
	}
	return nullptr;
}

//! `op` copied by round-tripping through serialization.
//!
//! Deserializing an expression tree resolves catalog references, so it needs a live
//! transaction; `ExtractPlan` runs in one of its own and closes it behind itself.
duckdb::unique_ptr<LogicalOperator> RoundTrip(Connection &con, LogicalOperator &op) {
	REQUIRE_NO_FAIL(con.Query("BEGIN TRANSACTION"));
	auto copied = op.Copy(*con.context);
	REQUIRE_NO_FAIL(con.Query("COMMIT"));
	return copied;
}

//! Bind data that compares by a number.
struct NumberedBindData : public FunctionData {
	explicit NumberedBindData(idx_t number) : number(number) {
	}
	idx_t number;
	duckdb::unique_ptr<FunctionData> Copy() const override {
		return make_uniq<NumberedBindData>(number);
	}
	bool Equals(const FunctionData &other) const override {
		return other.Cast<NumberedBindData>().number == number;
	}
};

//! Parse exactly one SELECT-shaped statement. DIAGNOSE is represented as a SELECT
//! over ShowRef too, so it intentionally belongs here.
duckdb::unique_ptr<SelectStatement> ParseSelect(const string &sql) {
	Parser parser;
	parser.ParseQuery(sql);
	REQUIRE(parser.statements.size() == 1);
	REQUIRE(parser.statements[0]->type == StatementType::SELECT_STATEMENT);
	return unique_ptr_cast<SQLStatement, SelectStatement>(std::move(parser.statements[0]));
}

//! Parsed-statement serialization is separate from bound logical-plan serialization.
//! Exercise its generated wire format directly so a lost parser-only DECIDE tag cannot
//! hide behind ParsedExpression::Equals (which does not consider every display flag).
duckdb::unique_ptr<SelectStatement> RoundTripStatement(const SelectStatement &statement) {
	Allocator allocator;
	MemoryStream stream(allocator);
	BinarySerializer::Serialize(statement, stream);
	stream.Rewind();
	return BinaryDeserializer::Deserialize<SelectStatement>(stream);
}

} // namespace

TEST_CASE("Parsed DECIDE statements survive ToString and binary round trips", "[decidb]") {
	const duckdb::vector<string> queries = {
	    // All public type markers, including several declarations.
	    "SELECT a, x, y, flag FROM t "
	    "DECIDE x(INT), y(REAL), flag(BOOL) "
	    "SUCH THAT x >= 0 AND y <= 2.5 AND flag IN (0, 1)",
	    // Keyed and query-wide declarations, and the split clause order. ToString
	    // canonicalizes both accepted orders to the single block after FROM.
	    "SELECT ship, cap DECIDE per D: ship(BOOL), per (): cap(REAL) FROM data D "
	    "SUCH THAT ship <= cap AND cap >= 0 MINIMIZE cap - SUM(ship)",
	    // A constraint's when plus a multi-column per, and a by.
	    "SELECT a, b, x FROM t DECIDE x(INT) "
	    "SUCH THAT when a > 0 per a, t.b: SUM(x) by (a, t.b) <= 2 AND x BETWEEN 0 AND 2",
	    // A reducer's own when and per, and the one- and many-relation colon forms.
	    "SELECT a, b, x FROM data D CROSS JOIN other T DECIDE per D: x(INT) "
	    "SUCH THAT SUM(when a > 0 per D: x) + AVG(per D, T: x) <= 10 "
	    "MAXIMIZE when b = 2: SUM(per D: x)",
	    // The objective's when, the two-level form, and NORM.
	    "SELECT a, b, x FROM t DECIDE x(REAL) "
	    "SUCH THAT norm(x - a, 1) <= (SELECT 3) "
	    "MAXIMIZE when a = 1: MAX(per a, b: SUM(x) by (a, b))",
	    // Quoted identifiers and the statement-level DIAGNOSE wrapper.
	    "DIAGNOSE SELECT \"from\", \"Choice\", \"limit\" FROM data AS \"select\" "
	    "DECIDE per \"select\": \"Choice\"(BOOL), per (): \"limit\"(INT) "
	    "SUCH THAT \"Choice\" <= \"limit\" AND \"limit\" <= 1",
	};

	for (auto &query : queries) {
		INFO(query);
		auto original = ParseSelect(query);
		auto rendered = original->ToString();
		INFO(rendered);

		auto reparsed = ParseSelect(rendered);
		REQUIRE(original->Equals(*reparsed));
		// A canonical rendering is stable, not merely parseable once.
		REQUIRE(reparsed->ToString() == rendered);

		auto deserialized = RoundTripStatement(*original);
		REQUIRE(original->Equals(*deserialized));
		// This pins FunctionExpression::is_operator and every private DECIDE tag:
		// losing one changes the rendered SQL even where Equals remains permissive.
		REQUIRE(deserialized->ToString() == rendered);
	}
}

TEST_CASE("Parsed DECIDE scope spellings survive ToString and binary round trips", "[decidb]") {
	// Round trips as above; nothing here is bound, so the tables need not exist.
	const duckdb::vector<string> queries = {
	    // Keyed, whole-query and per-row declarations, the last leaving no marker.
	    "SELECT a FROM t DECIDE per t.a, t: x(INT), per (): cap(REAL), per row: y(BOOL) "
	    "SUCH THAT x <= cap AND y <= 1",
	    // Scopes in front of constraints: a bare condition, when + per, per (), and the
	    // next constraint unscoped.
	    "SELECT a FROM t DECIDE x(INT) "
	    "SUCH THAT when a > 0 and b IS NOT NULL per a, t.b: SUM(x) BY (a) <= 2 "
	    "AND per (): SUM(x) <= 9 AND when a = 1: x <= 1 AND x >= 0",
	    // Scopes inside reducers, BY with an expression, the colon form with BY, and a
	    // scoped objective.
	    "SELECT a FROM t DECIDE x(INT) "
	    "SUCH THAT SUM(when a > 0 per t: x) BY (a, b + 1) <= 2 AND AVG(per D: x) BY () <= 3 "
	    "MAXIMIZE when a = 1 per (): SUM(x) BY ()",
	    // The split clause order, DIAGNOSE, and names that are keywords inside DECIDE.
	    "DIAGNOSE SELECT a DECIDE per \"per\": x(INT) FROM t "
	    "SUCH THAT per \"row\", \"by\": SUM(x) BY (\"per\") <= \"row\"",
	    // The deck examples 1-8 of the behaviour spec, as written and fully explicit.
	    "SELECT S.shipmentID FROM Shipment S JOIN Depot D USING (depotID) "
	    "DECIDE ship(INT), per D.depotID: reserve(REAL) "
	    "SUCH THAT ship <= 0.20 * sum(ship) "
	    "AND per (): sum(ship) <= networkCapacity "
	    "AND per D.depotID: reserve >= D.networkReserveShare * sum(S.demand) "
	    "AND per D.depotID: sum(ship) by (D.depotID) <= D.capacity "
	    "AND ship <= D.maxShipmentShare * sum(ship) by (D.depotID) "
	    "AND per D.depotID: reserve >= 0.10 * sum(S.demand) by (D.region) + 0.02 * sum(S.demand) by (D.country) "
	    "AND per D.depotID: sum(when S.priority: ship) by (D.depotID) <= D.priorityCapacity "
	    "AND per S.shipmentID: ship <= 0.25 * sum(ship) by (D.depotID, S.dispatchDay + S.transitDays)",
	    "SELECT S.shipmentID FROM Shipment S JOIN Depot D USING (depotID) "
	    "DECIDE ship(INT), per D.depotID: reserve(REAL) "
	    "SUCH THAT per row: ship <= 0.20 * sum(per row: ship) by () "
	    "AND per (): sum(per row: ship) by () <= networkCapacity "
	    "AND per D.depotID: reserve >= D.networkReserveShare * sum(per row: S.demand) by () "
	    "AND per D.depotID: sum(per row: ship) by (D.depotID) <= D.capacity "
	    "AND per row: ship <= D.maxShipmentShare * sum(per row: ship) by (D.depotID) "
	    "AND per D.depotID: reserve >= 0.10 * sum(per row: S.demand) by (D.region) "
	    "+ 0.02 * sum(per row: S.demand) by (D.country) "
	    "AND per D.depotID: sum(when S.priority per row: ship) by (D.depotID) <= D.priorityCapacity "
	    "AND per S.shipmentID: ship <= 0.25 * sum(per row: ship) by (D.depotID, S.dispatchDay + S.transitDays)",
	};

	for (auto &query : queries) {
		INFO(query);
		auto original = ParseSelect(query);
		auto rendered = original->ToString();
		INFO(rendered);

		auto reparsed = ParseSelect(rendered);
		REQUIRE(original->Equals(*reparsed));
		REQUIRE(reparsed->ToString() == rendered);

		auto deserialized = RoundTripStatement(*original);
		REQUIRE(original->Equals(*deserialized));
		REQUIRE(deserialized->ToString() == rendered);
	}

	// ToString prints the tail as the user wrote it; the tree renderer is what these pins check, so they clear the
	// source text (a statement built without the parser's text renders its tree).
	auto without_text = [](duckdb::unique_ptr<SelectStatement> statement) {
		statement->node->Cast<SelectNode>().decide->text = DecideSourceText();
		return statement;
	};
	REQUIRE(ParseSelect("SELECT a FROM t DECIDE x(INT) SUCH THAT when a = 1: x <= 1 AND x >= 0")->ToString() ==
	        "SELECT a FROM t DECIDE x INT SUCH THAT when a = 1: x <= 1 AND x >= 0");

	// A scope covers exactly one constraint: x >= 0 stays outside the WHEN.
	REQUIRE(without_text(ParseSelect("SELECT a FROM t DECIDE x(INT) SUCH THAT when a = 1: x <= 1 AND x >= 0"))
	            ->ToString() == "SELECT a FROM t DECIDE x INT SUCH THAT WHEN (a = 1): (x <= 1) AND (x >= 0)");

	// per row is the default written out, and a spelling of the scoping language like the
	// others (D19): it keeps a node of its own, prints back as written, and is not the
	// statement with the scope left out.
	auto spelled_out = without_text(ParseSelect("SELECT a FROM t DECIDE per row: x(INT) "
	                                            "SUCH THAT per row: SUM(per row: x) <= 1 AND per row: x <= 1"));
	auto implied = ParseSelect("SELECT a FROM t DECIDE x(INT) SUCH THAT SUM(x) <= 1 AND x <= 1");
	auto spelled_rendered = spelled_out->ToString();
	INFO(spelled_rendered);
	size_t per_row_count = 0;
	for (auto pos = spelled_rendered.find("PER ROW:"); pos != string::npos;
	     pos = spelled_rendered.find("PER ROW:", pos + 1)) {
		per_row_count++;
	}
	REQUIRE(per_row_count == 4);
	REQUIRE(ParseSelect(spelled_rendered)->Equals(*spelled_out));
	REQUIRE(!spelled_out->Equals(*implied));

	// The exact parse errors, and the generic one. The exception text is JSON,
	// so a quoted token is matched on its own rather than inside the message.
	auto rejects = [](const string &sql, const string &message, const string &token = "") {
		INFO(sql);
		Parser parser;
		REQUIRE_THROWS_WITH(parser.ParseQuery(sql), Catch::Contains(message) && Catch::Contains(token));
	};
	const string once = "an objective cannot have a per key";
	rejects("SELECT a FROM t DECIDE x(INT) SUCH THAT x <= 1 MAXIMIZE per a: SUM(x)", once);
	rejects("SELECT a FROM t DECIDE x(INT) SUCH THAT x <= 1 MINIMIZE when a = 1 per row: SUM(x)", once);
	// `per *` is `per row`, and a key in parentheses is the key.
	auto same = [](const string &sql, const string &meaning) {
		INFO(sql);
		REQUIRE(ParseSelect(sql)->Equals(*ParseSelect(meaning)));
	};
	same("SELECT a FROM t DECIDE per *: x INT SUCH THAT per *: SUM(per *: x) <= 1",
	     "SELECT a FROM t DECIDE per row: x INT SUCH THAT per row: SUM(per row: x) <= 1");
	same("SELECT a FROM t DECIDE per (a): x INT SUCH THAT per (a, b): SUM(per (t.a, b): x) <= 1",
	     "SELECT a FROM t DECIDE per a: x INT SUCH THAT per a, b: SUM(per t.a, b: x) <= 1");
	const string after_key = "syntax error at or near";
	rejects("SELECT a FROM t DECIDE x INT SUCH THAT per (a), b: SUM(x) <= 1", after_key, ",");
	rejects("SELECT a FROM t DECIDE x INT SUCH THAT per *, b: SUM(x) <= 1", after_key, ",");
	rejects("SELECT a FROM t DECIDE x INT SUCH THAT per (a + 1): SUM(x) <= 1",
	        "'a + 1' in a per key is not a column or a relation");
	rejects("SELECT a FROM t DECIDE x(INT) SUCH THAT per a + 1: SUM(x) <= 1",
	        "'a + 1' in a per key is not a column or a relation");
	rejects("SELECT a FROM t DECIDE per lower(a): x(INT) SUCH THAT x <= 1",
	        "'lower(a)' in a per key is not a column or a relation");
	rejects("SELECT a FROM t DECIDE x(INT) SUCH THAT SUM(per 5: x) <= 1",
	        "'5' in a per key is not a column or a relation");
	// Nothing may trail a scoped constraint (a `WHEN` after a clause is a plain syntax
	// error), and outside DECIDE nothing changed.
	rejects("SELECT a FROM t DECIDE x(INT) SUCH THAT per a: x <= 1 WHEN b", "syntax error at or near", "WHEN");
	rejects("SELECT SUM(x) BY (a) FROM t", "syntax error at or near", "BY");
	rejects("SELECT SUM(when a: x) FROM t", "syntax error at or near", "when");
}

TEST_CASE("The parsed DECIDE tree prints, parses, copies, compares and serializes", "[decidb]") {
	// The statement without the text the user wrote, so ToString prints the tree: every declaration, clause, scope
	// and reducer node (DecideDeclaration, DecideClause, DecideScope, DecideReducerExpression).
	auto tree_of = [](const string &sql) {
		auto statement = ParseSelect(sql);
		statement->node->Cast<SelectNode>().decide->text = DecideSourceText();
		return statement;
	};
	const string query =
	    "SELECT a FROM t DECIDE per t.a, t: x(INT), per (): cap(REAL), per row: y(BOOL) "
	    "SUCH THAT when a > 0 per a, t.b: sum(when a > 1 per t: x) by (a, b + 1) <= cap "
	    "AND per (): avg(per (): x) by () <= 3 AND per row: min(per row: y) <= 1 AND count(x) by (a) <= 2 "
	    "MAXIMIZE when a = 1 per (): sum(x) by ()";
	auto tree = tree_of(query);
	auto printed = tree->ToString();
	INFO(printed);
	auto reparsed = tree_of(printed);
	REQUIRE(tree->Equals(*reparsed));
	REQUIRE(reparsed->ToString() == printed);
	auto copy = tree->Copy();
	REQUIRE(tree->Equals(*copy));
	REQUIRE(copy->ToString() == printed);
	auto deserialized = RoundTripStatement(*tree);
	REQUIRE(tree->Equals(*deserialized));
	REQUIRE(deserialized->ToString() == printed);

	// A reducer node hashes by its parts: a copy hashes the same, another `per` or one more `by` does not.
	auto reducer_of = [&](const string &constraint) {
		auto statement = tree_of("SELECT a FROM t DECIDE x(INT) SUCH THAT " + constraint + " <= 1");
		auto &body = statement->node->Cast<SelectNode>().decide->constraints[0].body;
		return std::move(body->Cast<ComparisonExpression>().left);
	};
	auto reducer = reducer_of("sum(per a: x)");
	REQUIRE(reducer->GetExpressionClass() == ExpressionClass::DECIDE_REDUCER);
	REQUIRE(reducer->Hash() == reducer->Copy()->Hash());
	REQUIRE(reducer->Hash() != reducer_of("sum(per (): x)")->Hash());
	REQUIRE(reducer->Hash() != reducer_of("sum(per a: x) by ()")->Hash());
	// A plain call is no reducer node.
	REQUIRE(reducer_of("sum(x)")->GetExpressionClass() == ExpressionClass::FUNCTION);

	// Each part is compared: two statements that differ in one of them are not equal.
	const duckdb::vector<std::pair<string, string>> different = {
	    // a declaration's type, name and `per`
	    {"DECIDE x(INT) SUCH THAT x <= 1", "DECIDE x(REAL) SUCH THAT x <= 1"},
	    {"DECIDE x(INT) SUCH THAT x <= 1", "DECIDE x(INT), y(INT) SUCH THAT x <= 1"},
	    {"DECIDE per a: x(INT) SUCH THAT x <= 1", "DECIDE per b: x(INT) SUCH THAT x <= 1"},
	    {"DECIDE per (): x(INT) SUCH THAT x <= 1", "DECIDE per row: x(INT) SUCH THAT x <= 1"},
	    // a clause's scope, its body, and the number of clauses
	    {"DECIDE x(INT) SUCH THAT when a: x <= 1", "DECIDE x(INT) SUCH THAT when b: x <= 1"},
	    {"DECIDE x(INT) SUCH THAT when a: x <= 1", "DECIDE x(INT) SUCH THAT x <= 1"},
	    {"DECIDE x(INT) SUCH THAT per a: x <= 1", "DECIDE x(INT) SUCH THAT per a: x <= 2"},
	    {"DECIDE x(INT) SUCH THAT x <= 1", "DECIDE x(INT) SUCH THAT x <= 1 AND x >= 0"},
	    // the objective, its scope and its sense
	    {"DECIDE x(INT) SUCH THAT x <= 1 MAXIMIZE sum(x)", "DECIDE x(INT) SUCH THAT x <= 1 MINIMIZE sum(x)"},
	    {"DECIDE x(INT) SUCH THAT x <= 1 MAXIMIZE sum(x)", "DECIDE x(INT) SUCH THAT x <= 1"},
	    {"DECIDE x(INT) SUCH THAT x <= 1 MAXIMIZE sum(x)", "DECIDE x(INT) SUCH THAT x <= 1 MAXIMIZE when a: sum(x)"},
	    // a reducer's call, its scope and its `by`
	    {"DECIDE x(INT) SUCH THAT sum(per a: x) <= 1", "DECIDE x(INT) SUCH THAT avg(per a: x) <= 1"},
	    {"DECIDE x(INT) SUCH THAT sum(per a: x) <= 1", "DECIDE x(INT) SUCH THAT sum(when a: x) <= 1"},
	    {"DECIDE x(INT) SUCH THAT sum(x) by (a) <= 1", "DECIDE x(INT) SUCH THAT sum(x) by (b) <= 1"},
	    {"DECIDE x(INT) SUCH THAT sum(per a: x) by () <= 1", "DECIDE x(INT) SUCH THAT sum(per a: x) <= 1"},
	};
	for (auto &pair : different) {
		INFO(pair.first);
		INFO(pair.second);
		REQUIRE(!tree_of("SELECT a FROM t " + pair.first)->Equals(*tree_of("SELECT a FROM t " + pair.second)));
	}
	// A query with a DECIDE part is not the query without it.
	REQUIRE(!tree_of("SELECT a FROM t DECIDE x(INT) SUCH THAT x <= 1")->Equals(*ParseSelect("SELECT a FROM t")));
}

TEST_CASE("Parsed frame selectors survive ToString and binary round trips", "[decidb]") {
	// Every spelling of language/guide.md §5.6, in a clause, a reducer and the objective.
	const duckdb::vector<string> queries = {
	    "SELECT a FROM t DECIDE x(INT) SUCH THAT x >= at(previous: x) over (t.period within t.product) "
	    "AND at(first: t.cap) over (t.period desc) >= x AND x <= at(2 next else 0: x) over (t.period cyclic) "
	    "MINIMIZE sum(abs(x - at(last else x: x) over (t.period within t, t.product)))",
	    "SELECT a FROM t DECIDE x(INT) SUCH THAT sum(from 3 previous to previous every 2: x) over (t.period) <= 5 "
	    "AND avg(from first to last else 1: x) over (t.period desc cyclic within t.product) >= 1 "
	    "AND sum(when t.a > 0: count(from previous to next all: t.cap) over (t.period)) <= 9",
	    // An offset or a stride is an expression; `next`, `previous` and `every` still name columns.
	    "SELECT a FROM t DECIDE x(INT) SUCH THAT x <= at(1 + t.lag previous: x) over (t.period) "
	    "AND x <= at(next next: x) over (t.period) AND x <= at(previous previous: x) over (t.period) "
	    "AND x <= sum(from previous to every previous every every: x) over (t.period) "
	    "AND x <= sum(from -1 next to CASE WHEN t.a > 0 THEN previous ELSE 2 END next every (SELECT 2) all: x) "
	    "over (t.period)",
	};
	for (auto &query : queries) {
		INFO(query);
		auto original = ParseSelect(query);
		auto rendered = original->ToString();
		INFO(rendered);

		auto reparsed = ParseSelect(rendered);
		REQUIRE(original->Equals(*reparsed));
		REQUIRE(reparsed->ToString() == rendered);

		auto deserialized = RoundTripStatement(*original);
		REQUIRE(original->Equals(*deserialized));
		REQUIRE(deserialized->ToString() == rendered);
	}

	// The clause prints as typed; a frame with its defaults written (asc, an offset of 1, every 1, one timeline) is the
	// frame without them.
	REQUIRE(ParseSelect("SELECT a FROM t DECIDE x(INT) SUCH THAT x >= sum(from 1 previous to 1 next every 1: x) "
	                    "over (t.period asc within ())")
	            ->Equals(*ParseSelect("SELECT a FROM t DECIDE x(INT) SUCH THAT x >= sum(from previous to next: x) "
	                                  "over (t.period)")));
	// Frames that differ in one setting are different expressions.
	auto frame_of = [](const string &frame) {
		return ParseSelect("SELECT a FROM t DECIDE x(INT) SUCH THAT x >= " + frame);
	};
	const string base = "sum(from previous to next: x) over (t.period)";
	for (auto &other :
	     {"sum(from 2 previous to next: x) over (t.period)", "sum(from previous to t.a next: x) over (t.period)",
	      "sum(from previous to last: x) over (t.period)",
	      "sum(from previous to next every 2: x) over (t.period)", "sum(from previous to next all: x) over (t.period)",
	      "sum(from previous to next else 0: x) over (t.period)", "avg(from previous to next: x) over (t.period)",
	      "sum(from previous to next: x) over (t.period desc)", "sum(from previous to next: x) over (t.period cyclic)",
	      "sum(from previous to next: x) over (t.period within t.a)", "sum(from previous to next: x) over (t.other)"}) {
		INFO(other);
		REQUIRE(!frame_of(base)->Equals(*frame_of(other)));
	}
	REQUIRE(frame_of(base)->Equals(*frame_of(base)));

	// Outside a frame nothing changed: a window in a subquery of the clause, a window, AT TIME
	// ZONE and an ordered-set aggregate in the clause, a function named "at", and OVER in SQL.
	for (auto &sql : {"SELECT a FROM t DECIDE x(INT) SUCH THAT x <= (SELECT sum(v) OVER (ORDER BY v) FROM s LIMIT 1)",
	                  "SELECT a FROM t DECIDE x(INT) SUCH THAT when row_number() OVER () > 1: x <= 1",
	                  "SELECT a FROM t DECIDE x(INT) SUCH THAT when t.ts AT TIME ZONE 'UTC' > t.ts: x <= 1",
	                  "SELECT a FROM t DECIDE x(INT) SUCH THAT x <= (SELECT percentile_cont(0.5) WITHIN GROUP "
	                  "(ORDER BY v) FROM s)",
	                  "SELECT a FROM t DECIDE x(INT) SUCH THAT x <= \"at\"(t.a)",
	                  "SELECT sum(v) OVER (PARTITION BY a ORDER BY b), t.ts AT TIME ZONE 'UTC' FROM t"}) {
		INFO(sql);
		auto parsed = ParseSelect(sql);
		REQUIRE(ParseSelect(parsed->ToString())->Equals(*parsed));
	}

	auto rejects = [](const string &sql, const string &message, const string &token = "") {
		INFO(sql);
		Parser parser;
		REQUIRE_THROWS_WITH(parser.ParseQuery(sql), Catch::Contains(message) && Catch::Contains(token));
	};
	rejects("SELECT a FROM t DECIDE x(INT) SUCH THAT x >= at(prev: x) over (t.p)", "'prev' is not a frame position");
	rejects("SELECT a FROM t DECIDE x(INT) SUCH THAT x >= sum(from first to last evry 2: x) over (t.p)",
	        "'evry' is not a frame position");
	rejects("SELECT a FROM t DECIDE x(INT) SUCH THAT x >= at(first: x) over (t.p cyclc)",
	        "'cyclc' is not a frame keyword");
	rejects("SELECT a FROM t DECIDE x(INT) SUCH THAT x >= at(first: x) over (t.p within t.a + 1)",
	        "'t.a + 1' in within is not a column or a relation");
	rejects("SELECT a FROM t DECIDE x(INT) SUCH THAT x >= sum(from first to last: x, x) over (t.p)",
	        "a range frame reduces one expression, 'sum' has 2");
	rejects("SELECT a FROM t DECIDE x(INT) SUCH THAT x >= at(3 first: x) over (t.p)", "syntax error at or near",
	        "first");
	rejects("SELECT a FROM t DECIDE x(INT) SUCH THAT x >= at(previous else 0 else 1: x) over (t.p)",
	        "syntax error at or near", "else");
	// A frame is DECIDE syntax: outside a clause at(...) over (...) is no frame.
	rejects("SELECT at(previous: a) over (b) FROM t", "syntax error at or near");
}

namespace {

//! `sum(from 2 previous to next every 3: v) over (p)` as DeciDB 1.0 stored it, in a view say: each offset and the
//! stride a number, 1 where none is written.
struct FrameOfVersionOne {
	void Serialize(Serializer &serializer) const {
		serializer.WriteProperty<ExpressionClass>(100, "class", ExpressionClass::DECIDE_FRAME);
		serializer.WriteProperty<ExpressionType>(101, "type", ExpressionType::DECIDE_FRAME);
		serializer.WritePropertyWithDefault<string>(200, "reducer", "sum");
		serializer.WriteProperty<DecideFrameAnchor>(201, "from", DecideFrameAnchor::PREVIOUS);
		serializer.WritePropertyWithDefault<int64_t>(202, "from_k", 2);
		serializer.WriteProperty<DecideFrameAnchor>(203, "to", DecideFrameAnchor::NEXT);
		serializer.WritePropertyWithDefault<int64_t>(204, "to_k", 1);
		serializer.WritePropertyWithDefault<int64_t>(205, "every", 3);
		duckdb::unique_ptr<ParsedExpression> payload = make_uniq<ColumnRefExpression>("v");
		duckdb::unique_ptr<ParsedExpression> order = make_uniq<ColumnRefExpression>("p");
		serializer.WritePropertyWithDefault<duckdb::unique_ptr<ParsedExpression>>(207, "payload", payload);
		serializer.WritePropertyWithDefault<duckdb::unique_ptr<ParsedExpression>>(209, "order", order);
	}
};

} // namespace

TEST_CASE("A frame stored by DeciDB 1.0 reads back with its offsets and stride", "[decidb]") {
	Allocator allocator;
	MemoryStream stream(allocator);
	BinarySerializer::Serialize(FrameOfVersionOne(), stream);
	stream.Rewind();
	auto frame = BinaryDeserializer::Deserialize<ParsedExpression>(stream);
	REQUIRE(frame->ToString() == "sum(from 2 previous to next every 3: v) over (p)");
}

TEST_CASE("A placed frame survives a serialization round trip", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	SetUp(con);

	// The canonicalizer places each frame (DecideFrameSpec::rows, timeline_key, the names its messages use, its D75
	// partition key) and builds its signature field; execution reads all of it, so none may be lost on the wire. The
	// first frame stands under a `when` and a `per` its `within` does not hold; the second inside a reducer with a `by`
	// key, over decisions.
	auto plan = con.ExtractPlan("SELECT s_key FROM site JOIN region USING (r_key) DECIDE x(INT) "
	                            "SUCH THAT x <= 9 AND when site.cap > 10 per region.r_name: "
	                            "x >= at(2 previous else 1: x) over (site.cap desc within site.s_key) "
	                            "AND sum(at(first: x) over (site.s_key cyclic within region)) by (region.r_name) <= 9 "
	                            "MAXIMIZE sum(x)");
	auto *before = FindDecide(*plan);
	REQUIRE(before != nullptr);
	REQUIRE(before->bound.frames.size() == 2);
	auto &point = before->bound.frames[0];
	REQUIRE(point.rows != nullptr);
	REQUIRE(point.timeline_names == duckdb::vector<string> {"site.s_key"});
	REQUIRE(point.order_name == "site.cap");
	REQUIRE(point.partition_key != DConstants::INVALID_INDEX);
	REQUIRE_FALSE(point.partition_subject.empty());
	auto &reduced = before->bound.frames[1];
	REQUIRE(reduced.timeline_key != DConstants::INVALID_INDEX);
	bool frame_field = false;
	for (auto &signature : before->bound.signatures) {
		for (auto &field : signature.fields) {
			frame_field = frame_field || (field.kind == DecideSignatureFieldKind::FRAME && field.frame == 0);
		}
	}
	REQUIRE(frame_field);

	auto copied = RoundTrip(con, *plan);
	auto *after = FindDecide(*copied);
	REQUIRE(after != nullptr);
	REQUIRE(after->bound.frames.size() == before->bound.frames.size());
	for (idx_t i = 0; i < before->bound.frames.size(); i++) {
		auto &b = before->bound.frames[i];
		auto &a = after->bound.frames[i];
		REQUIRE(a.from == b.from);
		REQUIRE(Expression::Equals(a.from_offset, b.from_offset));
		REQUIRE(a.descending == b.descending);
		REQUIRE(a.cyclic == b.cyclic);
		REQUIRE((a.fallback != nullptr) == (b.fallback != nullptr));
		REQUIRE(a.within_key == b.within_key);
		REQUIRE(a.text == b.text);
		REQUIRE((a.rows != nullptr) == (b.rows != nullptr));
		REQUIRE(a.timeline_key == b.timeline_key);
		REQUIRE(a.timeline_names == b.timeline_names);
		REQUIRE(a.order_name == b.order_name);
		REQUIRE(a.partition_key == b.partition_key);
		REQUIRE(a.partition_subject == b.partition_subject);
	}
	REQUIRE(after->bound.signatures.size() == before->bound.signatures.size());
	for (idx_t i = 0; i < before->bound.signatures.size(); i++) {
		REQUIRE(after->bound.signatures[i].fields.size() == before->bound.signatures[i].fields.size());
		for (idx_t j = 0; j < before->bound.signatures[i].fields.size(); j++) {
			REQUIRE(after->bound.signatures[i].fields[j].kind == before->bound.signatures[i].fields[j].kind);
			REQUIRE(after->bound.signatures[i].fields[j].frame == before->bound.signatures[i].fields[j].frame);
		}
	}
}

TEST_CASE("A placed range frame survives a serialization round trip", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	SetUp(con);

	// A range carries its reducer, both ends with their offsets, its step and its policy beside a point's fields;
	// execution reads each.
	auto plan = con.ExtractPlan("SELECT s_key FROM site JOIN region USING (r_key) DECIDE x(INT) "
	                            "SUCH THAT x <= 9 AND sum(from 2 previous to site.cap next every site.s_key all: x) "
	                            "over (site.cap within region) <= 9 "
	                            "AND x <= avg(from first to last else 0.5: site.cap) over (site.s_key cyclic) "
	                            "MAXIMIZE sum(x)");
	auto *before = FindDecide(*plan);
	REQUIRE(before != nullptr);
	REQUIRE(before->bound.frames.size() == 2);
	REQUIRE(before->bound.frames[0].range);
	REQUIRE(before->bound.frames[0].reducer == DecideReducerKind::SUM);
	REQUIRE(before->bound.frames[1].reducer == DecideReducerKind::AVG);
	REQUIRE(before->bound.frames[1].fallback != nullptr);

	auto copied = RoundTrip(con, *plan);
	auto *after = FindDecide(*copied);
	REQUIRE(after != nullptr);
	REQUIRE(after->bound.frames.size() == before->bound.frames.size());
	for (idx_t i = 0; i < before->bound.frames.size(); i++) {
		auto &b = before->bound.frames[i];
		auto &a = after->bound.frames[i];
		REQUIRE(a.range == b.range);
		REQUIRE(a.reducer == b.reducer);
		REQUIRE(a.from == b.from);
		REQUIRE(Expression::Equals(a.from_offset, b.from_offset));
		REQUIRE(a.to == b.to);
		REQUIRE(Expression::Equals(a.to_offset, b.to_offset));
		REQUIRE(Expression::Equals(a.stride, b.stride));
		REQUIRE(a.all == b.all);
		REQUIRE((a.fallback != nullptr) == (b.fallback != nullptr));
		REQUIRE(a.text == b.text);
	}
}

TEST_CASE("Bound DECIDE plans survive a serialization round trip", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	SetUp(con);

	// `r_name` is referenced ONLY by the keyed declaration. Its column ref lives in the
	// key table, which column pruning reads, so a round trip that loses the table loses
	// the keyed scope's key.
	// `ship <= cap * open` is the one shape canonicalization has to move -- a bound that
	// CONTAINS a decision -- so it is the only thing that populates source_lhs/source_rhs.
	auto plan = con.ExtractPlan("SELECT s_key, ship FROM site JOIN region USING (r_key) "
	                            "DECIDE per region: ship(INT), open(BOOL) "
	                            "SUCH THAT ship <= cap * open AND SUM(ship) <= 100 AND ship BETWEEN 1 AND 50 "
	                            "MAXIMIZE SUM(ship) + 5");
	auto *before = FindDecide(*plan);
	REQUIRE(before != nullptr);
	REQUIRE_FALSE(before->optimized);

	auto copied = RoundTrip(con, *plan);
	auto *after = FindDecide(*copied);
	REQUIRE(after != nullptr);

	// Keyed scopes and the keys they name, which the previous hand-written serializer
	// dropped entirely.
	REQUIRE(after->bound.keyed_scopes.size() == before->bound.keyed_scopes.size());
	REQUIRE(after->bound.keyed_scopes.size() == 1);
	REQUIRE(after->bound.keyed_scopes[0].key == before->bound.keyed_scopes[0].key);
	REQUIRE(!before->bound.keys[before->bound.keyed_scopes[0].key].elements.empty());
	RequireSameKeys(*after, *before);

	// Per-variable scope assignment.
	REQUIRE(after->bound.variable_scopes.size() == before->bound.variable_scopes.size());
	for (idx_t i = 0; i < before->bound.variable_scopes.size(); i++) {
		REQUIRE(after->bound.variable_scopes[i].scope == before->bound.variable_scopes[i].scope);
		REQUIRE(after->bound.variable_scopes[i].keyed_scope_idx == before->bound.variable_scopes[i].keyed_scope_idx);
	}

	// Display provenance: the span of each clause and of its canonical left side, and the sides canonicalization
	// merged.
	REQUIRE(after->bound.constraint_sources.size() == before->bound.constraint_sources.size());
	REQUIRE(!after->bound.constraint_sources.empty());
	bool saw_written_form = false;
	bool saw_between_halves = false;
	for (idx_t i = 0; i < before->bound.constraint_sources.size(); i++) {
		auto &b = before->bound.constraint_sources[i];
		auto &a = after->bound.constraint_sources[i];
		REQUIRE(a.canonical_lhs == b.canonical_lhs);
		REQUIRE(a.canonical_rhs == b.canonical_rhs);
		REQUIRE(a.canonical_cmp == b.canonical_cmp);
		REQUIRE(a.qualifier == b.qualifier);
		REQUIRE(a.rhs_kind == b.rhs_kind);
		REQUIRE(a.canonical_differs == b.canonical_differs);
		REQUIRE(a.source_lhs == b.source_lhs);
		REQUIRE(a.source_rhs == b.source_rhs);
		REQUIRE(a.source_rhs_reads_data == b.source_rhs_reads_data);
		REQUIRE(a.location == b.location);
		REQUIRE(a.lhs_location == b.lhs_location);
		REQUIRE(a.between_partner == b.between_partner);
		REQUIRE(a.between_upper == b.between_upper);
		// Every clause of this query was written, so it has a span.
		REQUIRE(b.location.IsValid());
		saw_written_form = saw_written_form || !b.source_rhs.empty();
		saw_between_halves = saw_between_halves || b.between_partner != DConstants::INVALID_INDEX;
	}
	REQUIRE(saw_written_form);
	// The two halves of the BETWEEN link to each other.
	REQUIRE(saw_between_halves);

	REQUIRE(after->bound.written_objective == before->bound.written_objective);
	REQUIRE(after->bound.canonical_objective == before->bound.canonical_objective);
	// The clause as the user wrote it, with the span of each expression in it.
	REQUIRE(before->bound.source_text.HasText());
	REQUIRE(!before->bound.source_text.spans.empty());
	REQUIRE(after->bound.source_text.text == before->bound.source_text.text);
	REQUIRE(after->bound.source_text.start == before->bound.source_text.start);
	REQUIRE(after->bound.source_text.tail_start == before->bound.source_text.tail_start);
	REQUIRE(after->bound.source_text.spans == before->bound.source_text.spans);
	REQUIRE(after->bound.objective_constant_offset == before->bound.objective_constant_offset);
	REQUIRE(after->bound.sense == before->bound.sense);
	REQUIRE(after->bound.is_boolean_var == before->bound.is_boolean_var);
	REQUIRE(after->num_auxiliary_vars == before->num_auxiliary_vars);
	REQUIRE(after->bound.variables.size() == before->bound.variables.size());
	REQUIRE(after->bound.clauses.size() == before->bound.clauses.size());
	for (idx_t i = 0; i < before->bound.clauses.size(); i++) {
		REQUIRE(after->bound.clauses[i].body->Equals(*before->bound.clauses[i].body));
		REQUIRE(after->bound.clauses[i].origin.source_clause_id == before->bound.clauses[i].origin.source_clause_id);
	}
	REQUIRE(after->bound.objective.body != nullptr);
}

TEST_CASE("A clause is stored with its span, and the canonicalizer reports whether it changed it", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	SetUp(con);

	auto plan = con.ExtractPlan("SELECT s_key, ship FROM site DECIDE ship(INT) "
	                            "SUCH THAT SUM(ship) <= 100 AND 50 >= SUM(ship) AND ship BETWEEN 1 AND 5 "
	                            "MAXIMIZE SUM(ship)");
	auto *decide = FindDecide(*plan);
	REQUIRE(decide != nullptr);
	auto &sources = decide->bound.constraint_sources;
	REQUIRE(sources.size() == 4);
	// The span cuts the clause as written, whatever its canonical form (`50 >= SUM(ship)` is `SUM(ship) <= 50`).
	REQUIRE(QuoteWrittenClause(sources, 0, decide->bound.source_text) == "SUM(ship) <= 100");
	REQUIRE(QuoteWrittenClause(sources, 1, decide->bound.source_text) == "50 >= SUM(ship)");
	// The two halves of a BETWEEN share the BETWEEN's span.
	REQUIRE(QuoteWrittenClause(sources, 2, decide->bound.source_text) == "ship BETWEEN 1 AND 5");
	REQUIRE(QuoteWrittenClause(sources, 3, decide->bound.source_text) == "ship BETWEEN 1 AND 5");
	REQUIRE(sources[2].location == sources[3].location);
	// A clause canonicalization left alone, and one it turned around.
	REQUIRE(!sources[0].canonical_differs);
	REQUIRE(sources[1].canonical_differs);
	REQUIRE(sources[1].canonical_cmp == "<=");

	// A later stage points an error at the clause: DuckDB prints the caret from the `position` of the extra info.
	auto location = DecideClauseLocation(sources, 1);
	REQUIRE(location.IsValid());
	REQUIRE(location == sources[1].location);
	auto info = DecideClauseErrorInfo(sources, 1);
	REQUIRE(info["position"] == to_string(location.GetIndex()));
	// No clause owns the objective's rows, so there is nowhere to point.
	REQUIRE(!DecideClauseLocation(sources, DConstants::INVALID_INDEX).IsValid());
	REQUIRE(DecideClauseErrorInfo(sources, DConstants::INVALID_INDEX).empty());
}

TEST_CASE("Keyed declarations share one scope per key and survive a serialization round trip", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	SetUp(con);

	// a and b write one key two ways; d and c write the same relation key; e is
	// query-wide and f is per row.
	auto plan = con.ExtractPlan("SELECT s_key FROM site JOIN region USING (r_key) "
	                            "DECIDE per region.r_name, site.cap: a(INT), per site.cap, r_name, r_name: b(INT), "
	                            "per region: d(INT), per region: c(INT), per (): e(INT), f(INT) "
	                            "SUCH THAT a + b + c + d + e + f <= 10 MAXIMIZE SUM(a)");
	auto *before = FindDecide(*plan);
	REQUIRE(before != nullptr);

	auto &scopes = before->bound.keyed_scopes;
	auto &vars = before->bound.variable_scopes;
	REQUIRE(scopes.size() == 2);
	REQUIRE(vars.size() == 6);
	// Equal keys share one scope, however they are written.
	REQUIRE(vars[0].HasDeclaredKey());
	REQUIRE(vars[0].declared_key == "region.r_name, site.cap");
	REQUIRE(vars[1].declared_key == "site.cap, r_name, r_name");
	REQUIRE(vars[0].keyed_scope_idx == vars[1].keyed_scope_idx);
	auto &shared = before->bound.keys[scopes[vars[0].keyed_scope_idx].key];
	REQUIRE(shared.elements.size() == 2);
	for (auto &element : shared.elements) {
		REQUIRE(element.null_mode == DecideKeyNullMode::NO_GROUP);
	}
	// A relation key is the relation's stored columns, one scope for every declaration
	// that names it; a column key over some of those columns is another scope.
	REQUIRE(vars[2].HasDeclaredKey());
	REQUIRE(vars[3].HasDeclaredKey());
	REQUIRE(vars[2].keyed_scope_idx == vars[3].keyed_scope_idx);
	REQUIRE(vars[2].keyed_scope_idx != vars[0].keyed_scope_idx);
	for (auto &element : before->bound.keys[scopes[vars[2].keyed_scope_idx].key].elements) {
		REQUIRE(element.null_mode == DecideKeyNullMode::VALUE);
	}
	REQUIRE(vars[4].IsGlobal());
	REQUIRE(vars[5].scope == DecideVarScope::ROW);

	auto copied = RoundTrip(con, *plan);
	auto *after = FindDecide(*copied);
	REQUIRE(after != nullptr);
	REQUIRE(after->bound.keyed_scopes.size() == scopes.size());
	for (idx_t i = 0; i < scopes.size(); i++) {
		REQUIRE(after->bound.keyed_scopes[i].key == scopes[i].key);
	}
	RequireSameKeys(*after, *before);
	REQUIRE(after->bound.variable_scopes.size() == vars.size());
	for (idx_t i = 0; i < vars.size(); i++) {
		REQUIRE(after->bound.variable_scopes[i].scope == vars[i].scope);
		REQUIRE(after->bound.variable_scopes[i].keyed_scope_idx == vars[i].keyed_scope_idx);
		REQUIRE(after->bound.variable_scopes[i].declared_key == vars[i].declared_key);
	}
}

TEST_CASE("A column written beside its relation keeps the written column's NULL mode", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	SetUp(con);

	// `region` stands for r_key and r_name, NULL compared as a value; `r_name` written on
	// its own is NULL in no group, and the one element both write keeps that mode.
	auto plan = con.ExtractPlan("SELECT s_key FROM site JOIN region USING (r_key) "
	                            "DECIDE per region, r_name: g(INT) SUCH THAT g <= 1 MAXIMIZE SUM(g)");
	auto *before = FindDecide(*plan);
	REQUIRE(before != nullptr);
	REQUIRE(before->bound.keyed_scopes.size() == 1);
	auto &key = before->bound.keys[before->bound.keyed_scopes[0].key];
	REQUIRE(key.elements.size() == 2);
	idx_t written = 0;
	for (auto &element : key.elements) {
		if (element.null_mode == DecideKeyNullMode::NO_GROUP) {
			written++;
			REQUIRE(element.name == "r_name");
		}
	}
	REQUIRE(written == 1);

	auto copied = RoundTrip(con, *plan);
	auto *after = FindDecide(*copied);
	REQUIRE(after != nullptr);
	RequireSameKeys(*after, *before);
}

TEST_CASE("A key's elements are in one order however it is written", "[decidb]") {
	auto column = [](idx_t column_index, const string &name, DecideKeyNullMode mode) {
		DecideKeyElement element;
		element.expression =
		    make_uniq<BoundColumnRefExpression>(name, LogicalType::INTEGER, ColumnBinding(0, column_index));
		element.name = name;
		element.null_mode = mode;
		return element;
	};
	auto expression = [&](const string &name) {
		auto element = column(9, name, DecideKeyNullMode::NO_GROUP);
		element.expression = make_uniq<BoundConstantExpression>(Value::INTEGER(1));
		return element;
	};
	duckdb::vector<DecideKey> keys;
	// Written b, a: kept a, b, columns by binding.
	duckdb::vector<DecideKeyElement> written;
	written.push_back(column(2, "b", DecideKeyNullMode::NO_GROUP));
	written.push_back(column(1, "a", DecideKeyNullMode::NO_GROUP));
	auto key = FindOrCreateDecideKey(std::move(written), "b, a", keys);
	REQUIRE(keys[key].Names() == duckdb::vector<string> {"a", "b"});
	REQUIRE(keys[key].text == "b, a");
	// Written a, b, a: the same entry.
	written.push_back(column(1, "a", DecideKeyNullMode::NO_GROUP));
	written.push_back(column(2, "b", DecideKeyNullMode::NO_GROUP));
	written.push_back(column(1, "a", DecideKeyNullMode::NO_GROUP));
	REQUIRE(FindOrCreateDecideKey(std::move(written), "a, b", keys) == key);
	// An expression comes after the columns.
	written.push_back(expression("1"));
	written.push_back(column(2, "b", DecideKeyNullMode::NO_GROUP));
	auto mixed = FindOrCreateDecideKey(std::move(written), "1, b", keys);
	REQUIRE(keys[mixed].Names() == duckdb::vector<string> {"b", "1"});
	// A column through its relation, then written: the written one, name and mode.
	written.push_back(column(1, "D.a", DecideKeyNullMode::VALUE));
	written.push_back(column(1, "a", DecideKeyNullMode::NO_GROUP));
	auto relation = FindOrCreateDecideKey(std::move(written), "D, a", keys);
	REQUIRE(keys[relation].elements.size() == 1);
	REQUIRE(keys[relation].elements[0].name == "a");
	REQUIRE(keys[relation].elements[0].null_mode == DecideKeyNullMode::NO_GROUP);
	// The empty key is no entry.
	REQUIRE(FindOrCreateDecideKey({}, "()", keys) == DConstants::INVALID_INDEX);
}

TEST_CASE("DIAGNOSE survives a serialization round trip", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	SetUp(con);

	// The flag arms the diagnosis engines and nothing else reads it back out of a
	// session setting, so a round trip that drops it turns DIAGNOSE into a plain solve.
	auto plan = con.ExtractPlan("DIAGNOSE SELECT s_key, ship FROM site "
	                            "DECIDE ship(INT) SUCH THAT SUM(ship) <= 5 AND SUM(ship) >= 9 "
	                            "MAXIMIZE SUM(ship)");
	auto *before = FindDecide(*plan);
	REQUIRE(before != nullptr);
	REQUIRE(before->diagnose);

	auto copied = RoundTrip(con, *plan);
	auto *after = FindDecide(*copied);
	REQUIRE(after != nullptr);
	REQUIRE(after->diagnose);
	// The DIAGNOSE wrapper node has its own serialization, which it had none of before.
	auto *diagnose_before = FindDiagnose(*plan);
	auto *diagnose_after = FindDiagnose(*copied);
	REQUIRE(diagnose_before != nullptr);
	REQUIRE(diagnose_after != nullptr);
	REQUIRE(diagnose_after->GetTableIndex() == diagnose_before->GetTableIndex());
}

TEST_CASE("An optimized DECIDE plan refuses to be copied", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	REQUIRE_NO_FAIL(con.Query("CREATE TABLE site(s_key INTEGER, cap INTEGER)"));
	REQUIRE_NO_FAIL(con.Query("INSERT INTO site VALUES (10, 40), (11, 25)"));

	// With the DECIDE optimizer left on, the plan carries a formulation chosen from
	// this host's solver -- the prepared linear form, the folded variable box, the
	// composed MIN/MAX terms -- none of which is serialized. Copying it would hand
	// back a plan missing all of it, so it raises instead.
	auto plan = con.ExtractPlan("SELECT s_key, ship FROM site "
	                            "DECIDE ship(INT) SUCH THAT SUM(ship) <= 50 MAXIMIZE SUM(ship)");
	auto *decide = FindDecide(*plan);
	REQUIRE(decide != nullptr);
	REQUIRE(decide->optimized);
	REQUIRE_THROWS_AS(plan->Copy(*con.context), NotImplementedException);
}

TEST_CASE("Scoped clauses keep their by keys, signatures and objective mark through a serialization round trip",
          "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	SetUp(con);

	// Two `by` keys, the variant signature of a `per` key and of a reducer's own `per` under its own `when`, and an
	// objective written with a scope. The clause's signature holds its bound (`cap`, which `per r_name` does not hold);
	// the reducer's holds its body's decision per row, which gives the reducer a scope of its own.
	auto plan = con.ExtractPlan("SELECT s_key FROM site JOIN region USING (r_key) "
	                            "DECIDE x(INT), per region: open(BOOL) "
	                            "SUCH THAT when cap > 10 per r_name: sum(x) by (r_name) <= cap "
	                            "AND sum(when cap > 30 per region: x) by (site.r_key) <= 1 "
	                            "MAXIMIZE when cap > 0: sum(x)");
	auto *before = FindDecide(*plan);
	REQUIRE(before != nullptr);
	// The clause's `per r_name` and its `by (r_name)` are one key.
	REQUIRE(before->bound.keys.size() == 3);
	REQUIRE(KeyWritten(*before, "region") == before->bound.keyed_scopes[0].key);
	REQUIRE(before->bound.keys[KeyWritten(*before, "site.r_key")].Names() == duckdb::vector<string> {"site.r_key"});
	REQUIRE(before->bound.signatures.size() == 2);
	auto &clause = before->bound.signatures[0];
	REQUIRE(clause.key == KeyWritten(*before, "r_name"));
	REQUIRE(clause.text == "per r_name");
	REQUIRE(clause.rows);
	REQUIRE(clause.fields.size() == 1);
	REQUIRE(clause.fields[0].kind == DecideSignatureFieldKind::VALUE);
	REQUIRE(clause.fields[0].text == "cap");
	auto &reducer = before->bound.signatures[1];
	REQUIRE(reducer.key == before->bound.keyed_scopes[0].key);
	REQUIRE(reducer.fields.size() == 1);
	REQUIRE(reducer.fields[0].kind == DecideSignatureFieldKind::DECISION);
	REQUIRE(before->bound.keyed_scopes.size() == 2);
	REQUIRE(before->bound.keyed_scopes[1].key == before->bound.keyed_scopes[0].key);
	REQUIRE(before->bound.keyed_scopes[1].signature == 1);
	REQUIRE(before->bound.objective.scope.signature == DConstants::INVALID_INDEX);

	auto copied = RoundTrip(con, *plan);
	auto *after = FindDecide(*copied);
	REQUIRE(after != nullptr);
	RequireSameKeys(*after, *before);
	auto same = [](const duckdb::unique_ptr<Expression> &a, const duckdb::unique_ptr<Expression> &b) {
		return a ? (b && a->Equals(*b)) : !b;
	};
	REQUIRE(after->bound.signatures.size() == before->bound.signatures.size());
	for (idx_t i = 0; i < before->bound.signatures.size(); i++) {
		auto &signature = before->bound.signatures[i];
		auto &copy = after->bound.signatures[i];
		REQUIRE(same(copy.rows, signature.rows));
		REQUIRE(copy.key == signature.key);
		REQUIRE(copy.text == signature.text);
		REQUIRE(copy.source_clause_id == signature.source_clause_id);
		REQUIRE(copy.fields.size() == signature.fields.size());
		for (idx_t f = 0; f < signature.fields.size(); f++) {
			REQUIRE(copy.fields[f].kind == signature.fields[f].kind);
			REQUIRE(same(copy.fields[f].value, signature.fields[f].value));
			REQUIRE(copy.fields[f].decision == signature.fields[f].decision);
			REQUIRE(copy.fields[f].key == signature.fields[f].key);
			REQUIRE(copy.fields[f].text == signature.fields[f].text);
		}
	}
	REQUIRE(after->bound.objective.scope.signature == before->bound.objective.scope.signature);
	REQUIRE(after->bound.keyed_scopes.size() == before->bound.keyed_scopes.size());
	for (idx_t i = 0; i < before->bound.keyed_scopes.size(); i++) {
		REQUIRE(after->bound.keyed_scopes[i].key == before->bound.keyed_scopes[i].key);
		REQUIRE(after->bound.keyed_scopes[i].signature == before->bound.keyed_scopes[i].signature);
	}
}

TEST_CASE("A key that holds a keyed decision's own key gives the decision no signature field", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	SetUp(con);
	// Whether some signature compares a decision by instance; `open` is declared per region.
	auto signs_a_decision = [&](const string &clause) {
		auto plan = con.ExtractPlan("SELECT s_key FROM site JOIN region USING (r_key) "
		                            "DECIDE x(INT), per region: open(BOOL) SUCH THAT " +
		                            clause + " MAXIMIZE sum(x)");
		auto *decide = FindDecide(*plan);
		REQUIRE(decide != nullptr);
		for (auto &signature : decide->bound.signatures) {
			for (auto &field : signature.fields) {
				if (field.kind == DecideSignatureFieldKind::DECISION) {
					return true;
				}
			}
		}
		return false;
	};
	// The decision's own key, a key holding it, and a reducer's own key within its `by` groups.
	REQUIRE_FALSE(signs_a_decision("per region: open <= 1"));
	REQUIRE_FALSE(signs_a_decision("per region, site.s_key: open <= 1"));
	REQUIRE_FALSE(signs_a_decision("sum(when cap > 30 per region: open) by (site.r_key) <= 1"));
	// A key holding part of the decision's key, and a decision per row, which no key of columns holds.
	REQUIRE(signs_a_decision("per r_name: open <= 1"));
	REQUIRE(signs_a_decision("per region: x <= 1"));
}

TEST_CASE("A key gives no signature field to a value or a by key it holds by construction", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	SetUp(con);
	// The kinds of field the clause's signatures compare.
	auto fields = [&](const string &clause) {
		auto plan = con.ExtractPlan("SELECT s_key FROM site JOIN region USING (r_key) DECIDE x(INT) SUCH THAT " +
		                            clause + " MAXIMIZE sum(x)");
		auto *decide = FindDecide(*plan);
		REQUIRE(decide != nullptr);
		duckdb::vector<DecideSignatureFieldKind> kinds;
		for (auto &signature : decide->bound.signatures) {
			for (auto &field : signature.fields) {
				kinds.push_back(field.kind);
			}
		}
		return kinds;
	};
	using Kinds = duckdb::vector<DecideSignatureFieldKind>;
	// Reflexivity (KeyHolds): a bound that is the key, a `by` key that is it, a relation's own column; the same
	// expression under another key is a field.
	REQUIRE(fields("per cap: sum(x) <= cap").empty());
	REQUIRE(fields("per r_name: sum(x) <= cap") == Kinds {DecideSignatureFieldKind::VALUE});
	REQUIRE(fields("per r_name: sum(x) by (r_name) <= 50").empty());
	REQUIRE(fields("per s_key: sum(x) by (r_name) <= 50") == Kinds {DecideSignatureFieldKind::BY_KEY});
	REQUIRE(fields("per site: sum(x) <= cap").empty());
	// A reducer's own key: its body's decision per row is a field either way, its data only where the key does not
	// hold it.
	REQUIRE(fields("sum(per cap: cap * x) <= 60") == Kinds {DecideSignatureFieldKind::DECISION});
	REQUIRE(fields("sum(per site: cap * x) <= 60") == Kinds {DecideSignatureFieldKind::DECISION});
	REQUIRE(fields("sum(per r_name: cap * x) <= 60") ==
	        Kinds {DecideSignatureFieldKind::VALUE, DecideSignatureFieldKind::DECISION});
}

TEST_CASE("A bound DECIDE reducer copies every field and compares by what it computes", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	SetUp(con);
	auto plan = con.ExtractPlan("SELECT s_key FROM site DECIDE x(INT) SUCH THAT sum(when cap > 30: x) <= 6 "
	                            "AND avg(x) <= 7 AND norm(x, 0, 9) <= 2 MAXIMIZE sum(x)");
	auto *decide = FindDecide(*plan);
	REQUIRE(decide != nullptr);
	using Reducer = BoundDecideReducerExpression;
	// The bound reducers of the three clauses: a SUM with a `when`, an AVG, and a norm no definition replaced.
	Reducer *sum = nullptr, *avg = nullptr, *marker = nullptr;
	for (auto &clause : decide->bound.clauses) {
		ExpressionIterator::EnumerateExpression(clause.body, [&](Expression &expression) {
			if (expression.GetExpressionClass() != ExpressionClass::BOUND_DECIDE_REDUCER) {
				return;
			}
			auto &reducer = expression.Cast<Reducer>();
			(reducer.kind == DecideReducerKind::NORM  ? marker
			 : reducer.kind == DecideReducerKind::SUM ? sum
			                                          : avg) = &reducer;
		});
	}
	REQUIRE(sum);
	REQUIRE(avg);
	REQUIRE(marker);
	REQUIRE(sum->filter);
	REQUIRE(avg->kind == DecideReducerKind::AVG);
	REQUIRE(marker->norm.order == DecideNorm::Order::L0);
	REQUIRE(marker->norm.bound == 9);

	// A reducer with every field set.
	auto source_owner = sum->Copy();
	auto &source = source_owner->Cast<Reducer>();
	source.bind_info = make_uniq<NumberedBindData>(1);
	source.by = 1;
	source.per = 2;
	source.norm.order = DecideNorm::Order::L1;
	source.written_name = "total";
	source.holds_reducer = true;
	source.frame_aggregate = 5;
	source.alias = "named";
	source.query_location = 7;

	// Copy: what Equals compares (the type, the function, the arguments, the rows, the bind data), then each fact.
	auto copy_owner = source.Copy();
	auto &copy = copy_owner->Cast<Reducer>();
	REQUIRE(copy.Equals(source));
	REQUIRE(copy.Hash() == source.Hash());
	REQUIRE(copy.written_name == "total");
	REQUIRE(copy.alias == "named");
	REQUIRE(copy.query_location == source.query_location);

	// Whether a copy of the source with one part changed is another reducer, and whether its facts are other facts.
	auto changed = [&](const std::function<void(Reducer &)> &change) {
		auto other = source.Copy();
		change(other->Cast<Reducer>());
		REQUIRE(other->Equals(source) == source.Equals(*other));
		return !other->Equals(source);
	};
	const bool another = true;
	const bool display_only = false;
	// What it computes: its arguments, its rows, its function and the function's bind data.
	REQUIRE(changed([&](Reducer &r) { r.children[0] = make_uniq<BoundConstantExpression>(Value::INTEGER(1)); }) ==
	        another);
	REQUIRE(changed([&](Reducer &r) { r.filter.reset(); }) == another);
	REQUIRE(changed([&](Reducer &r) { r.filter = make_uniq<BoundConstantExpression>(Value::BOOLEAN(true)); }) ==
	        another);
	REQUIRE(changed([&](Reducer &r) { r.function = make_uniq<AggregateFunction>(*avg->function); }) == another);
	REQUIRE(changed([&](Reducer &r) { r.bind_info = make_uniq<NumberedBindData>(2); }) == another);
	REQUIRE(changed([&](Reducer &r) { r.bind_info.reset(); }) == another);
	// Each fact is part of what it is: its keys, the norm it was written as, and what the rewrites record on it.
	REQUIRE(changed([&](Reducer &r) { r.by = 0; }) == another);
	REQUIRE(changed([&](Reducer &r) { r.per = 0; }) == another);
	REQUIRE(changed([&](Reducer &r) { r.norm.order = DecideNorm::Order::INF; }) == another);
	REQUIRE(changed([&](Reducer &r) { r.holds_reducer = false; }) == another);
	REQUIRE(changed([&](Reducer &r) { r.frame_aggregate = 0; }) == another);
	// The written name and the alias are display only.
	REQUIRE(changed([&](Reducer &r) { r.written_name = "sum"; }) == display_only);
	REQUIRE(changed([&](Reducer &r) { r.alias = "renamed"; }) == display_only);
	// The hash reads the function.
	auto averaged = source.Copy();
	averaged->Cast<Reducer>().function = make_uniq<AggregateFunction>(*avg->function);
	REQUIRE(averaged->Hash() != source.Hash());

	// A norm no definition replaced has no function: its copy has none, and it is the norm its order and bound name.
	auto marker_owner = marker->Copy();
	auto &marker_copy = marker_owner->Cast<Reducer>();
	REQUIRE(!marker_copy.function);
	REQUIRE(marker_copy.norm == marker->norm);
	REQUIRE(marker_copy.Equals(*marker));
	REQUIRE(marker_copy.Hash() == marker->Hash());
	marker_copy.norm.bound = 0;
	REQUIRE(!marker_copy.Equals(*marker));
	marker_copy.norm = marker->norm;
	marker_copy.norm.order = DecideNorm::Order::L1;
	REQUIRE(!marker_copy.Equals(*marker));
	// It is not the SUM over its body, whichever of the two is asked.
	duckdb::vector<duckdb::unique_ptr<Expression>> body;
	body.push_back(marker->children[0]->Copy());
	Reducer summed(DecideReducerKind::SUM, marker->return_type, make_uniq<AggregateFunction>(*sum->function),
	               std::move(body), nullptr, nullptr);
	summed.norm = marker->norm;
	REQUIRE(!summed.Equals(*marker));
	REQUIRE(!marker->Equals(summed));
}

TEST_CASE("A DECIDE member NULL test copies and compares as itself, not as the test it wraps", "[decidb]") {
	auto is_not_null = [](idx_t column) {
		auto test = make_uniq<BoundOperatorExpression>(ExpressionType::OPERATOR_IS_NOT_NULL, LogicalType::BOOLEAN);
		test->children.push_back(make_uniq<BoundReferenceExpression>(LogicalType::INTEGER, column));
		return test;
	};
	BoundDecideNullTestExpression member(is_not_null(0));
	member.alias = "named";
	member.query_location = 7;

	auto copy = member.Copy();
	REQUIRE(copy->Equals(member));
	REQUIRE(copy->Hash() == member.Hash());
	auto &copied_test = copy->Cast<BoundDecideNullTestExpression>().test;
	REQUIRE(copied_test.get() != member.test.get());
	REQUIRE(copied_test->Equals(*member.test));
	REQUIRE(copy->alias == "named");
	REQUIRE(copy->query_location == member.query_location);

	// The test it wraps is what it compares.
	BoundDecideNullTestExpression other(is_not_null(1));
	REQUIRE(!other.Equals(member));
	// A test the query wrote is another expression, whichever of the two is asked.
	auto written = is_not_null(0);
	REQUIRE(!member.Equals(*written));
	REQUIRE(!written->Equals(member));
}

TEST_CASE("A kept call carries the helper definition it names beside what it computes", "[decidb]") {
	LogicalDecide decide;
	decide.helper_definitions.push_back(make_uniq<DecideAbsDefinition>());
	decide.helper_definitions.push_back(make_uniq<DecideBodyDefinition>());
	ScalarFunction function("f", {}, LogicalType::INTEGER, nullptr);
	BoundFunctionExpression plain(LogicalType::INTEGER, function, {}, nullptr);
	REQUIRE(!DecideDefinitionOf(plain).IsSet());

	// The one writer gives the call its definition's index and kind.
	BoundFunctionExpression kept(LogicalType::INTEGER, function, {}, nullptr);
	decide.NameDefinition(kept, 1);
	REQUIRE(DecideDefinitionOf(kept).index == 1);
	REQUIRE(DecideDefinitionOf(kept).Is(DecideHelperKind::DEFINITION));
	BoundConstantExpression constant(Value::INTEGER(1));
	REQUIRE_THROWS_AS(decide.NameDefinition(constant, 1), InternalException);

	// A copy names the same definition.
	auto copy = kept.Copy();
	REQUIRE(DecideDefinitionOf(*copy) == DecideDefinitionOf(kept));
	// A call that names a definition is another value than the plain call.
	REQUIRE(kept.Equals(*copy));
	REQUIRE(!kept.Equals(plain));
	BoundFunctionExpression other(LogicalType::INTEGER, function, {}, nullptr);
	decide.NameDefinition(other, 0);
	REQUIRE(!kept.Equals(other));

	// A copy that forgot its definitions names none.
	DecideForgetDefinitions(*copy);
	REQUIRE(copy->Equals(plain));
}
