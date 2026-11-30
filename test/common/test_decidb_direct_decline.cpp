#include "catch.hpp"
#include "test_helpers.hpp"

#include <functional>
#include <limits>
#include <set>

#include "duckdb/common/string_util.hpp"
#include "duckdb/function/aggregate/distributive_functions.hpp"
#include "duckdb/optimizer/decide/direct/direct_rule.hpp"
#include "duckdb/optimizer/decide/direct/direct_rules.hpp"
#include "duckdb/optimizer/decide/direct/direct_solve.hpp"
#include "duckdb/planner/decide/decide_term_split.hpp"
#include "duckdb/planner/expression/bound_aggregate_expression.hpp"
#include "duckdb/planner/expression/bound_cast_expression.hpp"
#include "duckdb/planner/expression/bound_columnref_expression.hpp"
#include "duckdb/planner/expression/bound_comparison_expression.hpp"
#include "duckdb/planner/expression/bound_constant_expression.hpp"
#include "duckdb/planner/expression/bound_decide_reducer_expression.hpp"
#include "duckdb/planner/expression/bound_function_expression.hpp"
#include "duckdb/planner/expression/bound_parameter_expression.hpp"
#include "duckdb/planner/expression/bound_reference_expression.hpp"
#include "duckdb/planner/expression/bound_window_expression.hpp"
#include "duckdb/planner/expression_iterator.hpp"
#include "duckdb/planner/operator/decide/logical_decide.hpp"

// The decline branches of a rule's CheckCondition, tested on the operator a rule reads. Each case hands the rule the
// bound DECIDE operator of a small query and asserts that it declines. A probe rule, installed through the rule
// driver's test seam, receives the operator the driver offers, optionally edits it, calls the rule under test on it
// and records whether it applied. The query is planned (EXPLAIN), never run, and the probe declines, so the solver
// path stays in place; after an edit the probe raises, so the edited operator is never planned.
//
// The edit is for the shapes binding and canonicalization never produce from SQL (an expression of the wrong type, a
// column outside the source, a product left unnormalized). It edits the bound clause, and the rule reads the result
// with its own readers. Every case names the branch it targets, and reaches an arm of the rule's decision code that no
// other case of the rule reaches (the per-arm check is `make decide-coverage`). Each rule also has forms that apply,
// so a decline is about the one thing a case changes.

using namespace duckdb;

namespace direct_decline_test {

using Edit = std::function<void(LogicalDecide &, ClientContext &)>;

//! What the probe raises once it has the answer for an edited operator.
const char *EDITED = "the probe edited the operator";

//! One query shape, the branch it targets, and the optional edit applied to the operator the query binds to.
struct Shape {
	string branch;
	string declaration;
	string constraints;
	string objective;
	Edit edit;
	//! The query's FROM clause; null for SOURCE_ROWS.
	const char *source;
	//! The query is refused at physical planning, once the rule has declined it: a bound its decision's type cannot
	//! hold (PhysicalDecide::CheckDecisionDomains), so EXPLAIN raises that error instead of printing the plan.
	bool refused;
};

//! Source columns: id, w (DOUBLE), cap (INTEGER), flag (BOOLEAN), name (VARCHAR), f (FLOAT).
const char *SOURCE_ROWS =
    "(VALUES (1, 2.0::DOUBLE, 3, TRUE, 'a', 1.5::FLOAT), (2, 1.0::DOUBLE, 1, FALSE, 'b', 2.5::FLOAT),"
    " (3, 4.0::DOUBLE, 2, TRUE, 'c', 0.5::FLOAT)) t(id, w, cap, flag, name, f)";
constexpr idx_t NAME_SLOT = 4;

//! SOURCE_ROWS as a table that declares w and f NOT NULL: a test of either column for NULL passes on every row.
const char *NOT_NULL_ROWS = "not_null_rows t";

void CreateNotNullRows(Connection &con) {
	REQUIRE_NO_FAIL(con.Query("CREATE TABLE not_null_rows (id INTEGER, w DOUBLE NOT NULL, cap INTEGER, flag BOOLEAN, "
	                          "name VARCHAR, f FLOAT NOT NULL)"));
	REQUIRE_NO_FAIL(con.Query("INSERT INTO not_null_rows VALUES (1, 2.0, 3, TRUE, 'a', 1.5), "
	                          "(2, 1.0, 1, FALSE, 'b', 2.5), (3, 4.0, 2, TRUE, 'c', 0.5)"));
}

//! `shape` over `source` in place of SOURCE_ROWS.
Shape Over(Shape shape, const char *source) {
	shape.source = source;
	return shape;
}

//! Offers the operator to `target`, after the edit, and records the answer. It always declines, so the query keeps its
//! solver plan and EXPLAIN has nothing to run; an edited operator is no query, so the probe raises instead.
class ProbeRule final : public DirectSolveRule {
public:
	ProbeRule(duckdb::unique_ptr<DirectSolveRule> target_p, Edit edit_p, bool &offered_p, bool &applied_p)
	    : target(std::move(target_p)), edit(std::move(edit_p)), offered(offered_p), applied(applied_p) {
	}
	const char *Name() const override {
		return "PROBE";
	}
	duckdb::unique_ptr<DirectApplicabilityCondition> CheckCondition(const LogicalDecide &decide,
	                                                                ClientContext &context) const override {
		offered = true;
		if (!edit) {
			applied = target->CheckCondition(decide, context) != nullptr;
			return nullptr;
		}
		edit(const_cast<LogicalDecide &>(decide), context);
		applied = target->CheckCondition(decide, context) != nullptr;
		throw InvalidInputException(EDITED);
	}
	string Summary() const override {
		return "probe";
	}
	DirectSubstitute Apply(DirectSourceReader &, Optimizer &, const DirectApplicabilityCondition &) const override {
		throw InternalException("The probe rule never applies");
	}

private:
	duckdb::unique_ptr<DirectSolveRule> target;
	Edit edit;
	bool &offered;
	bool &applied;
};

using MakeRule = duckdb::unique_ptr<DirectSolveRule> (*)();

//! Whether the rule applies to the shape.
bool Applies(MakeRule make_rule, Connection &con, const Shape &shape) {
	INFO(shape.branch << " | " << shape.declaration << " | " << shape.constraints << " | " << shape.objective);
	bool offered = false;
	bool applied = false;
	auto state = make_shared_ptr<DirectRuleTestSeam>();
	state->make_rules = [&] {
		duckdb::vector<duckdb::unique_ptr<DirectSolveRule>> rules;
		rules.push_back(make_uniq<ProbeRule>(make_rule(), shape.edit, offered, applied));
		return rules;
	};
	con.context->registered_state->Remove(DIRECT_RULE_TEST_SEAM_KEY);
	con.context->registered_state->Insert(DIRECT_RULE_TEST_SEAM_KEY, std::move(state));
	auto sql = "EXPLAIN SELECT id FROM (FROM " + string(shape.source ? shape.source : SOURCE_ROWS) + " DECIDE " +
	           shape.declaration + " SUCH THAT " + shape.constraints + " " + shape.objective + ") q";
	auto result = con.Query(sql);
	if (shape.refused || shape.edit) {
		REQUIRE(result->HasError());
		INFO(result->GetError());
		REQUIRE(result->GetError().find(shape.edit ? EDITED : "cannot hold") != string::npos);
	} else {
		REQUIRE_NO_FAIL(*result);
	}
	REQUIRE(offered);
	return applied;
}

void ExpectDeclines(MakeRule make_rule, Connection &con, const duckdb::vector<Shape> &shapes) {
	for (auto &shape : shapes) {
		INFO("declines: " << shape.branch);
		CHECK(!Applies(make_rule, con, shape));
	}
}

void ExpectApplies(MakeRule make_rule, Connection &con, const duckdb::vector<Shape> &shapes) {
	for (auto &shape : shapes) {
		INFO("applies: " << shape.branch);
		CHECK(Applies(make_rule, con, shape));
	}
}

//===--------------------------------------------------------------------===//
// Edits: shapes binding and canonicalization do not produce from this SQL
//===--------------------------------------------------------------------===//

duckdb::unique_ptr<Expression> True() {
	return make_uniq<BoundConstantExpression>(Value::BOOLEAN(true));
}

duckdb::unique_ptr<Expression> Number(double value) {
	return make_uniq<BoundConstantExpression>(Value::DOUBLE(value));
}

//! A parameter of a prepared statement, holding `value`.
duckdb::unique_ptr<Expression> Parameter(const Value &value) {
	auto parameter = make_uniq<BoundParameterExpression>("1");
	parameter->return_type = value.type();
	parameter->parameter_data = make_shared_ptr<BoundParameterData>(value);
	return std::move(parameter);
}

//! A boolean over a column that is not one of the query's source columns.
duckdb::unique_ptr<Expression> ForeignBoolean() {
	return make_uniq<BoundColumnRefExpression>(LogicalType::BOOLEAN, ColumnBinding(9999, 0));
}

//! A column of the given type that is not one of the query's source columns.
duckdb::unique_ptr<Expression> ForeignColumn(const LogicalType &type) {
	return make_uniq<BoundColumnRefExpression>(type, ColumnBinding(9999, 0));
}

//! The two sides of a clause's comparison.
duckdb::unique_ptr<Expression> &Lhs(LogicalDecide &decide, idx_t clause = 0) {
	return decide.bound.clauses[clause].body->Cast<BoundComparisonExpression>().left;
}
duckdb::unique_ptr<Expression> &Rhs(LogicalDecide &decide, idx_t clause = 0) {
	return decide.bound.clauses[clause].body->Cast<BoundComparisonExpression>().right;
}

//! The first expression under `root` that `wanted` accepts, in reading order, as the slot that holds it; null for none.
duckdb::unique_ptr<Expression> *Find(duckdb::unique_ptr<Expression> &root,
                                     const std::function<bool(const Expression &)> &wanted) {
	if (wanted(*root)) {
		return &root;
	}
	duckdb::unique_ptr<Expression> *found = nullptr;
	ExpressionIterator::EnumerateChildren(*root, [&](duckdb::unique_ptr<Expression> &child) {
		if (!found) {
			found = Find(child, wanted);
		}
	});
	return found;
}

//! The `index`-th reducer under `root`, in reading order: the slot that holds it.
duckdb::unique_ptr<Expression> &ReducerSlot(duckdb::unique_ptr<Expression> &root, idx_t index = 0) {
	auto slot = Find(root, [&](const Expression &expr) {
		return expr.GetExpressionClass() == ExpressionClass::BOUND_DECIDE_REDUCER && index-- == 0;
	});
	REQUIRE(slot);
	return *slot;
}

//! The reducer of a clause's left side, and the `part`-th reducer of the objective.
BoundDecideReducerExpression &LeftReducer(LogicalDecide &decide, idx_t clause = 0) {
	return ReducerSlot(Lhs(decide, clause))->Cast<BoundDecideReducerExpression>();
}
BoundDecideReducerExpression &ObjectiveReducer(LogicalDecide &decide, idx_t part = 0) {
	return ReducerSlot(decide.bound.objective.body, part)->Cast<BoundDecideReducerExpression>();
}

//! The first column under `root` that is a column of the source (`decision` false) or a decision.
duckdb::unique_ptr<Expression> &ColumnSlot(LogicalDecide &decide, duckdb::unique_ptr<Expression> &root,
                                           bool decision = false) {
	auto slot = Find(root, [&](const Expression &expr) {
		return expr.GetExpressionClass() == ExpressionClass::BOUND_COLUMN_REF &&
		       (expr.Cast<BoundColumnRefExpression>().binding.table_index == decide.decide_index) == decision;
	});
	REQUIRE(slot);
	return *slot;
}

//! What a square squares: the first operand of the first `**` under `root`.
duckdb::unique_ptr<Expression> &SquareBase(duckdb::unique_ptr<Expression> &root) {
	auto slot = Find(root, [&](const Expression &expr) {
		return expr.GetExpressionClass() == ExpressionClass::BOUND_FUNCTION &&
		       expr.Cast<BoundFunctionExpression>().function.name == "**";
	});
	REQUIRE(slot);
	return (*slot)->Cast<BoundFunctionExpression>().children[0];
}

//! `left name right`, bound as the pipeline binds its own arithmetic.
duckdb::unique_ptr<Expression> Op(ClientContext &context, const string &name, duckdb::unique_ptr<Expression> left,
                                  duckdb::unique_ptr<Expression> right) {
	duckdb::vector<duckdb::unique_ptr<Expression>> children;
	children.push_back(std::move(left));
	children.push_back(std::move(right));
	return DecideRebindOperator(context, name, std::move(children));
}

//! A sum of two columns: `first` and source column `slot`.
duckdb::unique_ptr<Expression> PairWithSourceColumn(LogicalDecide &decide, ClientContext &context,
                                                    duckdb::unique_ptr<Expression> first, idx_t slot) {
	return Op(context, "+", std::move(first),
	          make_uniq<BoundColumnRefExpression>(LogicalType::INTEGER, decide.SourceBindings()[slot]));
}

//! `-value`.
duckdb::unique_ptr<Expression> Negated(ClientContext &context, duckdb::unique_ptr<Expression> value) {
	duckdb::vector<duckdb::unique_ptr<Expression>> children;
	children.push_back(std::move(value));
	return DecideRebindOperator(context, "-", std::move(children));
}

//! `slot` times `factor`, the factor first, as a coefficient is written.
void Scale(ClientContext &context, duckdb::unique_ptr<Expression> &slot, duckdb::unique_ptr<Expression> factor) {
	slot = Op(context, "*", std::move(factor), std::move(slot));
}

//! The first decision, squared.
duckdb::unique_ptr<Expression> DecisionSquared(LogicalDecide &decide, ClientContext &context) {
	return Op(context, "*", decide.bound.variables[0]->Copy(), decide.bound.variables[0]->Copy());
}

//! The first element of the key a clause's reducer groups by.
DecideKeyElement &ByElement(LogicalDecide &decide, idx_t clause = 0) {
	return decide.bound.keys[LeftReducer(decide, clause).by].elements[0];
}

//! Puts `expression` where the key element's expression is, with no collation.
void SetKeyElement(DecideKeyElement &element, duckdb::unique_ptr<Expression> expression) {
	element.expression = std::move(expression);
	element.collated = nullptr;
}

//===--------------------------------------------------------------------===//
// S1
//===--------------------------------------------------------------------===//

const char *S1_OBJECTIVE = "MAXIMIZE SUM(w*x)";

Shape S1Plain() {
	return {"plain form: one count bound and a linear objective", "x(BOOL)", "SUM(x) <= 2", S1_OBJECTIVE, nullptr};
}

//! A shape over one Boolean `x` with the given constraints and the plain objective.
Shape S1(const string &branch, const string &constraints, Edit edit = nullptr, const string &objective = S1_OBJECTIVE,
         const string &declaration = "x(BOOL)") {
	return {branch, declaration, constraints, objective, std::move(edit)};
}

duckdb::vector<Shape> S1AppliesShapes() {
	duckdb::vector<Shape> shapes;
	shapes.push_back(S1Plain());
	shapes.push_back(S1("a source-valued count bound", "SUM(x) <= cap"));
	shapes.push_back(S1("fixed values against a constant, a Boolean column and a number column",
	                    "SUM(x) <= 2 AND x = 1 AND x >= flag AND x <= cap AND x >= -3"));
	shapes.push_back(S1("a scaled objective part", "SUM(x) <= 2", nullptr, "MINIMIZE 2 * SUM(w*x) / 4"));
	shapes.push_back(S1("an objective WHEN", "SUM(x) <= 2", nullptr, "MAXIMIZE when flag: SUM(w*x)"));
	shapes.push_back(S1("an objective part with a WHEN", "SUM(x) <= 2", nullptr, "MAXIMIZE SUM(when flag: w*x)"));
	shapes.push_back(S1("a WHEN on the objective and on its part", "SUM(x) <= 2", nullptr,
	                    "MAXIMIZE when flag: SUM(when cap > 1: w*x)"));
	shapes.push_back(S1("a count bound below zero", "SUM(x) <= -1"));
	shapes.push_back(S1("a feasibility problem", "SUM(x) <= 2", nullptr, ""));
	shapes.push_back(S1("an aggregate-local WHEN", "SUM(when flag: x) <= 2 AND SUM(when flag: x) >= 1"));
	shapes.push_back(S1("a negated body against every comparison",
	                    "SUM(-x) <= -1 AND SUM(-x) < 5 AND SUM(-x) > -3 AND SUM(-x) >= -3"));
	shapes.push_back(S1("a negated body against an equality", "SUM(-x) = -2"));
	shapes.push_back(S1("a computed source-valued count bound", "SUM(x) <= cap + cap"));
	shapes.push_back(S1("a scaled objective that divides", "SUM(x) <= 2", nullptr, "MAXIMIZE SUM(w*x) / 4"));
	shapes.push_back(
	    S1("fixed values by a strict or not-equal comparison", "SUM(x) <= 2 AND x > 0 AND x < 1 AND x <> 1"));
	shapes.push_back(S1("fixed values from a Boolean column", "SUM(x) <= 2 AND x = flag AND x <= flag AND x >= flag"));
	shapes.push_back(S1("fixed values from a Boolean column under a WHEN",
	                    "SUM(x) <= 2 AND when flag: x <= flag AND when flag: x = 1"));
	shapes.push_back(S1("a Boolean column compared strictly", "SUM(x) <= 2 AND x < flag"));
	shapes.push_back(S1("a fixed value from a Boolean expression", "SUM(x) <= 2 AND x <= CAST(NOT flag AS INTEGER)"));
	shapes.push_back(S1("a fixed value from a DOUBLE column", "SUM(x) <= 2 AND x <= w"));
	shapes.push_back(S1("a fixed value from a FLOAT column", "SUM(x) <= 2 AND x <= f"));
	shapes.push_back(S1("a fixed value with a column coefficient", "SUM(x) <= 2 AND w * x = 1"));
	shapes.push_back(S1("a fixed value through TRY_CAST", "SUM(x) <= 2 AND x <= TRY_CAST(cap AS TINYINT)"));
	shapes.push_back(S1("a fixed value through a cast to the same type",
	                    "SUM(x) <= 2 AND x <= CAST(CAST(cap AS DECIMAL(5,2)) AS DECIMAL(9,2))"));
	shapes.push_back(
	    S1("a fixed value with a coefficient that may raise", "SUM(x) <= 2 AND CAST(cap AS TINYINT) * x <= 1"));
	shapes.push_back(S1("a fixed value from a Boolean expression that may raise",
	                    "SUM(x) <= 2 AND x <= CAST(CAST(cap AS TINYINT) AS BOOLEAN)"));
	return shapes;
}

duckdb::vector<Shape> S1DeclineShapes() {
	duckdb::vector<Shape> shapes;
	// CheckCondition: the decision.
	shapes.push_back(S1("two decisions", "SUM(x) <= 2", nullptr, S1_OBJECTIVE, "x(BOOL), y(BOOL)"));
	shapes.push_back(S1("a REAL decision", "SUM(x) <= 2", nullptr, S1_OBJECTIVE, "x(REAL)"));
	shapes.push_back(S1("a query-wide decision", "s <= 1", nullptr, "MAXIMIZE s", "per (): s(BOOL)"));
	shapes.push_back(S1("a keyed scope", "SUM(x) <= 2", [](LogicalDecide &decide, ClientContext &context) {
		decide.bound.keyed_scopes.emplace_back();
	}));
	// CheckCondition: the constraints.
	shapes.push_back(S1("a count that is not a bound", "SUM(x) <> 1"));
	shapes.push_back(S1("no count bound, only a fixed value", "x = 1"));
	// FixedTerms and OnlyDecisionTerms: a per-row clause that is not a fix is read as a count bound, which declines.
	shapes.push_back(S1("a per-row clause that is a square", "SUM(x) <= 2 AND POWER(x, 2) <= 1"));
	// ProveScope.
	shapes.push_back(S1("a count with a negative sign", "0 - SUM(x) >= -2"));
	// The canonicalizer reads `0 - SUM(x)` as a scale of -1, so only an edit negates the reducer itself.
	shapes.push_back(
	    S1("a count whose part has a negative sign", "SUM(x) <= 2", [](LogicalDecide &decide, ClientContext &context) {
		    Lhs(decide) = Negated(context, std::move(Lhs(decide)));
	    }));
	shapes.push_back(S1("an average where a count is", "AVG(x) <= 1"));
	shapes.push_back(S1("a sum of two aggregates", "SUM(x) + SUM(x) <= 2"));
	shapes.push_back(S1("a later bound that is not a plain count", "SUM(x) >= 1 AND 2 * SUM(x) <= 4"));
	shapes.push_back(S1("a later bound with another aggregate WHEN and clause WHEN", "SUM(x) >= 1 AND SUM(x) <= 2",
	                    [](LogicalDecide &decide, ClientContext &context) {
		                    LeftReducer(decide, 1).filter = True();
		                    decide.bound.clauses[1].scope.when = True();
	                    }));
	shapes.push_back(S1("bounds with different keys", "SUM(x) by (flag) >= 1 AND SUM(x) by (name) <= 2"));
	shapes.push_back(S1("a bound with a key beside one without", "SUM(x) by (flag) >= 1 AND SUM(x) <= 2"));
	shapes.push_back(
	    S1("a key that is a parameter", "SUM(x) by (flag) <= 2", [](LogicalDecide &decide, ClientContext &context) {
		    SetKeyElement(ByElement(decide), Parameter(Value::BOOLEAN(true)));
	    }));
	shapes.push_back(S1("a second bound without the WHEN the first has", "when flag: SUM(x) >= 1 AND SUM(x) <= 2"));
	shapes.push_back(
	    S1("bounds with different WHEN conditions", "when flag: SUM(x) >= 1 AND when NOT flag: SUM(x) <= 2"));
	shapes.push_back(S1("a WHEN that may raise", "when CAST(cap AS TINYINT) > 0: SUM(x) <= 2"));
	shapes.push_back(S1("a WHEN that is not Boolean", "SUM(x) <= 2", [](LogicalDecide &decide, ClientContext &context) {
		decide.bound.clauses[0].scope.when = make_uniq<BoundConstantExpression>(Value::INTEGER(1));
	}));
	// ProveFixedVariables.
	shapes.push_back(
	    S1("a fixed value with an infinite coefficient", "SUM(x) <= 2 AND CAST('inf' AS DOUBLE) * x <= 1"));
	shapes.push_back(S1("a not-equal value with a column coefficient", "SUM(x) <= 2 AND cap * x <> 1"));
	shapes.push_back(S1("a not-equal value with a coefficient other than 1", "SUM(x) <= 2 AND 2 * x <> 2"));
	shapes.push_back(S1("a fixed value under a WHEN that reads more than the source",
	                    "SUM(x) <= 2 AND when txid_current() >= 0: x = 1"));
	shapes.push_back(S1("a fixed value below the Boolean domain", "SUM(x) <= 2 AND x <= -1"));
	shapes.back().refused = true;
	shapes.push_back(
	    S1("a fixed value that is a constant but not a finite number", "SUM(x) <= 2 AND x = 'inf'::DOUBLE"));
	// SourceBooleanFixedValue: the value is a Boolean column or expression cast to a number.
	shapes.push_back(S1("a fixed value from a Boolean expression over a column outside the source",
	                    "SUM(x) <= 2 AND x <= flag", [](LogicalDecide &decide, ClientContext &context) {
		                    Rhs(decide, 1)->Cast<BoundCastExpression>().child = ForeignBoolean();
	                    }));
	shapes.push_back(S1("a fixed value from a Boolean expression that reads no column", "SUM(x) <= 2 AND x <= flag",
	                    [](LogicalDecide &decide, ClientContext &context) {
		                    Rhs(decide, 1)->Cast<BoundCastExpression>().child =
		                        make_uniq<BoundReferenceExpression>(LogicalType::BOOLEAN, 0);
	                    }));
	shapes.push_back(S1("a fixed value from a Boolean expression that is a parameter", "SUM(x) <= 2 AND x <= flag",
	                    [](LogicalDecide &decide, ClientContext &context) {
		                    Rhs(decide, 1)->Cast<BoundCastExpression>().child = Parameter(Value::BOOLEAN(true));
	                    }));
	// ProveBounds.
	shapes.push_back(S1("a count body with a column coefficient", "SUM(w*x) <= 2"));
	shapes.push_back(S1("a count body that adds up to two", "SUM(2*x) <= 2"));
	shapes.push_back(S1("a count body that is a square", "SUM(POWER(x, 2)) <= 2"));
	// The right-hand-side rewrite turns an aggregate on the right into a source column, so the clause holds one only
	// when the rewrite leaves it.
	shapes.push_back(
	    S1("a count bound that is an aggregate", "SUM(x) <= 2", [](LogicalDecide &decide, ClientContext &context) {
		    Rhs(decide, 0) = make_uniq<BoundAggregateExpression>(CountStarFun::GetFunction(),
		                                                         duckdb::vector<duckdb::unique_ptr<Expression>>(),
		                                                         nullptr, nullptr, AggregateType::NON_DISTINCT);
	    }));
	shapes.push_back(S1("a strict lower count bound at the exact range", "SUM(x) > 9007199254740992"));
	shapes.push_back(S1("a lower count bound above the exact range", "SUM(x) >= 1e30"));
	shapes.push_back(S1("a count bound that is a column of a correlated query", "SUM(x) <= 2",
	                    [](LogicalDecide &decide, ClientContext &context) {
		                    Rhs(decide, 0) = make_uniq<BoundColumnRefExpression>(LogicalType::INTEGER,
		                                                                         decide.SourceBindings()[2], 1);
	                    }));
	shapes.push_back(S1(
	    "a count bound that is a column outside the source", "SUM(x) <= 2",
	    [](LogicalDecide &decide, ClientContext &context) { Rhs(decide, 0) = ForeignColumn(LogicalType::INTEGER); }));
	shapes.push_back(
	    S1("a count bound that is a cast to a type that is not a number", "SUM(x) <= cap",
	       [](LogicalDecide &decide, ClientContext &context) { Rhs(decide, 0)->return_type = LogicalType::BOOLEAN; }));
	// ProveObjective.
	shapes.push_back(S1("an average objective", "SUM(x) <= 2", nullptr, "MAXIMIZE AVG(w*x)"));
	shapes.push_back(S1("an objective WHEN that reads more than the source", "SUM(x) <= 2", nullptr,
	                    "MAXIMIZE when txid_current() >= 0: SUM(w*x)"));
	shapes.push_back(S1("an objective part WHEN that reads more than the source", "SUM(x) <= 2", nullptr,
	                    "MAXIMIZE SUM(when txid_current() >= 0: w*x)"));
	shapes.push_back(S1("an objective constant", "SUM(x) <= 2", nullptr, "MAXIMIZE SUM(w*x + 1)"));
	shapes.push_back(S1("an objective divided by zero", "SUM(x) <= 2", nullptr, "MAXIMIZE SUM(w*x) / 0"));
	shapes.push_back(
	    S1("an objective scaled by infinity", "SUM(x) <= 2", nullptr, "MAXIMIZE 'inf'::DOUBLE * SUM(w*x)"));
	shapes.push_back(S1(
	    "an objective coefficient that is a string", "SUM(x) <= 2", [](LogicalDecide &decide, ClientContext &context) {
		    ColumnSlot(decide, ObjectiveReducer(decide).children[0]) = make_uniq<BoundConstantExpression>(Value("a"));
	    }));
	shapes.push_back(S1("an objective coefficient that reads a column outside the source", "SUM(x) <= 2",
	                    [](LogicalDecide &decide, ClientContext &context) {
		                    ColumnSlot(decide, ObjectiveReducer(decide).children[0]) =
		                        ForeignColumn(LogicalType::DOUBLE);
	                    }));
	shapes.push_back(S1("an objective coefficient fixed only within the query", "SUM(x) <= 2", nullptr,
	                    "MAXIMIZE SUM(txid_current()*x)"));
	shapes.push_back(S1("several objective terms where a coefficient has a child that may raise before another child",
	                    "SUM(x) <= 2", nullptr, "MAXIMIZE SUM(w*x) + SUM(least(cap*cap, 5)*x)"));
	return shapes;
}

//===--------------------------------------------------------------------===//
// A1
//===--------------------------------------------------------------------===//

const char *A1_OBJECTIVE = "MAXIMIZE SUM(w*x)";

Shape A1(const string &branch, const string &constraints, Edit edit = nullptr, const string &objective = A1_OBJECTIVE,
         const string &declaration = "x(REAL)") {
	return {branch, declaration, constraints, objective, std::move(edit)};
}

duckdb::vector<Shape> A1AppliesShapes() {
	duckdb::vector<Shape> shapes;
	shapes.push_back(A1("plain form: a per-row bound and a linear objective", "x <= cap"));
	shapes.push_back(A1("an equality and a bound under a WHEN", "x = cap AND when flag: x >= -3"));
	shapes.push_back(A1("a Boolean decision", "x <= flag", nullptr, A1_OBJECTIVE, "x(BOOL)"));
	shapes.push_back(A1("a square with a constant", "x <= cap", nullptr, "MINIMIZE SUM(POWER(x - w, 2) + 5)"));
	shapes.push_back(
	    A1("an objective part with a WHEN", "x <= cap", nullptr, "MINIMIZE when flag: SUM(POWER(w*x - 3, 2))"));
	shapes.push_back(A1("no objective", "x <= cap", nullptr, ""));
	shapes.push_back(A1("an objective constant that reads a column", "x <= 5", nullptr, "MAXIMIZE SUM(2*x + w)"));
	shapes.push_back(
	    A1("a whole-numbered decision with strict folded bounds", "x > 0 AND x < 5", nullptr, A1_OBJECTIVE, "x(INT)"));
	shapes.push_back(
	    A1("an objective part with a filter", "x <= cap",
	       [](LogicalDecide &decide, ClientContext &context) { ObjectiveReducer(decide).filter = True(); }));
	shapes.push_back(A1(
	    "a square over two terms of one decision", "x <= cap",
	    [](LogicalDecide &decide, ClientContext &context) {
		    auto &base = SquareBase(ObjectiveReducer(decide).children[0]);
		    base = Op(context, "+", decide.bound.variables[0]->Copy(), std::move(base));
	    },
	    "MINIMIZE SUM(POWER(x - w, 2))"));
	return shapes;
}

duckdb::vector<Shape> A1DeclineShapes() {
	duckdb::vector<Shape> shapes;
	// CheckCondition: the decisions.
	shapes.push_back(A1("a keyed scope", "x <= cap", [](LogicalDecide &decide, ClientContext &context) {
		decide.bound.keyed_scopes.emplace_back();
	}));
	shapes.push_back(A1("a query-wide decision", "s <= 3", nullptr, "MAXIMIZE s", "per (): s(REAL)"));
	// CheckCondition: the constraints.
	shapes.push_back(A1("an aggregate constraint", "SUM(x) <= 5"));
	shapes.push_back(A1("a not-equal constraint", "x <> 2", nullptr, A1_OBJECTIVE, "x(INT)"));
	// A constraint that is not a bound on one decision.
	shapes.push_back(A1("a product of two decisions", "x * y <= 4", nullptr, A1_OBJECTIVE, "x(REAL), y(REAL)"));
	shapes.push_back(A1("a left part over two decisions", "x + y <= 3", nullptr, A1_OBJECTIVE, "x(REAL), y(REAL)"));
	// CheckCondition: the objective.
	shapes.push_back(A1("an average objective", "x <= cap", nullptr, "MAXIMIZE AVG(w*x)"));
	shapes.push_back(A1("an objective term that is an absolute value", "x <= cap", nullptr, "MAXIMIZE SUM(ABS(x))"));
	// DirectReadBounds.
	shapes.push_back(
	    A1("a bound whose value is a parameter", "x <= cap",
	       [](LogicalDecide &decide, ClientContext &context) { Rhs(decide, 0) = Parameter(Value::DOUBLE(1)); }));
	shapes.push_back(
	    A1("a bound whose value is an aggregate", "x <= cap", [](LogicalDecide &decide, ClientContext &context) {
		    Rhs(decide, 0) = make_uniq<BoundAggregateExpression>(CountStarFun::GetFunction(),
		                                                         duckdb::vector<duckdb::unique_ptr<Expression>>(),
		                                                         nullptr, nullptr, AggregateType::NON_DISTINCT);
	    }));
	shapes.push_back(
	    A1("a bound whose value reads the decision", "x <= cap", [](LogicalDecide &decide, ClientContext &context) {
		    Rhs(decide, 0) =
		        make_uniq<BoundColumnRefExpression>(LogicalType::DOUBLE, ColumnBinding(decide.decide_index, 0));
	    }));
	shapes.push_back(
	    A1("a bound whose value has a correlated child", "x <= cap", [](LogicalDecide &decide, ClientContext &context) {
		    Rhs(decide, 0) = PairWithSourceColumn(
		        decide, context,
		        make_uniq<BoundColumnRefExpression>(LogicalType::INTEGER, decide.SourceBindings()[2], 1), 2);
	    }));
	shapes.push_back(A1("a bound whose value has a child outside the source", "x <= cap",
	                    [](LogicalDecide &decide, ClientContext &context) {
		                    Rhs(decide, 0) =
		                        PairWithSourceColumn(decide, context, ForeignColumn(LogicalType::INTEGER), 2);
	                    }));
	shapes.push_back(
	    A1("a bound whose value is a window", "x <= cap", [](LogicalDecide &decide, ClientContext &context) {
		    Rhs(decide, 0) = make_uniq<BoundWindowExpression>(ExpressionType::WINDOW_ROW_NUMBER, LogicalType::BIGINT,
		                                                      nullptr, nullptr);
	    }));
	shapes.push_back(A1("a bound under a WHEN that may raise", "when CAST(cap AS TINYINT) > 0: x <= cap"));
	shapes.push_back(
	    A1("a bound under a WHEN that is not Boolean", "x <= cap", [](LogicalDecide &decide, ClientContext &context) {
		    decide.bound.clauses[0].scope.when = make_uniq<BoundConstantExpression>(Value::INTEGER(1));
	    }));
	shapes.push_back(A1(
	    "a bound with a coefficient that is a string", "x <= cap", [](LogicalDecide &decide, ClientContext &context) {
		    Scale(context, Lhs(decide), Number(1));
		    Lhs(decide)->Cast<BoundFunctionExpression>().children[0] = make_uniq<BoundConstantExpression>(Value("a"));
	    }));
	shapes.push_back(A1("a bound with a coefficient that reads a column outside the source", "x <= cap",
	                    [](LogicalDecide &decide, ClientContext &context) {
		                    Scale(context, Lhs(decide), ForeignColumn(LogicalType::DOUBLE));
	                    }));
	shapes.push_back(A1("a Boolean bound below the domain", "x <= -1", nullptr, A1_OBJECTIVE, "x(BOOL)"));
	shapes.back().refused = true;
	// ProveObjective.
	shapes.push_back(A1("an objective WHEN that reads more than the source", "x <= cap", nullptr,
	                    "MAXIMIZE when txid_current() >= 0: SUM(w*x)"));
	shapes.push_back(A1("an objective coefficient fixed only within the query", "x <= cap", nullptr,
	                    "MAXIMIZE SUM(txid_current()*x)"));
	shapes.push_back(A1("an objective divided by zero", "x <= cap", nullptr, "MAXIMIZE SUM(w*x) / 0"));
	shapes.push_back(A1("an objective scaled by infinity", "x <= cap", nullptr, "MAXIMIZE 'inf'::DOUBLE * SUM(w*x)"));
	shapes.push_back(
	    A1("an objective part with a filter that reads more than the source", "x <= cap",
	       [](LogicalDecide &decide, ClientContext &context) { ObjectiveReducer(decide).filter = ForeignBoolean(); }));
	shapes.push_back(A1("an objective constant fixed only within the query", "x <= cap", nullptr,
	                    "MAXIMIZE SUM(w*x + txid_current())"));
	shapes.push_back(A1(
	    "a square scaled by zero", "x <= cap",
	    [](LogicalDecide &decide, ClientContext &context) {
		    Scale(context, ObjectiveReducer(decide).children[0], Number(0));
	    },
	    "MINIMIZE SUM(POWER(x - w, 2))"));
	shapes.push_back(A1(
	    "a square scaled by a number that is not finite", "x <= cap",
	    [](LogicalDecide &decide, ClientContext &context) {
		    Scale(context, ObjectiveReducer(decide).children[0], Number(std::numeric_limits<double>::quiet_NaN()));
	    },
	    "MINIMIZE SUM(POWER(x - w, 2))"));
	shapes.push_back(A1("a square weighted by a column", "x <= cap", nullptr, "MINIMIZE SUM(w * POWER(x - cap, 2))"));
	// The binder rejects an objective with two quadratic groups, so an edit adds the second square.
	shapes.push_back(A1(
	    "two squares", "x <= cap",
	    [](LogicalDecide &decide, ClientContext &context) {
		    auto &body = ObjectiveReducer(decide).children[0];
		    body = Op(context, "+", body->Copy(), std::move(body));
	    },
	    "MINIMIZE SUM(POWER(x - w, 2))"));
	shapes.push_back(
	    A1("a square over two decisions", "x <= cap", nullptr, "MINIMIZE SUM(POWER(x + y, 2))", "x(REAL), y(REAL)"));
	shapes.push_back(A1("a square with a constant fixed only within the query", "x <= cap", nullptr,
	                    "MINIMIZE SUM(POWER(x - txid_current(), 2))"));
	return shapes;
}

//===--------------------------------------------------------------------===//
// R1
//===--------------------------------------------------------------------===//

const char *R1_OBJECTIVE = "MAXIMIZE SUM(w*x)";

//! The budget is the second constraint: `x <= cap` comes first, so an edit of constraint 0 reaches a bound and an edit
//! of constraint 1 reaches the budget.
Shape R1(const string &branch, const string &constraints, Edit edit = nullptr, const string &objective = R1_OBJECTIVE,
         const string &declaration = "x(REAL)") {
	return {branch, declaration, constraints, objective, std::move(edit)};
}

duckdb::vector<Shape> R1AppliesShapes() {
	duckdb::vector<Shape> shapes;
	shapes.push_back(R1("plain form: a bound, a budget and a linear objective", "x <= cap AND SUM(cap*x) <= 5"));
	shapes.push_back(R1("a budget with no per-row bound", "SUM(cap*x) <= 5"));
	shapes.push_back(R1("an equality and a bound under a WHEN, a folded lower bound",
	                    "when flag: x = cap AND x >= -3 AND when NOT flag: x <= cap AND SUM(cap*x) <= 5"));
	shapes.push_back(R1("no objective", "x <= cap AND SUM(cap*x) <= 5", nullptr, ""));
	shapes.push_back(R1("a minimizing objective", "x <= cap AND SUM(cap*x) <= 5", nullptr, "MINIMIZE SUM(w*x)"));
	shapes.push_back(R1("an objective WHEN", "x <= cap AND SUM(cap*x) <= 5", nullptr, "MAXIMIZE when flag: SUM(w*x)"));
	shapes.push_back(
	    R1("an objective part with a WHEN", "x <= cap AND SUM(cap*x) <= 5", nullptr, "MAXIMIZE SUM(when flag: w*x)"));
	shapes.push_back(R1("a WHEN on the objective and on its part", "x <= cap AND SUM(cap*x) <= 5", nullptr,
	                    "MAXIMIZE when flag: SUM(when cap > 1: w*x)"));
	shapes.push_back(R1("an objective of two scaled parts", "x <= cap AND SUM(cap*x) <= 5", nullptr,
	                    "MAXIMIZE 2 * SUM(w*x) - SUM(f*x) / 4"));
	shapes.push_back(R1("a budget of two terms", "x <= cap AND SUM(cap*x + w*x) <= 5"));
	shapes.push_back(R1("a budget limit that is an expression", "x <= cap AND SUM(cap*x) <= 2 + 3.5::DECIMAL(5,1)"));
	shapes.push_back(R1("a negative budget limit", "x <= cap AND SUM(cap*x) <= -3"));
	// A limit read from the data: a column (an integer one, and a floating point one, which can hold NaN), an
	// expression, an aggregate of the source (a column by the time the rule reads it), on either side, with other
	// limits, under a scope.
	shapes.push_back(R1("a budget limit read from an integer column", "x <= cap AND SUM(w*x) <= cap"));
	shapes.push_back(R1("a budget limit read from a floating point column", "x <= cap AND SUM(w*x) <= f"));
	shapes.push_back(R1("a budget limit that is an expression of columns", "x <= cap AND SUM(w*x) <= cap * 2 + w"));
	shapes.push_back(
	    R1("a budget limit that is an aggregate of the source", "x <= cap AND SUM(w*x) <= 0.5 * SUM(cap)"));
	shapes.push_back(R1("a minimum read from a column", "x <= cap AND SUM(w*x) >= cap"));
	shapes.push_back(R1("an exact fill read from a column", "x <= cap AND SUM(w*x) = cap"));
	shapes.push_back(R1("a range read from the data", "SUM(w*x) >= cap AND SUM(w*x) <= cap + 10"));
	shapes.push_back(R1("a column limit beside a constant one", "SUM(w*x) >= 1 AND SUM(w*x) <= cap"));
	shapes.push_back(R1("a column limit and a constant one on the same side", "SUM(w*x) <= 7 AND SUM(w*x) <= cap"));
	shapes.push_back(R1("a column limit under a WHEN of the sum", "SUM(when flag: w*x) <= cap"));
	shapes.push_back(R1("a column limit on two decisions", "x <= cap AND y <= cap AND SUM(w*x + w*y) <= cap", nullptr,
	                    "MAXIMIZE SUM(w*x + f*y)", "x(REAL), y(REAL)"));
	// The budget's direction: a lower limit, both limits, a range, one sum compared twice.
	shapes.push_back(R1("a budget that is a minimum", "x <= cap AND SUM(cap*x) >= 1"));
	shapes.push_back(R1("a budget that is an exact fill", "x <= cap AND SUM(cap*x) = 3"));
	shapes.push_back(R1("a budget that is a range", "x <= cap AND SUM(cap*x) BETWEEN 1 AND 5"));
	shapes.push_back(R1("a budget that is a range written as two comparisons", "SUM(cap*x) >= 1 AND SUM(cap*x) <= 5"));
	shapes.push_back(R1("a budget compared twice from above, the sum of two terms",
	                    "SUM(cap*x + w*x) <= 5 AND SUM(cap*x + w*x) <= 3"));
	shapes.push_back(R1("a budget whose limits cross", "SUM(cap*x) >= 5 AND SUM(cap*x) <= 3"));
	// The budget's scope: a PER key, a WHEN written on the clause, on the aggregate or on both, and the same scope on
	// every clause of one budget, written either way.
	shapes.push_back(R1("a budget under a WHEN", "x <= cap AND when flag: SUM(cap*x) <= 5"));
	shapes.push_back(R1("a budget with an aggregate WHEN", "x <= cap AND SUM(when flag: cap*x) <= 5"));
	shapes.push_back(R1("a range under a WHEN written on both clauses",
	                    "when flag: SUM(cap*x) >= 1 AND when flag: SUM(cap*x) <= 5"));
	shapes.push_back(R1("a range with the WHEN on the clause of one and the aggregate of the other",
	                    "when flag: SUM(cap*x) >= 1 AND SUM(when flag: cap*x) <= 5"));
	shapes.push_back(R1("a range with the WHEN on the aggregate of both",
	                    "SUM(when flag: cap*x) >= 1 AND SUM(when flag: cap*x) <= 5"));
	shapes.push_back(
	    R1("a WHEN on the clause and on the aggregate", "SUM(when flag: cap*x) <= 5",
	       [](LogicalDecide &decide, ClientContext &context) { decide.bound.clauses[0].scope.when = True(); }));
	// Several decisions in one budget: the pieces of a benefit. Each decision has its own weight, value and bounds.
	shapes.push_back(R1("two decisions in one budget, each with its own bound and its own weight",
	                    "x <= cap AND y <= cap AND SUM(cap*x + w*y) <= 5", nullptr, "MAXIMIZE SUM(w*x + cap*y)",
	                    "x(REAL), y(REAL)"));
	shapes.push_back(R1("three decisions in one budget",
	                    "x <= cap AND y <= cap AND z <= cap AND SUM(w*x + w*y + w*z) <= 5", nullptr,
	                    "MAXIMIZE SUM(cap*x + cap*y + cap*z)", "x(REAL), y(REAL), z(REAL)"));
	shapes.push_back(R1("a decision the budget does not name", "SUM(cap*x) <= 5 AND y <= 1", nullptr, R1_OBJECTIVE,
	                    "x(REAL), y(REAL)"));
	shapes.push_back(R1("a decision the objective does not name", "SUM(cap*x + cap*y) <= 5", nullptr,
	                    "MAXIMIZE SUM(w*x)", "x(REAL), y(REAL)"));
	shapes.push_back(R1("a decision with a bound of its own under a WHEN",
	                    "x <= cap AND when flag: y <= cap AND SUM(cap*x + cap*y) <= 5", nullptr,
	                    "MAXIMIZE SUM(w*x + w*y)", "x(REAL), y(REAL)"));
	return shapes;
}

duckdb::vector<Shape> R1DeclineShapes() {
	duckdb::vector<Shape> shapes;
	// CheckCondition: the decision.
	// ProveDecision reads every decision, not the first alone.
	shapes.push_back(
	    R1("an INT second decision", "SUM(cap*x + cap*y) <= 5", nullptr, "MAXIMIZE SUM(w*x + w*y)", "x(REAL), y(INT)"));
	shapes.push_back(R1("a query-wide second decision", "SUM(cap*x + cap*s) <= 5", nullptr, "MAXIMIZE SUM(w*x) + s",
	                    "x(REAL), per (): s(REAL)"));
	shapes.push_back(R1("an INT decision", "SUM(cap*x) <= 5", nullptr, R1_OBJECTIVE, "x(INT)"));
	shapes.push_back(R1("a BOOL decision", "SUM(cap*x) <= 5", nullptr, R1_OBJECTIVE, "x(BOOL)"));
	shapes.push_back(R1("a query-wide decision", "SUM(cap*s) <= 5", nullptr, "MAXIMIZE s", "per (): s(REAL)"));
	shapes.push_back(R1("a keyed scope", "SUM(cap*x) <= 5", [](LogicalDecide &decide, ClientContext &context) {
		decide.bound.keyed_scopes.emplace_back();
	}));
	// CheckCondition: the constraints.
	shapes.push_back(R1("no budget, only a bound", "x <= cap"));
	// Aggregate constraints are one budget only when their sums have the same terms (ProveBudgetClause).
	shapes.push_back(R1("two budgets with different weights", "SUM(cap*x) <= 5 AND SUM(w*x) <= 7"));
	shapes.push_back(R1("two budgets with different numbers of terms", "SUM(cap*x) >= 1 AND SUM(cap*x + w*x) <= 5"));
	shapes.push_back(
	    R1("two budgets with a term of the other sign", "SUM(cap*x + w*x) >= 1 AND SUM(cap*x - w*x) <= 5"));
	// Two decisions share the budget; the clauses of one budget name the same decisions (SameBudgetTerms).
	shapes.push_back(R1("two budgets with the same weights over different decisions",
	                    "SUM(cap*x) >= 1 AND SUM(cap*y) <= 5", nullptr, "MAXIMIZE SUM(w*x + w*y)", "x(REAL), y(REAL)"));
	// A per-row constraint that reads two decisions links them.
	shapes.push_back(R1("a per-row constraint that links two decisions",
	                    "x <= cap AND y <= cap AND x + y <= 4 AND SUM(cap*x + cap*y) <= 5", nullptr,
	                    "MAXIMIZE SUM(w*x + w*y)", "x(REAL), y(REAL)"));
	// ProveBudgetScope: every clause of the budget covers the same rows.
	shapes.push_back(R1("a key on one clause of the budget only", "SUM(cap*x) by (name) >= 1 AND SUM(cap*x) <= 5"));
	shapes.push_back(R1("another key on the second clause", "SUM(cap*x) by (name) >= 1 AND SUM(cap*x) by (flag) <= 5"));
	shapes.push_back(
	    R1("a key more on the second clause", "SUM(cap*x) by (name) >= 1 AND SUM(cap*x) by (name, flag) <= 5"));
	shapes.push_back(R1("a WHEN on one clause of the budget only", "when flag: SUM(cap*x) >= 1 AND SUM(cap*x) <= 5"));
	shapes.push_back(
	    R1("another WHEN on the second clause", "when flag: SUM(cap*x) >= 1 AND when NOT flag: SUM(cap*x) <= 5"));
	shapes.push_back(R1("another WHEN on the aggregate of the second clause",
	                    "when flag: SUM(cap*x) >= 1 AND SUM(when cap > 1: cap*x) <= 5"));
	shapes.push_back(
	    R1("a WHEN on the clause and on the aggregate of the second clause",
	       "when flag: SUM(cap*x) >= 1 AND SUM(when flag: cap*x) <= 5",
	       [](LogicalDecide &decide, ClientContext &context) { decide.bound.clauses[1].scope.when = True(); }));
	shapes.push_back(
	    R1("a second clause of the budget that is not a plain sum", "SUM(cap*x) >= 1 AND 2 * SUM(cap*x) <= 5"));
	shapes.push_back(R1("a WHEN that reads more than the source", "when txid_current() >= 0: SUM(cap*x) <= 5"));
	shapes.push_back(
	    R1("an aggregate WHEN that reads more than the source", "SUM(when txid_current() >= 0: cap*x) <= 5"));
	// ProveBudget.
	shapes.push_back(R1("a scaled budget", "x <= cap AND 2 * SUM(cap*x) <= 5"));
	shapes.push_back(R1("a negated budget", "x <= cap AND 0 - SUM(cap*x) >= -5"));
	shapes.push_back(R1("a budget of two sums", "x <= cap AND SUM(cap*x) + SUM(w*x) <= 5"));
	shapes.push_back(R1("an average budget", "x <= cap AND AVG(cap*x) <= 5"));
	shapes.push_back(R1("a budget with a constant term", "x <= cap AND SUM(cap*x + 1) <= 5"));
	// DirectProveSharedScope: the budgets must share their classes.
	shapes.push_back(R1("one budget whose bounds are per class of two different columns",
	                    "x <= cap AND per flag: SUM(cap*x) >= 1 AND per name: SUM(cap*x) <= 5"));
	shapes.push_back(R1("a squared budget", "x <= cap AND SUM(POWER(x, 2)) <= 5"));
	shapes.push_back(
	    R1("a budget with a weight fixed only within the query", "x <= cap AND SUM(txid_current()*x) <= 5"));
	shapes.push_back(R1("a budget with a weight outside the source", "x <= cap AND SUM(cap*x) <= 5",
	                    [](LogicalDecide &decide, ClientContext &context) {
		                    ColumnSlot(decide, LeftReducer(decide, 1).children[0]) =
		                        ForeignColumn(LogicalType::INTEGER);
	                    }));
	// A limit of the data must be a numeric value of the source row (ProveDataLimit); a constant is read as a number.
	// The bound-side window rewrite reduces a limit that varies by row to a column, so this one has one value already.
	shapes.push_back(
	    R1("a budget limit fixed only within the query", "x <= cap AND SUM(w*x) <= SUM(cap) * txid_current()"));
	shapes.push_back(R1("a budget limit that is an aggregate the rewrite left", "x <= cap AND SUM(w*x) <= 5",
	                    [](LogicalDecide &decide, ClientContext &context) {
		                    Rhs(decide, 1) = make_uniq<BoundAggregateExpression>(
		                        CountStarFun::GetFunction(), duckdb::vector<duckdb::unique_ptr<Expression>>(), nullptr,
		                        nullptr, AggregateType::NON_DISTINCT);
	                    }));
	shapes.push_back(R1("a budget limit that is infinite", "x <= cap AND SUM(cap*x) <= 'inf'::DOUBLE"));
	shapes.push_back(R1("a budget limit of 1e20", "x <= cap AND SUM(cap*x) <= 1e20"));
	shapes.push_back(R1("a budget limit of minus 1e20", "x <= cap AND SUM(cap*x) <= -1e20"));
	shapes.push_back(R1("a minimum of 1e20", "x <= cap AND SUM(cap*x) >= 1e20"));
	shapes.push_back(R1("an exact fill that is infinite", "x <= cap AND SUM(cap*x) = 'inf'::DOUBLE"));
	// Every comparison of the budget is checked, not only the first.
	shapes.push_back(
	    R1("a second comparison of the budget with a limit of 1e20", "SUM(cap*x) >= 1 AND SUM(cap*x) <= 1e20"));
	// ProveBounds.
	shapes.push_back(
	    R1("a bound whose value reads a column outside the source", "x <= cap AND SUM(cap*x) <= 5",
	       [](LogicalDecide &decide, ClientContext &context) { Rhs(decide, 0) = ForeignColumn(LogicalType::DOUBLE); }));
	shapes.push_back(R1("a bound below the built-in domain", "x <= -1 AND SUM(cap*x) <= 5"));
	shapes.back().refused = true;
	shapes.push_back(R1("an objective WHEN that reads more than the source", "x <= cap AND SUM(cap*x) <= 5", nullptr,
	                    "MAXIMIZE when txid_current() >= 0: SUM(w*x)"));
	shapes.push_back(R1("an objective part WHEN that reads more than the source", "x <= cap AND SUM(cap*x) <= 5",
	                    nullptr, "MAXIMIZE SUM(when txid_current() >= 0: w*x)"));
	shapes.push_back(R1("an average objective", "x <= cap AND SUM(cap*x) <= 5", nullptr, "MAXIMIZE AVG(w*x)"));
	// A term that multiplies two decisions is not a value per decision (OnlyLinearTerms).
	shapes.push_back(R1("an objective product of two decisions", "x <= cap AND y <= cap AND SUM(cap*x + cap*y) <= 5",
	                    nullptr, "MAXIMIZE SUM(x*y)", "x(REAL), y(REAL)"));
	shapes.push_back(R1("an objective constant", "x <= cap AND SUM(cap*x) <= 5", nullptr, "MAXIMIZE SUM(w*x + 1)"));
	shapes.push_back(
	    R1("an objective square", "x <= cap AND SUM(cap*x) <= 5", nullptr, "MINIMIZE SUM(POWER(x - w, 2))"));
	shapes.push_back(
	    R1("an objective divided by zero", "x <= cap AND SUM(cap*x) <= 5", nullptr, "MAXIMIZE SUM(w*x) / 0"));
	shapes.push_back(R1("an objective coefficient fixed only within the query", "x <= cap AND SUM(cap*x) <= 5", nullptr,
	                    "MAXIMIZE SUM(txid_current()*x)"));
	return shapes;
}

//! The shapes that carry a `by` key, which a rule that reads the key applies to.
duckdb::vector<Shape> S1KeyedShapes() {
	duckdb::vector<Shape> shapes;
	shapes.push_back(S1("counts per a column", "SUM(x) by (flag) <= 2"));
	shapes.push_back(S1("a count per class of a column", "per flag: SUM(x) <= cap"));
	shapes.push_back(S1("counts per two columns", "SUM(x) by (name, flag) <= 1"));
	// A key is one key in whichever order its elements are written.
	shapes.push_back(S1("bounds whose keys list the same columns in another order",
	                    "SUM(x) by (flag, name) >= 1 AND SUM(x) by (name, flag) <= 2"));
	shapes.push_back(S1("counts per an expression", "SUM(x) by (cap + 1) <= 2"));
	// A relation's columns compare NULL as a value, so its rows are all in a group.
	shapes.push_back(S1("counts per a relation", "SUM(x) by (t) <= 1"));
	shapes.push_back(S1("counts per a column under a WHEN", "when cap > 1: SUM(x) by (flag) <= 2"));
	shapes.push_back(S1("a range per a column", "SUM(x) by (flag) >= 1 AND SUM(x) by (flag) <= 2"));
	shapes.push_back(S1("a source-valued bound per a column", "SUM(x) by (flag) <= cap"));
	shapes.push_back(S1("a fixed value beside a count per a column", "SUM(x) by (flag) <= 2 AND x >= flag"));
	return shapes;
}

duckdb::vector<Shape> R1KeyedShapes() {
	duckdb::vector<Shape> shapes;
	shapes.push_back(R1("a budget per a column", "SUM(cap*x) by (name) <= 5"));
	shapes.push_back(R1("a budget per class of a column", "x <= cap AND per flag: SUM(cap*x) <= 5"));
	shapes.push_back(R1("a budget per two columns", "SUM(cap*x) by (name, flag) <= 5"));
	shapes.push_back(R1("a budget per an expression", "SUM(cap*x) by (cap + 1) <= 5"));
	shapes.push_back(R1("a budget per a relation", "SUM(cap*x) by (t) <= 5"));
	shapes.push_back(R1("a budget per a column under a WHEN", "when flag: SUM(cap*x) by (name) <= 5"));
	shapes.push_back(R1("a column limit per a column and under a WHEN", "when flag: SUM(w*x) by (name) <= cap"));
	shapes.push_back(
	    R1("a range with the same key on both clauses", "SUM(cap*x) by (name) >= 1 AND SUM(cap*x) by (name) <= 5"));
	shapes.push_back(R1("a range whose keys list the same columns in another order",
	                    "SUM(cap*x) by (name, flag) >= 1 AND SUM(cap*x) by (flag, name) <= 5"));
	shapes.push_back(R1("two decisions in a budget per a column", "SUM(cap*x + cap*y) by (name) <= 5", nullptr,
	                    "MAXIMIZE SUM(w*x + w*y)", "x(REAL), y(REAL)"));
	return shapes;
}

TEST_CASE("S1 applies to the forms of its class", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	ExpectApplies(MakeS1UniformMatroidRule, con, S1AppliesShapes());
	ExpectApplies(MakeS1UniformMatroidRule, con, S1KeyedShapes());
}

TEST_CASE("S1 declines each shape that is not exactly its class", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	ExpectDeclines(MakeS1UniformMatroidRule, con, S1DeclineShapes());
}

TEST_CASE("A1 applies to the forms of its class", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	ExpectApplies(MakeA1SeparableBoxRule, con, A1AppliesShapes());
}

TEST_CASE("A1 declines each shape that is not exactly its class", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	ExpectDeclines(MakeA1SeparableBoxRule, con, A1DeclineShapes());
}

TEST_CASE("R1 applies to the forms of its class", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	ExpectApplies(MakeR1ContinuousKnapsackRule, con, R1AppliesShapes());
	ExpectApplies(MakeR1ContinuousKnapsackRule, con, R1KeyedShapes());
}

TEST_CASE("R1 declines each shape that is not exactly its class", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	ExpectDeclines(MakeR1ContinuousKnapsackRule, con, R1DeclineShapes());
}

//===--------------------------------------------------------------------===//
// N1
//===--------------------------------------------------------------------===//

const char *N1_LIMIT = "SUM(POWER(x, 2)) <= 25";
const char *N1_OBJECTIVE = "MAXIMIZE SUM(w*x)";

Shape N1(const string &branch, const string &constraints, Edit edit = nullptr, const string &objective = N1_OBJECTIVE,
         const string &declaration = "x(REAL)") {
	return {branch, declaration, constraints, objective, std::move(edit)};
}

//! A shape whose limit is the plain one and whose objective is the one the case is about.
Shape N1Objective(const string &branch, const string &objective, Edit edit = nullptr) {
	return N1(branch, N1_LIMIT, std::move(edit), objective);
}

duckdb::vector<Shape> N1AppliesShapes() {
	duckdb::vector<Shape> shapes;
	// Every spelling of the limit reads as one square.
	shapes.push_back(N1("the plain form", N1_LIMIT));
	shapes.push_back(N1("a product of the decision with itself", "SUM(x * x) <= 25"));
	shapes.push_back(N1("a power written with stars", "SUM(x ** 2) <= 25"));
	shapes.push_back(N1("a norm", "norm(x, 2) <= 25"));
	shapes.push_back(N1("a factor on the square", "SUM(2 * POWER(x, 2)) <= 50"));
	shapes.push_back(N1("a slope in the square", "SUM(POWER(2 * x, 2)) <= 100"));
	// A slope read from the data: q is the coefficient times the slope squared, never negative.
	shapes.push_back(N1("a row-valued slope in the square", "SUM(POWER(w * x, 2)) <= 25"));
	shapes.push_back(N1("the root of a column as the slope", "SUM(POWER(SQRT(w) * x, 2)) <= 25"));
	shapes.push_back(N1("a constant coefficient on a row-valued slope", "SUM(2 * POWER(w * x, 2)) <= 50"));
	shapes.push_back(N1("a row-valued slope under a key and a column limit", "SUM(POWER(w * x, 2)) by (name) <= cap"));
	// The box.
	shapes.push_back(N1("the default box written out", "x >= 0 AND SUM(POWER(x, 2)) <= 25"));
	shapes.push_back(N1("a free domain", "x >= -1e30 AND SUM(POWER(x, 2)) <= 25"));
	// The limit.
	shapes.push_back(N1("a negative limit", "SUM(POWER(x, 2)) <= -1"));
	shapes.push_back(
	    N1("a limit over a small factor that passes a DOUBLE as B / q", "SUM(1e-300 * POWER(x, 2)) <= 1e19"));
	shapes.push_back(N1("a column limit", "SUM(POWER(x, 2)) <= cap"));
	shapes.push_back(N1("a column limit per a column", "SUM(POWER(x, 2)) by (name) <= cap"));
	shapes.push_back(N1("a limit left as an aggregate of the rows", "SUM(POWER(x, 2)) <= 0.5 * SUM(w)"));
	shapes.push_back(N1("a limit left as an aggregate of the group", "SUM(POWER(x, 2)) by (name) <= SUM(w) by (name)"));
	// Scope.
	shapes.push_back(N1("a key", "SUM(POWER(x, 2)) by (name) <= 25"));
	shapes.push_back(N1("a class", "per flag: SUM(POWER(x, 2)) <= 25"));
	shapes.push_back(N1("a class and a key", "per flag: SUM(POWER(x, 2)) by (flag) <= 25"));
	shapes.push_back(N1("a WHEN on the clause", "when flag: SUM(POWER(x, 2)) <= 25"));
	shapes.push_back(N1("a WHEN inside the sum", "SUM(when flag: POWER(x, 2)) <= 25"));
	// The objective.
	shapes.push_back(N1Objective("no objective", ""));
	shapes.push_back(N1Objective("a minimum", "MINIMIZE SUM(w*x)"));
	shapes.push_back(N1Objective("a constant term", "MAXIMIZE SUM(w*x + 5)"));
	shapes.push_back(N1Objective("several parts", "MAXIMIZE SUM(w*x) - SUM(f*x)"));
	shapes.push_back(N1Objective("a square", "MINIMIZE SUM(POWER(x - w, 2))"));
	shapes.push_back(N1Objective("a square with a slope", "MINIMIZE SUM(POWER(2 * x - w, 2))"));
	shapes.push_back(N1Objective("a negated square, maximized", "MAXIMIZE -SUM(POWER(x - w, 2))"));
	shapes.push_back(N1Objective("a square and a linear term", "MINIMIZE SUM(POWER(x - w, 2) + f*x)"));
	shapes.push_back(
	    N1Objective("a square of a slope alone, and a linear part", "MINIMIZE SUM(POWER(x, 2)) + SUM(w*x)"));
	shapes.push_back(N1Objective("a square under a WHEN, with no linear term elsewhere",
	                             "MINIMIZE SUM(when flag: POWER(x - w, 2))"));
	shapes.push_back(N1Objective("a square under a WHEN, with its linear term in its part",
	                             "MINIMIZE SUM(when flag: POWER(x - w, 2) + f*x)"));
	// A column the table declares NOT NULL needs no NULL guard, so its square is on every row.
	shapes.push_back(Over(N1Objective("a square of a NOT NULL column with a linear term elsewhere",
	                                  "MINIMIZE SUM(POWER(x - w, 2)) + SUM(f*x)"),
	                      NOT_NULL_ROWS));
	// A quotient by a constant other than 0 is NULL only where its dividend is, so a NOT NULL dividend needs no guard.
	shapes.push_back(Over(N1Objective("a square of a quotient of a NOT NULL column by a constant",
	                                  "MINIMIZE SUM(POWER(x - w / 2, 2)) + SUM(f*x)"),
	                      NOT_NULL_ROWS));
	return shapes;
}

duckdb::vector<Shape> N1DeclineShapes() {
	duckdb::vector<Shape> shapes;
	// CheckCondition: the decision.
	shapes.push_back(
	    N1("two decisions", "SUM(POWER(x, 2)) <= 25 AND y <= 1", nullptr, N1_OBJECTIVE, "x(REAL), y(REAL)"));
	shapes.push_back(N1("an INT decision", N1_LIMIT, nullptr, N1_OBJECTIVE, "x(INT)"));
	shapes.push_back(N1("a BOOL decision", N1_LIMIT, nullptr, N1_OBJECTIVE, "x(BOOL)"));
	shapes.push_back(N1("a query-wide decision", N1_LIMIT, [](LogicalDecide &decide, ClientContext &context) {
		decide.bound.variable_scopes[0].scope = DecideVarScope::GLOBAL;
	}));
	shapes.push_back(N1("a keyed scope", N1_LIMIT, [](LogicalDecide &decide, ClientContext &context) {
		decide.bound.keyed_scopes.emplace_back();
	}));
	// ProveLimitClause: the one aggregate clause.
	shapes.push_back(N1("no aggregate clause", "x >= 0"));
	shapes.push_back(N1("a per-row square", "POWER(x, 2) <= 9"));
	shapes.push_back(N1("two limit clauses", "SUM(POWER(x, 2)) <= 25 AND SUM(POWER(x, 2)) <= 9"));
	shapes.push_back(N1("a limit from below as well", "SUM(POWER(x, 2)) >= 1 AND SUM(POWER(x, 2)) <= 25"));
	shapes.push_back(N1("a BETWEEN limit", "SUM(POWER(x, 2)) BETWEEN 1 AND 25"));
	shapes.push_back(N1("an equal limit", "SUM(POWER(x, 2)) = 25"));
	shapes.push_back(N1("a limit from below", "SUM(POWER(x, 2)) >= 25"));
	shapes.push_back(N1("a scaled sum", "2 * SUM(POWER(x, 2)) <= 50"));
	shapes.push_back(N1("a negated sum", "-SUM(POWER(x, 2)) >= -25"));
	shapes.push_back(N1("an average", "AVG(POWER(x, 2)) <= 25"));
	shapes.push_back(N1("a WHEN that reads more than the source", "when txid_current() >= 0: SUM(POWER(x, 2)) <= 25"));
	shapes.push_back(N1("a linear limit", "SUM(x) <= 25"));
	shapes.push_back(N1("a square and a linear term in the limit", "SUM(POWER(x, 2) + w * x) <= 25"));
	shapes.push_back(N1("a square and a constant term in the limit", "SUM(POWER(x, 2) + 1) <= 25"));
	shapes.push_back(N1("a ball off center by a constant", "SUM(POWER(x - 1, 2)) <= 25"));
	shapes.push_back(N1("a ball off center by a column", "SUM(POWER(x - w, 2)) <= 25"));
	// The coefficient of the square folds to one positive constant; only the slope inside it may be a row's value.
	shapes.push_back(N1("a row-valued weight on the square in the limit", "SUM(w * POWER(x, 2)) <= 25"));
	shapes.push_back(N1("a row-valued weight written as a product in the limit", "SUM(w * x * x) <= 25"));
	shapes.push_back(N1("a negative weight on a row-valued slope in the limit", "SUM(-POWER(w * x, 2)) <= 25"));
	shapes.push_back(N1("a row-valued slope in the limit and a square in the objective", "SUM(POWER(w * x, 2)) <= 25",
	                    nullptr, "MINIMIZE SUM(POWER(x - w, 2))"));
	shapes.push_back(N1("a slope in the limit fixed only within the query", "SUM(POWER(txid_current() * x, 2)) <= 25"));
	// The read of the square stops at this term, with the slope already read: only the read's own answer declines it.
	shapes.push_back(
	    N1("a center in the limit fixed only within the query", "SUM(POWER(x + txid_current(), 2)) <= 25"));
	shapes.push_back(
	    N1("a square of slope zero in the limit", N1_LIMIT, [](LogicalDecide &decide, ClientContext &context) {
		    Scale(context, ColumnSlot(decide, LeftReducer(decide).children[0], true), Number(0));
	    }));
	shapes.push_back(N1("a square past a DOUBLE", "SUM(POWER(1e200 * x, 2)) <= 25"));
	shapes.push_back(N1("a negative square", "SUM(-POWER(x, 2)) <= 25"));
	// DirectReadLimit.
	shapes.push_back(N1("a limit of 1e20", "SUM(POWER(x, 2)) <= 1e20"));
	shapes.push_back(N1("a limit of minus 1e20", "SUM(POWER(x, 2)) <= -1e20"));
	shapes.push_back(N1("an infinite limit", "SUM(POWER(x, 2)) <= 'inf'::DOUBLE"));
	shapes.push_back(N1("a limit fixed only within the query", "SUM(POWER(x, 2)) <= txid_current()"));
	// ProveBox.
	shapes.push_back(N1("an upper bound", "x <= 2 AND SUM(POWER(x, 2)) <= 25"));
	shapes.push_back(N1("an upper bound that would not bind", "x <= 50 AND SUM(POWER(x, 2)) <= 25"));
	shapes.push_back(N1("a large upper bound", "x <= 1e19 AND SUM(POWER(x, 2)) <= 25"));
	shapes.push_back(N1("a column upper bound", "x <= cap AND SUM(POWER(x, 2)) <= 25"));
	shapes.push_back(N1("a lower bound below zero", "x >= -2 AND SUM(POWER(x, 2)) <= 25"));
	shapes.push_back(N1("a lower bound above zero", "x >= 1 AND SUM(POWER(x, 2)) <= 25"));
	shapes.push_back(N1("a large lower bound", "x >= -1e19 AND SUM(POWER(x, 2)) <= 25"));
	shapes.push_back(N1("a bound under a WHEN", "when flag: x >= 0 AND SUM(POWER(x, 2)) <= 25"));
	shapes.push_back(
	    N1("a bound that DirectReadBounds cannot read", "x <= 2 AND SUM(POWER(x, 2)) <= 25",
	       [](LogicalDecide &decide, ClientContext &context) { Rhs(decide, 0) = ForeignColumn(LogicalType::DOUBLE); }));
	// ProveObjective: the part.
	shapes.push_back(N1Objective("an average objective", "MAXIMIZE AVG(w*x)"));
	shapes.push_back(
	    N1Objective("an objective coefficient fixed only within the query", "MAXIMIZE SUM(txid_current()*x)"));
	shapes.push_back(N1Objective("an objective divided by zero", "MAXIMIZE SUM(w*x) / 0"));
	shapes.push_back(N1Objective("an objective WHEN that reads more than the source",
	                             "MAXIMIZE when txid_current() >= 0: SUM(w*x)"));
	// ProveObjective: the terms.
	shapes.push_back(
	    N1Objective("an objective constant fixed only within the query", "MAXIMIZE SUM(w*x + txid_current())"));
	shapes.push_back(N1Objective("a term that is neither linear, constant nor a square", N1_OBJECTIVE,
	                             [](LogicalDecide &decide, ClientContext &context) {
		                             auto shifted = Op(context, "+", decide.bound.variables[0]->Copy(), Number(1));
		                             Scale(context, ObjectiveReducer(decide).children[0], std::move(shifted));
	                             }));
	shapes.push_back(N1Objective("two squares in one part", "MINIMIZE SUM(POWER(x - w, 2))",
	                             [](LogicalDecide &decide, ClientContext &context) {
		                             auto &body = ObjectiveReducer(decide).children[0];
		                             body = Op(context, "+", std::move(body), DecisionSquared(decide, context));
	                             }));
	shapes.push_back(N1Objective("two squares in two parts", "MINIMIZE SUM(POWER(x, 2)) + SUM(w*x)",
	                             [](LogicalDecide &decide, ClientContext &context) {
		                             auto &body = ObjectiveReducer(decide, 1).children[0];
		                             body = Op(context, "+", std::move(body), DecisionSquared(decide, context));
	                             }));
	shapes.push_back(N1Objective("a row-valued slope in the objective", "MINIMIZE SUM(POWER(w * x - 1, 2))"));
	shapes.push_back(N1Objective("a slope in the objective fixed only within the query",
	                             "MINIMIZE SUM(POWER(txid_current() * x, 2))"));
	shapes.push_back(N1Objective("a center in the objective fixed only within the query",
	                             "MINIMIZE SUM(POWER(x - txid_current(), 2))"));
	shapes.push_back(N1Objective("a square weighted by a column", "MINIMIZE SUM(w * POWER(x, 2))"));
	shapes.push_back(N1Objective("a square of slope zero in the objective", "MINIMIZE SUM(POWER(x, 2))",
	                             [](LogicalDecide &decide, ClientContext &context) {
		                             Scale(context, ColumnSlot(decide, ObjectiveReducer(decide).children[0], true),
		                                   Number(0));
	                             }));
	shapes.push_back(N1Objective("a square past a DOUBLE", "MINIMIZE SUM(POWER(1e200 * x, 2))"));
	shapes.push_back(
	    N1Objective("a square past a DOUBLE with its part's factor", "MINIMIZE 1e308 * SUM(1e10 * POWER(x - w, 2))"));
	shapes.push_back(N1Objective("a maximized convex square", "MAXIMIZE SUM(POWER(x - w, 2))"));
	shapes.push_back(N1Objective("a minimized concave square", "MINIMIZE SUM(-POWER(x - w, 2))"));
	shapes.push_back(N1Objective("a minimized negated part", "MINIMIZE -SUM(POWER(x - w, 2))"));
	// ProveObjective: K is one constant on every row with a linear term.
	shapes.push_back(N1Objective("a square under a part WHEN with a linear term elsewhere",
	                             "MINIMIZE SUM(when flag: POWER(x, 2)) + SUM(f*x)"));
	shapes.push_back(N1Objective("a square under a NULL guard with a linear term elsewhere",
	                             "MINIMIZE SUM(POWER(x - w, 2)) + SUM(f*x)"));
	// A quotient by a column is NULL where the column is 0, so its guard stays though both columns are NOT NULL.
	shapes.push_back(Over(N1Objective("a square of a quotient of NOT NULL columns with a linear term elsewhere",
	                                  "MINIMIZE SUM(POWER(x - w / f, 2)) + SUM(f*x)"),
	                      NOT_NULL_ROWS));
	return shapes;
}

TEST_CASE("N1 applies to the forms of its class", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	CreateNotNullRows(con);
	ExpectApplies(MakeN1EuclideanBallRule, con, N1AppliesShapes());
}

TEST_CASE("N1 declines each shape that is not exactly its class", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	CreateNotNullRows(con);
	ExpectDeclines(MakeN1EuclideanBallRule, con, N1DeclineShapes());
}

//===--------------------------------------------------------------------===//
// A2
//===--------------------------------------------------------------------===//

const char *A2_OBJECTIVE = "MINIMIZE SUM(POWER(c - w, 2))";

Shape A2(const string &branch, const string &constraints, Edit edit = nullptr, const string &objective = A2_OBJECTIVE,
         const string &declaration = "per (): c(REAL)") {
	return {branch, declaration, constraints, objective, std::move(edit)};
}

duckdb::vector<Shape> A2AppliesShapes() {
	duckdb::vector<Shape> shapes;
	shapes.push_back(
	    A2("plain form: constant bounds and the square of the decision minus a column", "c BETWEEN 0 AND 10"));
	shapes.push_back(A2("one bound, the other the default", "c <= 10"));
	shapes.push_back(A2("an interval with an open lower end", "c >= -1e30 AND c <= 4"));
	shapes.push_back(A2("an empty interval", "c >= 5 AND c <= 3"));
	shapes.push_back(
	    A2("the column minus the decision", "c BETWEEN 0 AND 10", nullptr, "MINIMIZE SUM(POWER(w - c, 2))"));
	shapes.push_back(
	    A2("a factor on the square", "c BETWEEN 0 AND 10", nullptr, "MINIMIZE 3 * SUM(POWER(c - w, 2)) / 2"));
	shapes.push_back(
	    A2("a maximized negative square", "c BETWEEN 0 AND 10", nullptr, "MAXIMIZE -SUM(POWER(c - w, 2))"));
	shapes.push_back(
	    A2("an objective WHEN", "c BETWEEN 0 AND 10", nullptr, "MINIMIZE when flag: SUM(POWER(c - w, 2))"));
	shapes.push_back(
	    A2("a WHEN on the sum", "c BETWEEN 0 AND 10", nullptr, "MINIMIZE SUM(when flag: POWER(c - w, 2))"));
	shapes.push_back(A2("an objective constant", "c BETWEEN 0 AND 10", nullptr, "MINIMIZE SUM(POWER(c - w, 2)) + 5"));
	shapes.push_back(A2("a slope other than one", "c BETWEEN 0 AND 10", nullptr, "MINIMIZE SUM(POWER(2 * c - w, 2))"));
	// The absolute loss and the maximum absolute loss.
	shapes.push_back(A2("an absolute value", "c BETWEEN 0 AND 10", nullptr, "MINIMIZE SUM(ABS(c - w))"));
	shapes.push_back(
	    A2("an absolute value written as the L1 norm", "c BETWEEN 0 AND 10", nullptr, "MINIMIZE norm(c - w, 1)"));
	shapes.push_back(A2("a slope and weights on an absolute value", "c BETWEEN 0 AND 10", nullptr,
	                    "MINIMIZE 3 * SUM(2 * ABS(w - 2 * c))"));
	shapes.push_back(
	    A2("a maximized negated absolute value", "c BETWEEN 0 AND 10", nullptr, "MAXIMIZE -SUM(ABS(c - w))"));
	shapes.push_back(
	    A2("an absolute value under a WHEN", "c BETWEEN 0 AND 10", nullptr, "MINIMIZE when flag: SUM(ABS(c - w))"));
	shapes.push_back(A2("a maximum absolute value", "c BETWEEN 0 AND 10", nullptr, "MINIMIZE MAX(ABS(c - w))"));
	shapes.push_back(A2("a maximum absolute value written as the infinity norm", "c BETWEEN 0 AND 10", nullptr,
	                    "MINIMIZE norm(c - w, 'inf')"));
	shapes.push_back(A2("a factor and a weight on a maximum absolute value", "c BETWEEN 0 AND 10", nullptr,
	                    "MINIMIZE 2 * MAX(3 * ABS(c - w))"));
	shapes.push_back(A2("a maximum absolute value of a keyed decision", "c BETWEEN 0 AND 10", nullptr,
	                    "MINIMIZE MAX(ABS(c - w))", "per name: c(REAL)"));
	// A weight read from the data has no sign before the rows: the plan reads the sign of the total.
	shapes.push_back(
	    A2("a square weighted by a column", "c BETWEEN 0 AND 10", nullptr, "MINIMIZE SUM(cap * POWER(c - w, 2))"));
	shapes.push_back(A2("a maximized square weighted by a column", "c BETWEEN 0 AND 10", nullptr,
	                    "MAXIMIZE SUM(cap * POWER(c - w, 2))"));
	// Bounds read from the data, or under a WHEN, are clauses the plan intersects per class.
	shapes.push_back(A2("a bound read from the data", "c <= cap"));
	shapes.push_back(A2("a lower bound read from the data", "c >= w - 4"));
	shapes.push_back(A2("a bound under a WHEN", "when flag: c BETWEEN 1 AND w"));
	shapes.push_back(A2("a floor lowered under a WHEN", "when flag: c >= -4"));
	// A keyed decision: a column element has no class on a NULL, and so does each column of a key of two.
	shapes.push_back(
	    A2("a decision keyed by a column", "c BETWEEN 0 AND 10", nullptr, A2_OBJECTIVE, "per name: c(REAL)"));
	shapes.push_back(
	    A2("a decision keyed by two columns", "c BETWEEN 0 AND 10", nullptr, A2_OBJECTIVE, "per name, flag: c(REAL)"));
	// A relation element takes a NULL as a value of its own.
	shapes.push_back(
	    A2("a decision keyed by a relation", "c BETWEEN 0 AND 10", nullptr, A2_OBJECTIVE, "per t: c(REAL)"));
	return shapes;
}

duckdb::vector<Shape> A2DeclineShapes() {
	duckdb::vector<Shape> shapes;
	// CheckCondition: the decision.
	shapes.push_back(A2("two decisions", "c <= 5 AND d <= 5", nullptr, A2_OBJECTIVE, "per (): c(REAL), d(REAL)"));
	shapes.push_back(A2("a whole-numbered decision", "c BETWEEN 0 AND 10", nullptr, A2_OBJECTIVE, "per (): c(INT)"));
	shapes.push_back(A2("a decision of each row", "c BETWEEN 0 AND 10", nullptr, A2_OBJECTIVE, "c(REAL)"));
	// ProveInterval.
	shapes.push_back(A2("a constraint that is not a bound", "c * c <= 4"));
	shapes.push_back(A2("a bound below the built-in domain", "c <= -1"));
	shapes.back().refused = true;
	// ProveObjective.
	shapes.push_back(A2("no objective", "c BETWEEN 0 AND 10", nullptr, ""));
	shapes.push_back(A2("an average objective", "c BETWEEN 0 AND 10", nullptr, "MINIMIZE AVG(POWER(c - w, 2))"));
	shapes.push_back(A2("a square fixed only within the query", "c BETWEEN 0 AND 10", nullptr,
	                    "MINIMIZE SUM(POWER(c - w * txid_current(), 2))"));
	shapes.push_back(A2("a linear objective", "c BETWEEN 0 AND 10", nullptr, "MINIMIZE SUM(w * c)"));
	shapes.push_back(
	    A2("a linear term beside the square", "c BETWEEN 0 AND 10", nullptr, "MINIMIZE SUM(POWER(c - w, 2) + w * c)"));
	shapes.push_back(A2("a per-row constant beside the square", "c BETWEEN 0 AND 10", nullptr,
	                    "MINIMIZE SUM(POWER(c - w, 2) + cap)"));
	shapes.push_back(A2("a square weighted by a value fixed only within the query", "c BETWEEN 0 AND 10", nullptr,
	                    "MINIMIZE SUM(txid_current() * POWER(c - w, 2))"));
	shapes.push_back(
	    A2("a slope read from the data", "c BETWEEN 0 AND 10", nullptr, "MINIMIZE SUM(POWER(w * c - f, 2))"));
	shapes.push_back(
	    A2("a square of slope zero", "c BETWEEN 0 AND 10", [](LogicalDecide &decide, ClientContext &context) {
		    Scale(context, ColumnSlot(decide, ObjectiveReducer(decide).children[0], true), Number(0));
	    }));
	shapes.push_back(
	    A2("a square past a DOUBLE", "c BETWEEN 0 AND 10", nullptr, "MINIMIZE SUM(POWER(1e200 * c - w, 2))"));
	// ProveObjective: the absolute loss and the maximum absolute loss.
	shapes.push_back(
	    A2("an absolute value weighted by a column", "c BETWEEN 0 AND 10", nullptr, "MINIMIZE SUM(cap * ABS(c - w))"));
	shapes.push_back(A2("a maximum of absolute values weighted by a column", "c BETWEEN 0 AND 10", nullptr,
	                    "MINIMIZE MAX(cap * ABS(c - w))"));
	shapes.push_back(A2("a maximized absolute value", "c BETWEEN 0 AND 10", nullptr, "MAXIMIZE SUM(ABS(c - w))"));
	shapes.push_back(A2("a negated absolute value", "c BETWEEN 0 AND 10", nullptr, "MINIMIZE SUM(-ABS(c - w))"));
	shapes.push_back(
	    A2("a maximized maximum absolute value", "c BETWEEN 0 AND 10", nullptr, "MAXIMIZE MAX(ABS(c - w))"));
	shapes.push_back(
	    A2("a negated maximum absolute value", "c BETWEEN 0 AND 10", nullptr, "MINIMIZE -MAX(ABS(c - w))"));
	shapes.push_back(
	    A2("a second absolute value", "c BETWEEN 0 AND 10", nullptr, "MINIMIZE SUM(ABS(c - w) + ABS(c - cap))"));
	shapes.push_back(
	    A2("a constant beside the absolute value", "c BETWEEN 0 AND 10", nullptr, "MINIMIZE SUM(ABS(c - w) + cap)"));
	shapes.push_back(A2("a linear term beside the absolute value", "c BETWEEN 0 AND 10", nullptr,
	                    "MINIMIZE SUM(ABS(c - w) + w * c)"));
	shapes.push_back(A2("an average of absolute values", "c BETWEEN 0 AND 10", nullptr, "MINIMIZE AVG(ABS(c - w))"));
	shapes.push_back(A2("a minimum of absolute values", "c BETWEEN 0 AND 10", nullptr, "MINIMIZE MIN(ABS(c - w))"));
	shapes.push_back(A2("an absolute value fixed only within the query", "c BETWEEN 0 AND 10", nullptr,
	                    "MINIMIZE SUM(ABS(c - w * txid_current()))"));
	// The slope is a sum of terms, the first of which is a constant.
	shapes.push_back(A2("an absolute value with a slope partly fixed only within the query", "c BETWEEN 0 AND 10",
	                    nullptr, "MINIMIZE SUM(ABS(c + txid_current() * c - w))"));
	shapes.push_back(A2("an absolute value with a slope partly read from the data", "c BETWEEN 0 AND 10", nullptr,
	                    "MINIMIZE SUM(ABS(c + cap * c - w))"));
	shapes.push_back(A2("a maximum absolute value whose factor and weight together pass a DOUBLE", "c BETWEEN 0 AND 10",
	                    nullptr, "MINIMIZE 1e200 * MAX(1e200 * ABS(c - w))"));
	// A divisor is read as the factor it divides by: this one leaves a weight below the normal range.
	shapes.push_back(A2("an absolute value divided into the subnormal range", "c BETWEEN 0 AND 10", nullptr,
	                    "MINIMIZE SUM(ABS(c - w)) / 1e308"));
	shapes.push_back(A2(
	    "an absolute value of slope zero", "c BETWEEN 0 AND 10",
	    [](LogicalDecide &decide, ClientContext &context) {
		    Scale(context, ColumnSlot(decide, ObjectiveReducer(decide).children[0], true), Number(0));
	    },
	    "MINIMIZE SUM(ABS(c - w))"));
	shapes.push_back(A2("an absolute value past a DOUBLE", "c BETWEEN 0 AND 10", nullptr,
	                    "MINIMIZE SUM(1e200 * ABS(1e200 * c - w))"));
	shapes.push_back(A2("an absolute value below the normal range", "c BETWEEN 0 AND 10", nullptr,
	                    "MINIMIZE SUM(1e-200 * ABS(1e-200 * c - w))"));
	shapes.push_back(A2("an absolute value whose WHEN reads more than the source", "c BETWEEN 0 AND 10", nullptr,
	                    "MINIMIZE when txid_current() >= 0: SUM(ABS(c - w))"));
	shapes.push_back(A2(
	    "an absolute value with a factor that is not a constant", "c BETWEEN 0 AND 10",
	    [](LogicalDecide &decide, ClientContext &context) {
		    Scale(context, ReducerSlot(decide.bound.objective.body), ForeignColumn(LogicalType::DOUBLE));
	    },
	    "MINIMIZE SUM(ABS(c - w))"));
	shapes.push_back(A2(
	    "a qualified absolute value", "c BETWEEN 0 AND 10",
	    [](LogicalDecide &decide, ClientContext &context) {
		    decide.bound.keyed_scopes.emplace_back();
		    ObjectiveReducer(decide).per = 0;
	    },
	    "MINIMIZE SUM(ABS(c - w))"));
	shapes.push_back(A2(
	    "a qualified maximum absolute value", "c BETWEEN 0 AND 10",
	    [](LogicalDecide &decide, ClientContext &context) {
		    decide.bound.keyed_scopes.emplace_back();
		    ObjectiveReducer(decide).per = 0;
	    },
	    "MINIMIZE MAX(ABS(c - w))"));
	shapes.push_back(A2("a minimized negated part", "c BETWEEN 0 AND 10", nullptr, "MINIMIZE -SUM(POWER(c - w, 2))"));
	shapes.push_back(A2("a maximized convex square", "c BETWEEN 0 AND 10", nullptr, "MAXIMIZE SUM(POWER(c - w, 2))"));
	return shapes;
}

TEST_CASE("A2 applies to the forms of its class", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	ExpectApplies(MakeA2SingleFacilityLocationRule, con, A2AppliesShapes());
}

TEST_CASE("A2 declines each shape that is not exactly its class", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	ExpectDeclines(MakeA2SingleFacilityLocationRule, con, A2DeclineShapes());
}

//===--------------------------------------------------------------------===//
// O1
//===--------------------------------------------------------------------===//

//! The tables of the sources below. A position declared NOT NULL is one the rule can rank.
void CreateO1Tables(Connection &con) {
	for (auto sql :
	     {"CREATE TABLE o1_left (id INTEGER, position INTEGER NOT NULL, flag BOOLEAN)",
	      "CREATE TABLE o1_right (rid INTEGER, rposition INTEGER NOT NULL)",
	      "CREATE TABLE o1_left_dec (id INTEGER, position DECIMAL(3, 2) NOT NULL)",
	      "CREATE TABLE o1_right_dec (rid INTEGER, rposition DECIMAL(4, 2) NOT NULL)",
	      "CREATE TABLE o1_right_double (rid INTEGER, rposition DOUBLE NOT NULL)",
	      "CREATE TABLE o1_left_key (id INTEGER, position INTEGER PRIMARY KEY)",
	      "CREATE TABLE o1_left_null (id INTEGER, position INTEGER, flag BOOLEAN)",
	      "CREATE TABLE o1_right_null (rid INTEGER, rposition INTEGER)",
	      "CREATE TABLE o1_left_pk (id INTEGER PRIMARY KEY, position INTEGER NOT NULL)",
	      "CREATE TABLE o1_right_pk (rid INTEGER PRIMARY KEY, rposition INTEGER NOT NULL)",
	      "CREATE TABLE o1_left_unique (id INTEGER UNIQUE NOT NULL, position INTEGER NOT NULL)",
	      "CREATE TABLE o1_left_unique_null (id INTEGER UNIQUE, position INTEGER NOT NULL)",
	      "CREATE TABLE o1_left_composite (id INTEGER NOT NULL, grp INTEGER NOT NULL, "
	      "position INTEGER NOT NULL, UNIQUE (id, grp))",
	      "CREATE TABLE o1_left_nocase (id VARCHAR COLLATE NOCASE PRIMARY KEY, position INTEGER NOT NULL)"}) {
		REQUIRE_NO_FAIL(con.Query(sql));
	}
	for (auto name : {"o1_left", "o1_left_null"}) {
		REQUIRE_NO_FAIL(con.Query(string("INSERT INTO ") + name + " VALUES (1, 1, TRUE), (2, 4, FALSE)"));
	}
	for (auto name : {"o1_right", "o1_right_null"}) {
		REQUIRE_NO_FAIL(con.Query(string("INSERT INTO ") + name + " VALUES (1, 2), (2, 6)"));
	}
	REQUIRE_NO_FAIL(con.Query("INSERT INTO o1_left_dec VALUES (1, 1.5), (2, 4.25)"));
	REQUIRE_NO_FAIL(con.Query("INSERT INTO o1_right_dec VALUES (1, 2.25), (2, 6.5)"));
	REQUIRE_NO_FAIL(con.Query("INSERT INTO o1_right_double VALUES (1, 2.5), (2, 6)"));
	REQUIRE_NO_FAIL(con.Query("INSERT INTO o1_left_key VALUES (1, 1), (2, 4)"));
}

//! Two sides of a cross product: l(id, position, flag) and r(rid, rposition).
const char *O1_SOURCE = "o1_left l CROSS JOIN o1_right r";
//! The same with a third relation between them, which neither key names.
const char *O1_THREE_SOURCE = "o1_left l CROSS JOIN (VALUES (1), (2)) m(m) CROSS JOIN o1_right r";
const char *O1_CONSTRAINTS = "per l: SUM(x) by (l) = 1 AND per r: SUM(x) by (r) = 1";
const char *O1_OBJECTIVE = "MINIMIZE SUM(ABS(l.position - r.rposition) * x)";
const char *O1_KEY_CONSTRAINTS = "per l.id: SUM(x) by (l.id) = 1 AND per r.rid: SUM(x) by (r.rid) = 1";

Shape O1(const string &branch, const string &constraints, Edit edit = nullptr, const string &objective = O1_OBJECTIVE,
         const string &declaration = "x(BOOL)", const char *source = O1_SOURCE) {
	return {branch, declaration, constraints, objective, std::move(edit), source};
}

//! The plain constraints with an objective.
Shape O1Cost(const string &branch, const string &objective, const char *source = O1_SOURCE) {
	return O1(branch, O1_CONSTRAINTS, nullptr, objective, "x(BOOL)", source);
}

duckdb::vector<Shape> O1AppliesShapes() {
	duckdb::vector<Shape> shapes;
	shapes.push_back(O1Cost("plain form: the absolute distance of one position of each side", O1_OBJECTIVE));
	shapes.push_back(O1Cost("a squared distance", "MINIMIZE SUM(POWER(l.position - r.rposition, 2) * x)"));
	// One function under each name DuckDB registers for it.
	shapes.push_back(O1Cost("a power written with **", "MINIMIZE SUM((l.position - r.rposition) ** 2 * x)"));
	shapes.push_back(O1Cost("a power written with ^", "MINIMIZE SUM((l.position - r.rposition) ^ 2 * x)"));
	shapes.push_back(O1Cost("a power written with pow", "MINIMIZE SUM(pow(l.position - r.rposition, 2) * x)"));
	shapes.push_back(O1Cost("an absolute value written with @", "MINIMIZE SUM((@(l.position - r.rposition)) * x)"));
	shapes.push_back(O1Cost("the right position first", "MINIMIZE SUM(ABS(r.rposition - l.position) * x)"));
	shapes.push_back(O1("the right key first", "per r: SUM(x) by (r) = 1 AND per l: SUM(x) by (l) = 1"));
	shapes.push_back(O1Cost("a factor before the cost", "MINIMIZE SUM(3 * ABS(l.position - r.rposition) * x)"));
	shapes.push_back(O1Cost("a factor after the cost", "MINIMIZE SUM(ABS(l.position - r.rposition) * 3 * x)"));
	shapes.push_back(O1Cost("a factor on the sum", "MINIMIZE 3 * SUM(ABS(l.position - r.rposition) * x)"));
	shapes.push_back(O1Cost("a divisor on the sum", "MINIMIZE SUM(ABS(l.position - r.rposition) * x) / 4"));
	shapes.push_back(O1Cost("a zero factor", "MINIMIZE 0 * SUM(ABS(l.position - r.rposition) * x)"));
	shapes.push_back(O1Cost("a product maximized", "MAXIMIZE SUM(l.position * r.rposition * x)"));
	shapes.push_back(O1Cost("a product minimized", "MINIMIZE SUM(l.position * r.rposition * x)"));
	shapes.push_back(O1Cost("a product of the right position first", "MAXIMIZE SUM(r.rposition * l.position * x)"));
	shapes.push_back(O1Cost("a negated product", "MAXIMIZE SUM(-l.position * r.rposition * x)"));
	shapes.push_back(O1Cost("a negated sum of products", "MINIMIZE -SUM(l.position * r.rposition * x)"));
	shapes.push_back(O1Cost("a factor inside a product", "MINIMIZE SUM(l.position * 2 * r.rposition * x)"));
	shapes.push_back(O1Cost("a distance of DECIMAL and DOUBLE positions", O1_OBJECTIVE,
	                        "o1_left_dec l CROSS JOIN o1_right_double r"));
	shapes.push_back(O1Cost("a square of DECIMAL positions of two widths",
	                        "MINIMIZE SUM(POWER(l.position - r.rposition, 2) * x)",
	                        "o1_left_dec l CROSS JOIN o1_right_dec r"));
	shapes.push_back(O1Cost("a product of DECIMAL positions of two widths",
	                        "MAXIMIZE SUM(l.position * r.rposition * x)", "o1_left_dec l CROSS JOIN o1_right_dec r"));
	shapes.push_back(
	    O1Cost("a position cast to a common type", "MINIMIZE SUM(ABS(l.position::DOUBLE - r.rposition) * x)"));
	shapes.push_back(O1Cost("a key that is part of its side", O1_OBJECTIVE, O1_THREE_SOURCE));
	shapes.push_back(O1Cost("a filter on one side", O1_OBJECTIVE, "o1_left l CROSS JOIN o1_right r WHERE l.flag"));
	shapes.push_back(O1Cost("a position that is a primary key", O1_OBJECTIVE, "o1_left_key l CROSS JOIN o1_right r"));
	// A column key of a table: the key determines the side's position.
	shapes.push_back(O1("a column key that is a primary key", O1_KEY_CONSTRAINTS, nullptr, O1_OBJECTIVE, "x(BOOL)",
	                    "o1_left_pk l CROSS JOIN o1_right_pk r"));
	shapes.push_back(O1("a column key that is UNIQUE and NOT NULL", O1_KEY_CONSTRAINTS, nullptr, O1_OBJECTIVE,
	                    "x(BOOL)", "o1_left_unique l CROSS JOIN o1_right_pk r"));
	shapes.push_back(O1("a composite key written in full",
	                    "per l.id, l.grp: SUM(x) by (l.id, l.grp) = 1 AND per r.rid: SUM(x) by (r.rid) = 1", nullptr,
	                    O1_OBJECTIVE, "x(BOOL)", "o1_left_composite l CROSS JOIN o1_right_pk r"));
	shapes.push_back(O1("a column key that is the position",
	                    "per l.position: SUM(x) by (l.position) = 1 AND per r: SUM(x) by (r) = 1", nullptr,
	                    O1_OBJECTIVE, "x(BOOL)", "o1_left_key l CROSS JOIN o1_right r"));
	shapes.push_back(O1("a column key beside a relation key",
	                    "per l.id: SUM(x) by (l.id) = 1 AND per r: SUM(x) by (r) = 1", nullptr, O1_OBJECTIVE, "x(BOOL)",
	                    "o1_left_pk l CROSS JOIN o1_right r"));
	shapes.push_back(O1("a column key of the position's table beside another table", O1_KEY_CONSTRAINTS, nullptr,
	                    O1_OBJECTIVE, "x(BOOL)", "o1_left_pk l CROSS JOIN o1_left_unique m CROSS JOIN o1_right_pk r"));
	// A projection's output NULL only from a NOT NULL column holds no NULL (DirectSourceFacts::not_null).
	shapes.push_back(O1Cost("a position that a projection computes", O1_OBJECTIVE,
	                        "(SELECT id, position + 0 AS position, flag FROM o1_left) l CROSS JOIN o1_right r"));
	return shapes;
}

duckdb::vector<Shape> O1DeclineShapes() {
	duckdb::vector<Shape> shapes;
	// CheckCondition: the source, the decision and the constraint count.
	shapes.push_back(
	    O1Cost("a source that is a join", O1_OBJECTIVE, "o1_left l, o1_right r WHERE l.position < r.rposition"));
	shapes.push_back(O1("two decisions", O1_CONSTRAINTS, nullptr, O1_OBJECTIVE, "x(BOOL), y(BOOL)"));
	shapes.push_back(O1("a REAL decision", O1_CONSTRAINTS, nullptr, O1_OBJECTIVE, "x(REAL)"));
	shapes.push_back(O1("a query-wide decision", O1_CONSTRAINTS, [](LogicalDecide &decide, ClientContext &context) {
		decide.bound.variable_scopes[0].scope = DecideVarScope::GLOBAL;
	}));
	shapes.push_back(O1("a keyed scope", O1_CONSTRAINTS, [](LogicalDecide &decide, ClientContext &context) {
		decide.bound.keyed_scopes.emplace_back();
	}));
	shapes.push_back(O1("one constraint", "per l: SUM(x) by (l) = 1"));
	shapes.push_back(O1("a third constraint", string(O1_CONSTRAINTS) + " AND x <= 1"));
	// ProveClause.
	shapes.push_back(O1("a clause without a per", "SUM(x) = 1 AND per r: SUM(x) by (r) = 1"));
	shapes.push_back(O1("a clause per the empty key", "per (): SUM(x) by () = 1 AND per r: SUM(x) by (r) = 1"));
	shapes.push_back(O1("a clause that is not an equality", "per l: SUM(x) by (l) <= 1 AND per r: SUM(x) by (r) = 1"));
	shapes.push_back(
	    O1("a clause that sums to another count", "per l: SUM(x) by (l) = 2 AND per r: SUM(x) by (r) = 1"));
	shapes.push_back(O1("a clause that sums to a column", "per l: SUM(x) by (l) = l.id AND per r: SUM(x) by (r) = 1"));
	shapes.push_back(O1("a scaled sum", "per l: 2 * SUM(x) by (l) = 1 AND per r: SUM(x) by (r) = 1"));
	shapes.push_back(O1("a sum under a WHEN", "per l: SUM(when l.flag: x) by (l) = 1 AND per r: SUM(x) by (r) = 1"));
	shapes.push_back(O1("a clause under a WHEN", "when l.flag per l: SUM(x) by (l) = 1 AND per r: SUM(x) by (r) = 1"));
	shapes.push_back(O1("a sum that is not by its key", "per l: SUM(x) by (r) = 1 AND per r: SUM(x) by (r) = 1"));
	shapes.push_back(O1("a coefficient other than one", "per l: SUM(2 * x) by (l) = 1 AND per r: SUM(x) by (r) = 1"));
	shapes.push_back(O1("a negative term", O1_CONSTRAINTS, [](LogicalDecide &decide, ClientContext &context) {
		auto &body = LeftReducer(decide).children[0];
		body = Negated(context, std::move(body));
	}));
	shapes.push_back(O1("a constant beside the decision", "per l: SUM(x + 1) by (l) = 1 AND per r: SUM(x) by (r) = 1"));
	shapes.push_back(O1("a square of the decision", "per l: SUM(x * x) by (l) = 1 AND per r: SUM(x) by (r) = 1"));
	shapes.push_back(O1("a column key", "per l.id: SUM(x) by (l.id) = 1 AND per r.rid: SUM(x) by (r.rid) = 1"));
	shapes.push_back(
	    O1("a key element that is not a column", O1_CONSTRAINTS,
	       [](LogicalDecide &decide, ClientContext &context) { SetKeyElement(ByElement(decide), True()); }));
	shapes.push_back(O1("a key of both sides", "per l, r: SUM(x) by (l, r) = 1 AND per r: SUM(x) by (r) = 1"));
	shapes.push_back(O1("both keys of one side", "per l: SUM(x) by (l) = 1 AND per l: SUM(x) by (l) = 1"));
	// ProveCost.
	shapes.push_back(O1Cost("no objective", ""));
	shapes.push_back(O1Cost("two parts", "MINIMIZE SUM(ABS(l.position - r.rposition) * x) + SUM(x)"));
	shapes.push_back(O1Cost("an objective WHEN", "MINIMIZE when l.flag: SUM(ABS(l.position - r.rposition) * x)"));
	shapes.push_back(O1Cost("an average", "MINIMIZE AVG(ABS(l.position - r.rposition) * x)"));
	shapes.push_back(O1Cost("a part WHEN", "MINIMIZE SUM(when l.flag: ABS(l.position - r.rposition) * x)"));
	shapes.push_back(O1Cost("two terms", "MINIMIZE SUM(ABS(l.position - r.rposition) * x + 2 * x)"));
	shapes.push_back(O1Cost("a term of degree two", "MINIMIZE SUM(ABS(l.position - r.rposition) * x * x)"));
	shapes.push_back(O1Cost("a cost fixed only within the query",
	                        "MINIMIZE SUM(ABS(l.position - r.rposition) * txid_current() * x)"));
	shapes.push_back(O1Cost("a constant cost", "MINIMIZE SUM(5 * x)"));
	shapes.push_back(O1Cost("three columns", "MINIMIZE SUM(l.position * r.rposition * l.id * x)"));
	shapes.push_back(O1Cost("one column", "MINIMIZE SUM(l.position * x)"));
	shapes.push_back(O1Cost("a product of a column and a sum", "MAXIMIZE SUM(l.position * (r.rposition + 1) * x)"));
	shapes.push_back(O1Cost("an absolute value of a column", "MINIMIZE SUM(ABS(l.position) * x)"));
	shapes.push_back(O1Cost("an absolute value of a sum", "MINIMIZE SUM(ABS(l.position + r.rposition) * x)"));
	shapes.push_back(
	    O1Cost("a difference of a column and a sum", "MINIMIZE SUM(ABS(l.position - (r.rposition + 1)) * x)"));
	shapes.push_back(
	    O1Cost("a difference of a sum and a column", "MINIMIZE SUM(ABS((l.position + 1) - r.rposition) * x)"));
	shapes.push_back(O1Cost("a cube", "MINIMIZE SUM(POWER(l.position - r.rposition, 3) * x)"));
	shapes.push_back(O1Cost("a square of a sum", "MINIMIZE SUM(POWER(l.position + r.rposition, 2) * x)"));
	shapes.push_back(O1Cost("a distance rounded", "MINIMIZE SUM(ROUND(ABS(l.position - r.rposition)) * x)"));
	shapes.push_back(O1Cost("a distance cast to a whole number",
	                        "MINIMIZE SUM(ABS(l.position - r.rposition)::INTEGER * x)",
	                        "o1_left_dec l CROSS JOIN o1_right_dec r"));
	shapes.push_back(
	    O1Cost("a distance cast that may fail", "MINIMIZE SUM(TRY_CAST(ABS(l.position - r.rposition) AS DOUBLE) * x)"));
	shapes.push_back(O1Cost("positions of one side", "MINIMIZE SUM(ABS(l.position - l.id) * x)"));
	shapes.push_back(
	    O1Cost("a position that is not a key column", "MINIMIZE SUM(ABS(m.m - r.rposition) * x)", O1_THREE_SOURCE));
	shapes.push_back(O1Cost("a left position that may be NULL", O1_OBJECTIVE, "o1_left_null l CROSS JOIN o1_right r"));
	shapes.push_back(O1Cost("a right position that may be NULL", O1_OBJECTIVE, "o1_left l CROSS JOIN o1_right_null r"));
	shapes.push_back(O1Cost("a position that a projection may make NULL", O1_OBJECTIVE,
	                        "(SELECT id, CASE WHEN flag THEN position END AS position, flag FROM o1_left) l "
	                        "CROSS JOIN o1_right r"));
	shapes.push_back(O1Cost("a distance maximized", "MAXIMIZE SUM(ABS(l.position - r.rposition) * x)"));
	shapes.push_back(O1Cost("a negated distance", "MINIMIZE -SUM(ABS(l.position - r.rposition) * x)"));
	shapes.push_back(O1Cost("a negated distance term", "MINIMIZE SUM(-ABS(l.position - r.rposition) * x)"));
	// A column key that does not determine the side's position.
	shapes.push_back(O1("a column key that is UNIQUE and may be NULL", O1_KEY_CONSTRAINTS, nullptr, O1_OBJECTIVE,
	                    "x(BOOL)", "o1_left_unique_null l CROSS JOIN o1_right_pk r"));
	shapes.push_back(O1("one column of a composite key", O1_KEY_CONSTRAINTS, nullptr, O1_OBJECTIVE, "x(BOOL)",
	                    "o1_left_composite l CROSS JOIN o1_right_pk r"));
	shapes.push_back(O1("a key that holds the position and a column that may be NULL",
	                    "per l.id, l.position: SUM(x) by (l.id, l.position) = 1 AND per r.rid: SUM(x) by (r.rid) = 1",
	                    nullptr, O1_OBJECTIVE, "x(BOOL)", "o1_left_unique_null l CROSS JOIN o1_right_pk r"));
	// DuckDB's unique index ignores a collation, which the grouping applies, so two rows of the table can share a
	// class.
	shapes.push_back(O1("a key element that is a collated column, not a bare column", O1_KEY_CONSTRAINTS, nullptr,
	                    O1_OBJECTIVE, "x(BOOL)", "o1_left_nocase l CROSS JOIN o1_right_pk r"));
	shapes.push_back(O1("a key of another table than the position's",
	                    "per m.id: SUM(x) by (m.id) = 1 AND per r.rid: SUM(x) by (r.rid) = 1", nullptr, O1_OBJECTIVE,
	                    "x(BOOL)", "o1_left_pk l CROSS JOIN o1_left_unique m CROSS JOIN o1_right_pk r"));
	return shapes;
}

TEST_CASE("O1 applies to the forms of its class", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	CreateO1Tables(con);
	ExpectApplies(MakeO1MongeAssignmentRule, con, O1AppliesShapes());
}

TEST_CASE("O1 declines each shape that is not exactly its class", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	CreateO1Tables(con);
	ExpectDeclines(MakeO1MongeAssignmentRule, con, O1DeclineShapes());
}

//===--------------------------------------------------------------------===//
// O2
//===--------------------------------------------------------------------===//

//! The tables of the sources below. A mass declared NOT NULL is one the rule can lay on the mass line.
void CreateO2Tables(Connection &con) {
	for (auto sql :
	     {"CREATE TABLE o2_left (id INTEGER, position DOUBLE NOT NULL, supply DOUBLE NOT NULL)",
	      "CREATE TABLE o2_right (rid INTEGER, rposition DOUBLE NOT NULL, demand DOUBLE NOT NULL)",
	      "CREATE TABLE o2_left_int (id INTEGER, position INTEGER NOT NULL, supply INTEGER NOT NULL)",
	      "CREATE TABLE o2_left_null (id INTEGER, position DOUBLE NOT NULL, supply DOUBLE)",
	      "CREATE TABLE o2_left_pk (id INTEGER PRIMARY KEY, position DOUBLE NOT NULL, supply DOUBLE NOT NULL)",
	      "CREATE TABLE o2_middle (m DOUBLE NOT NULL)"}) {
		REQUIRE_NO_FAIL(con.Query(sql));
	}
	for (auto name : {"o2_left", "o2_left_int", "o2_left_null", "o2_left_pk"}) {
		REQUIRE_NO_FAIL(con.Query(string("INSERT INTO ") + name + " VALUES (1, 1, 3), (2, 4, 2)"));
	}
	REQUIRE_NO_FAIL(con.Query("INSERT INTO o2_right VALUES (1, 2, 4), (2, 6, 1)"));
	REQUIRE_NO_FAIL(con.Query("INSERT INTO o2_middle VALUES (1)"));
}

//! Two sides of a cross product: l(id, position, supply) and r(rid, rposition, demand).
const char *O2_SOURCE = "o2_left l CROSS JOIN o2_right r";
//! The same with a third relation on the left side, which the left side's relation key does not name.
const char *O2_MIDDLE_SOURCE = "o2_left l CROSS JOIN o2_middle m CROSS JOIN o2_right r";
const char *O2_CONSTRAINTS = "per l: SUM(x) by (l) = l.supply AND per r: SUM(x) by (r) = r.demand";
const char *O2_OBJECTIVE = "MINIMIZE SUM(ABS(l.position - r.rposition) * x)";

Shape O2(const string &branch, const string &constraints, const string &objective = O2_OBJECTIVE,
         const string &declaration = "x(REAL)", const char *source = O2_SOURCE) {
	return {branch, declaration, constraints, objective, nullptr, source};
}

//! The plain constraints with an objective.
Shape O2Cost(const string &branch, const string &objective, const char *source = O2_SOURCE) {
	return O2(branch, O2_CONSTRAINTS, objective, "x(REAL)", source);
}

duckdb::vector<Shape> O2AppliesShapes() {
	duckdb::vector<Shape> shapes;
	shapes.push_back(O2Cost("plain form: the absolute distance of one position of each side", O2_OBJECTIVE));
	shapes.push_back(O2Cost("a squared distance", "MINIMIZE SUM(POWER(l.position - r.rposition, 2) * x)"));
	shapes.push_back(O2Cost("the right position first", "MINIMIZE SUM(ABS(r.rposition - l.position) * x)"));
	shapes.push_back(O2Cost("a factor on the sum", "MINIMIZE 3 * SUM(ABS(l.position - r.rposition) * x)"));
	shapes.push_back(O2Cost("a zero factor", "MINIMIZE 0 * SUM(ABS(l.position - r.rposition) * x)"));
	// A column key that holds the mass column keeps the mass a column of the source.
	shapes.push_back(O2("a column key that holds the mass column",
	                    "per l.position, l.supply: SUM(x) by (l.position, l.supply) = l.supply AND per r: SUM(x) by "
	                    "(r) = r.demand"));
	shapes.push_back(O2("the right key first", "per r: SUM(x) by (r) = r.demand AND per l: SUM(x) by (l) = l.supply"));
	shapes.push_back(O2Cost("whole-number masses and positions", O2_OBJECTIVE, "o2_left_int l CROSS JOIN o2_right r"));
	shapes.push_back(O2Cost("a filter on one side", O2_OBJECTIVE, "o2_left l CROSS JOIN o2_right r WHERE l.id > 0"));
	shapes.push_back(O2("a key that holds the relation of the mass",
	                    "per l, m: SUM(x) by (l, m) = m.m AND per r: SUM(x) by (r) = r.demand", O2_OBJECTIVE, "x(REAL)",
	                    O2_MIDDLE_SOURCE));
	return shapes;
}

duckdb::vector<Shape> O2DeclineShapes() {
	duckdb::vector<Shape> shapes;
	// DirectIsOneRowDecision.
	shapes.push_back(O2("a BOOL decision", O2_CONSTRAINTS, O2_OBJECTIVE, "x(BOOL)"));
	shapes.push_back(O2("an INT decision", O2_CONSTRAINTS, O2_OBJECTIVE, "x(INT)"));
	shapes.push_back(O2("two decisions", O2_CONSTRAINTS, O2_OBJECTIVE, "x(REAL), y(REAL)"));
	// DirectReadPairs, which O1 shares.
	shapes.push_back(
	    O2Cost("a source that is a join", O2_OBJECTIVE, "o2_left l, o2_right r WHERE l.position < r.rposition"));
	shapes.push_back(O2("a third constraint", string(O2_CONSTRAINTS) + " AND x <= 3"));
	shapes.push_back(
	    O2("a clause that is not an equality", "per l: SUM(x) by (l) <= l.supply AND per r: SUM(x) by (r) = r.demand"));
	// A distance minimized.
	shapes.push_back(O2Cost("a product cost", "MINIMIZE SUM(l.position * r.rposition * x)"));
	shapes.push_back(O2Cost("a distance maximized", "MAXIMIZE SUM(ABS(l.position - r.rposition) * x)"));
	shapes.push_back(O2Cost("a negated distance", "MINIMIZE -SUM(ABS(l.position - r.rposition) * x)"));
	// ReadMass.
	shapes.push_back(
	    O2("a mass that is not a column", "per l: SUM(x) by (l) = l.supply + 1 AND per r: SUM(x) by (r) = r.demand"));
	shapes.push_back(O2("a constant mass", "per l: SUM(x) by (l) = 2 AND per r: SUM(x) by (r) = r.demand"));
	shapes.push_back(O2("a right mass that is not a column",
	                    "per l: SUM(x) by (l) = l.supply AND per r: SUM(x) by (r) = r.demand + 1"));
	shapes.push_back(
	    O2("a mass of the other side", "per l: SUM(x) by (l) = r.demand AND per r: SUM(x) by (r) = r.demand"));
	shapes.push_back(
	    O2("a mass that may be NULL", O2_CONSTRAINTS, O2_OBJECTIVE, "x(REAL)", "o2_left_null l CROSS JOIN o2_right r"));
	shapes.push_back(O2("a mass the key does not determine",
	                    "per l: SUM(x) by (l) = m.m AND per r: SUM(x) by (r) = r.demand", O2_OBJECTIVE, "x(REAL)",
	                    O2_MIDDLE_SOURCE));
	// A column key reads the mass from a table of its class's values, which is no column of the source.
	shapes.push_back(O2("a column key without the mass column",
	                    "per l.id: SUM(x) by (l.id) = l.supply AND per r: SUM(x) by (r) = r.demand", O2_OBJECTIVE,
	                    "x(REAL)", "o2_left_pk l CROSS JOIN o2_right r"));
	return shapes;
}

TEST_CASE("O2 applies to the forms of its class", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	CreateO2Tables(con);
	ExpectApplies(MakeO2MongeTransportationRule, con, O2AppliesShapes());
}

TEST_CASE("O2 declines each shape that is not exactly its class", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	CreateO2Tables(con);
	ExpectDeclines(MakeO2MongeTransportationRule, con, O2DeclineShapes());
}

//===--------------------------------------------------------------------===//
// S3
//===--------------------------------------------------------------------===//

const char *S3_BUDGET = "SUM(w*x) <= 9";
const char *S3_OBJECTIVE = "MAXIMIZE SUM(x)";

Shape S3(const string &branch, const string &constraints = S3_BUDGET, Edit edit = nullptr,
         const string &objective = S3_OBJECTIVE, const string &declaration = "x(BOOL)") {
	return {branch, declaration, constraints, objective, std::move(edit)};
}

duckdb::vector<Shape> S3AppliesShapes() {
	duckdb::vector<Shape> shapes;
	shapes.push_back(S3("plain form: the worked example, a budget on a column weight and a count to maximize"));
	shapes.push_back(S3("a budget per a column", "SUM(w*x) by (flag) <= 9"));
	shapes.push_back(S3("a budget limit read from a column", "SUM(w*x) <= cap"));
	shapes.push_back(S3("a budget limit per a group, read from a reducer of the group",
	                    "SUM(w*x) by (flag) <= 2 * COUNT(*) by (flag)"));
	shapes.push_back(S3("a count scaled by a factor", S3_BUDGET, nullptr, "MAXIMIZE 2 * SUM(x)"));
	shapes.push_back(S3("a constant weight of 2", "SUM(2*x) <= 9"));
	shapes.push_back(S3("a minimum budget with a minimized count", "SUM(w*x) >= 9", nullptr, "MINIMIZE SUM(x)"));
	shapes.push_back(
	    S3("a minimum budget with a maximized negated count", "SUM(w*x) >= 9", nullptr, "MAXIMIZE -SUM(x)"));
	shapes.push_back(S3("a minimum budget with a limit read from a column and a reducer",
	                    "SUM(w*x) by (flag) >= cap + 0.5 * SUM(cap) by (flag)", nullptr, "MINIMIZE 3 * SUM(x)"));
	shapes.push_back(S3("a minimum budget with fixed rows and the same WHEN on the objective",
	                    "when flag: SUM(w*x) >= 9 AND x <= f", nullptr, "MINIMIZE when flag: SUM(x)"));
	shapes.push_back(S3("a per-row bound beside the budget", "SUM(w*x) <= 9 AND x <= flag"));
	shapes.push_back(S3("a row fixed to 1 under a WHEN", "SUM(w*x) <= 9 AND when flag: x = 1"));
	shapes.push_back(S3("a row fixed to 0 by a constant", "SUM(w*x) <= 9 AND x <= 0"));
	shapes.push_back(S3("a bound read from a column", "SUM(w*x) <= 9 AND x <= f"));
	shapes.push_back(S3("a bound that may raise", "SUM(w*x) <= 9 AND x <= CAST(cap AS TINYINT) - 1"));
	shapes.push_back(
	    S3("a coefficient of a fixed row that may raise", "SUM(w*x) <= 9 AND CAST(cap AS TINYINT) * x <= 1"));
	shapes.push_back(S3("fixed rows beside a budget WHEN and the same objective WHEN",
	                    "when name <> 'b': SUM(w*x) <= 9 AND when flag: x = 1", nullptr,
	                    "MAXIMIZE when name <> 'b': SUM(x)"));
	shapes.push_back(S3("a budget under a WHEN", "when flag: SUM(w*x) <= 9"));
	shapes.push_back(S3("a budget with an aggregate WHEN", "SUM(when flag: w*x) <= 9"));
	shapes.push_back(S3("a budget WHEN and the same objective WHEN", "when flag: SUM(w*x) <= 9", nullptr,
	                    "MAXIMIZE when flag: SUM(x)"));
	shapes.push_back(S3("a budget aggregate WHEN and the same objective part WHEN", "SUM(when flag: w*x) <= 9", nullptr,
	                    "MAXIMIZE SUM(when flag: x)"));
	shapes.push_back(S3("a weight that may raise", "SUM(CAST(cap AS TINYINT) * x) <= 9"));
	// A sum that skips a row guards every term of its body, so a constant term of 1 beside a column term is not a
	// constant either; an edit drops the skip.
	shapes.push_back(S3("a constant weight of 1 beside a column weight", "SUM(x + w*x) <= 9",
	                    [](LogicalDecide &decide, ClientContext &context) { LeftReducer(decide).filter = nullptr; }));
	return shapes;
}

duckdb::vector<Shape> S3DeclineShapes() {
	duckdb::vector<Shape> shapes;
	// ProveDecision: each condition of the decision.
	shapes.push_back(
	    S3("a second decision", "SUM(w*x + w*y) <= 9", nullptr, "MAXIMIZE SUM(x + y)", "x(BOOL), y(BOOL)"));
	shapes.push_back(S3("a REAL decision", S3_BUDGET, nullptr, S3_OBJECTIVE, "x(REAL)"));
	shapes.push_back(S3("a query-wide decision", S3_BUDGET, [](LogicalDecide &decide, ClientContext &context) {
		decide.bound.variable_scopes[0].scope = DecideVarScope::GLOBAL;
	}));
	shapes.push_back(S3("a keyed scope", S3_BUDGET, [](LogicalDecide &decide, ClientContext &context) {
		decide.bound.keyed_scopes.emplace_back();
	}));
	// ProveConstraints: one budget, compared with `<=`, beside the per-row clauses that fix items.
	shapes.push_back(S3("a second budget", "SUM(w*x) <= 9 AND SUM(cap*x) <= 9"));
	shapes.push_back(S3("no budget, a fixed value alone", "x = 1"));
	shapes.push_back(S3("a fixed value no BOOL meets", "SUM(w*x) <= 9 AND x >= 2"));
	shapes.back().refused = true;
	shapes.push_back(S3("a fixed value fixed only within the query", "SUM(w*x) <= 9 AND x <= txid_current()"));
	shapes.push_back(S3("a strict budget", "SUM(cap*x) < 9"));
	shapes.push_back(S3("a maximized count under a minimum budget", "SUM(w*x) >= 9"));
	shapes.push_back(S3("a budget that is an exact fill", "SUM(w*x) = 9"));
	// ProveScope: it proves the constraint is a plain aggregate SUM, as a per-row bound is not.
	shapes.push_back(S3("a scaled budget", "2 * SUM(w*x) <= 18"));
	shapes.push_back(S3("a budget WHEN that reads more than the source", "when txid_current() >= 0: SUM(w*x) <= 9"));
	shapes.push_back(S3("a budget per class of a column", "per flag: SUM(w*x) <= 9"));
	// ProveBudget: the body, the weights and the limit.
	shapes.push_back(S3("a budget with a constant term", "SUM(w*x + 1) <= 9"));
	shapes.push_back(S3("a weight fixed only within the query", "SUM(txid_current()*x) <= 9"));
	shapes.push_back(S3("a weight that is infinite", "SUM('inf'::DOUBLE * x) <= 9"));
	shapes.push_back(S3("a count of weight 1", "SUM(x) <= 9"));
	shapes.push_back(S3("a count of weight -1", "SUM(-x) <= 9"));
	shapes.push_back(S3("constant weights that add up to 1", "SUM(3*x - 2*x) <= 9"));
	shapes.push_back(S3("a budget limit of 1e20", "SUM(w*x) <= 1e20"));
	shapes.push_back(S3("a budget limit fixed only within the query", "SUM(w*x) <= SUM(cap) * txid_current()"));
	// ProveObjective.
	shapes.push_back(S3("no objective", S3_BUDGET, nullptr, ""));
	shapes.push_back(S3("a minimized count", S3_BUDGET, nullptr, "MINIMIZE SUM(x)"));
	shapes.push_back(S3("an objective whose coefficient is zero", S3_BUDGET, nullptr, "MAXIMIZE SUM(0*x)"));
	shapes.push_back(
	    S3("an objective whose parts net to a minimization", S3_BUDGET, nullptr, "MAXIMIZE SUM(5*x) - 3 * SUM(2*x)"));
	shapes.push_back(S3("an objective whose terms net to a minimization", S3_BUDGET, nullptr, "MAXIMIZE SUM(x - 2*x)"));
	shapes.push_back(S3("an objective past a DOUBLE", S3_BUDGET, nullptr, "MAXIMIZE SUM(1e308*x + 1e308*x)"));
	shapes.push_back(S3("an objective with a constant term in the sum", S3_BUDGET, nullptr, "MAXIMIZE SUM(x + 1)"));
	shapes.push_back(S3("an objective coefficient fixed only within the query", S3_BUDGET, nullptr,
	                    "MAXIMIZE SUM(x + txid_current()*x)"));
	shapes.push_back(S3("an objective WHEN that reads more than the source", S3_BUDGET, nullptr,
	                    "MAXIMIZE when txid_current() >= 0: SUM(x)"));
	shapes.push_back(S3("an objective WHEN", S3_BUDGET, nullptr, "MAXIMIZE when flag: SUM(x)"));
	shapes.push_back(S3("an objective part WHEN", S3_BUDGET, nullptr, "MAXIMIZE SUM(when flag: x)"));
	shapes.push_back(S3("an objective WHEN that is not the budget's", "when flag: SUM(w*x) <= 9", nullptr,
	                    "MAXIMIZE when cap > 0: SUM(x)"));
	shapes.push_back(S3("an objective part WHEN beside a part without one", "when flag: SUM(w*x) <= 9", nullptr,
	                    "MAXIMIZE SUM(when flag: x) + SUM(x)"));
	shapes.push_back(S3("an objective coefficient read from the data", S3_BUDGET, nullptr, "MAXIMIZE SUM(w*x)"));
	return shapes;
}

TEST_CASE("S3 applies to the forms of its class", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	ExpectApplies(MakeS3MaxCardinalityKnapsackRule, con, S3AppliesShapes());
}

TEST_CASE("S3 declines each shape that is not exactly its class", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	ExpectDeclines(MakeS3MaxCardinalityKnapsackRule, con, S3DeclineShapes());
}

//===--------------------------------------------------------------------===//
// S4
//===--------------------------------------------------------------------===//

const char *S4_CONSTRAINTS = "SUM(x) = 2 AND SUM(w*x) <= 9";
const char *S4_OBJECTIVE = "MAXIMIZE MAX(cap*x)";

Shape S4(const string &branch, const string &constraints = S4_CONSTRAINTS, const string &objective = S4_OBJECTIVE) {
	return {branch, "x(BOOL)", constraints, objective, nullptr};
}

duckdb::vector<Shape> S4AppliesShapes() {
	duckdb::vector<Shape> shapes;
	shapes.push_back(S4("plain form: a count of 2, a budget on a column weight and a MAX to maximize"));
	shapes.push_back(S4("a count and a budget per a column", "SUM(x) by (flag) = 2 AND SUM(w*x) by (flag) <= 9"));
	shapes.push_back(S4("a budget limit read from a column", "SUM(x) = 2 AND SUM(w*x) <= cap"));
	shapes.push_back(S4("a negated count, the budget first", "SUM(w*x) <= 9 AND SUM(-x) = -2"));
	shapes.push_back(S4("a count of 0", "SUM(x) = 0 AND SUM(w*x) <= 9"));
	shapes.push_back(S4("a count no number of rows meets", "SUM(x) = 1.5 AND SUM(w*x) <= 9"));
	shapes.push_back(S4("a constant weight", "SUM(x) = 2 AND SUM(2*x) <= 9"));
	shapes.push_back(S4("a MAX under a WHEN", S4_CONSTRAINTS, "MAXIMIZE MAX(when flag: cap*x)"));
	shapes.push_back(S4("a MAX of two terms beside a constant", S4_CONSTRAINTS, "MAXIMIZE MAX(cap*x + w*x) + 5"));
	return shapes;
}

duckdb::vector<Shape> S4DeclineShapes() {
	duckdb::vector<Shape> shapes;
	// SplitClauses: one count and one budget, each a plain SUM.
	shapes.push_back(S4("a count alone", "SUM(x) = 2"));
	shapes.push_back(S4("a third clause", "SUM(x) = 2 AND SUM(w*x) <= 9 AND SUM(cap*x) <= 9"));
	shapes.push_back(S4("a row fixed to 1 beside the count", "SUM(x) = 2 AND x <= flag"));
	shapes.push_back(S4("a scaled count", "2 * SUM(x) = 4 AND SUM(w*x) <= 9"));
	shapes.push_back(S4("two counts", "SUM(x) = 2 AND SUM(-x) >= -3"));
	shapes.push_back(S4("two budgets", "SUM(w*x) <= 9 AND SUM(cap*x) <= 9"));
	// ProveScope: no `when`, no `per`, the same groups.
	shapes.push_back(S4("a count and a budget under a WHEN", "when flag: SUM(x) = 1 AND when flag: SUM(w*x) <= 9"));
	shapes.push_back(
	    S4("a count and a budget per class of a column", "per flag: SUM(x) = 1 AND per flag: SUM(w*x) <= 9"));
	shapes.push_back(S4("a count per group and one budget", "SUM(x) by (flag) = 1 AND SUM(w*x) <= 9"));
	// ProveCount: `SUM(x) = k` with a constant k a DOUBLE counts exactly.
	shapes.push_back(S4("a count at most k", "SUM(x) <= 2 AND SUM(w*x) <= 9"));
	shapes.push_back(S4("a count read from a column", "SUM(x) = cap AND SUM(w*x) <= 9"));
	shapes.push_back(S4("a count past 2^53", "SUM(x) = 1e17 AND SUM(w*x) <= 9"));
	// ProveBudget: `<=`, linear terms, finite constant weights, a limit the reader reads.
	shapes.push_back(S4("a minimum budget", "SUM(x) = 2 AND SUM(w*x) >= 9"));
	shapes.push_back(S4("a budget with a constant term", "SUM(x) = 2 AND SUM(w*x + 1) <= 9"));
	shapes.push_back(S4("a weight that is infinite", "SUM(x) = 2 AND SUM('inf'::DOUBLE * x) <= 9"));
	shapes.push_back(S4("a weight fixed only within the query", "SUM(x) = 2 AND SUM(txid_current()*x) <= 9"));
	shapes.push_back(S4("a budget limit of 1e20", "SUM(x) = 2 AND SUM(w*x) <= 1e20"));
	// ProveObjective: one plain MAX of linear terms, maximized, with no factor.
	shapes.push_back(S4("no objective", S4_CONSTRAINTS, ""));
	shapes.push_back(S4("two MAX parts", S4_CONSTRAINTS, "MAXIMIZE MAX(cap*x) + MAX(w*x)"));
	shapes.push_back(S4("a summed objective", S4_CONSTRAINTS, "MAXIMIZE SUM(cap*x)"));
	shapes.push_back(S4("a maximized MIN", S4_CONSTRAINTS, "MAXIMIZE MIN(cap*x)"));
	shapes.push_back(S4("a MAX per class of a column", S4_CONSTRAINTS, "MAXIMIZE MAX(per flag: cap*x)"));
	shapes.push_back(S4("a MAX with a term free of x", S4_CONSTRAINTS, "MAXIMIZE MAX(cap*x + w)"));
	shapes.push_back(S4("a reward fixed only within the query", S4_CONSTRAINTS, "MAXIMIZE MAX(txid_current()*x)"));
	shapes.push_back(S4("a MAX WHEN that reads more than the source", S4_CONSTRAINTS,
	                    "MAXIMIZE MAX(when txid_current() >= 0: cap*x)"));
	shapes.push_back(S4("a minimized MAX", S4_CONSTRAINTS, "MINIMIZE MAX(cap*x)"));
	shapes.push_back(S4("a MAX with a constant factor", S4_CONSTRAINTS, "MAXIMIZE 2 * MAX(cap*x)"));
	return shapes;
}

TEST_CASE("S4 applies to the forms of its class", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	ExpectApplies(MakeS4BottleneckKnapsackRule, con, S4AppliesShapes());
}

TEST_CASE("S4 declines each shape that is not exactly its class", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	ExpectDeclines(MakeS4BottleneckKnapsackRule, con, S4DeclineShapes());
}

//===--------------------------------------------------------------------===//
// S2
//===--------------------------------------------------------------------===//

const char *S2_OBJECTIVE = "MAXIMIZE SUM(w*x)";
//! Two scopes that nest: names inside flags, and the whole query beside them.
const char *S2_CHAIN = "SUM(x) by (name, flag) <= 1 AND SUM(x) by (flag) <= 2 AND SUM(x) <= 3";

Shape S2(const string &branch, const string &constraints, Edit edit = nullptr, const string &objective = S2_OBJECTIVE,
         const string &declaration = "x(BOOL)") {
	return {branch, declaration, constraints, objective, std::move(edit)};
}

duckdb::vector<Shape> S2AppliesShapes() {
	duckdb::vector<Shape> shapes;
	shapes.push_back(S2("plain form: three nested scopes and a linear objective", S2_CHAIN));
	shapes.push_back(S2("two nested scopes", "SUM(x) by (flag) <= 1 AND SUM(x) <= 2"));
	shapes.push_back(S2("the clauses written from the coarsest scope to the finest",
	                    "SUM(x) <= 3 AND SUM(x) by (flag) <= 2 AND SUM(x) by (name, flag) <= 1"));
	shapes.push_back(S2("a key whose columns are listed in another order",
	                    "SUM(x) by (flag, name) <= 1 AND SUM(x) by (name) <= 2 AND SUM(x) <= 3"));
	shapes.push_back(S2("clauses of one scope merged into one level",
	                    "SUM(x) <= 4 AND SUM(x) < 3 AND SUM(x) by (flag) <= 1 AND SUM(x) by (flag) <= 2"));
	shapes.push_back(S2("a negated count body", "SUM(-x) >= -2 AND SUM(x) by (flag) <= 1"));
	shapes.push_back(S2("a strict limit and a fractional limit", "SUM(x) < 3 AND SUM(x) by (flag) <= 1.5"));
	shapes.push_back(S2("a limit below zero", "SUM(x) <= -1 AND SUM(x) by (flag) <= 1"));
	shapes.push_back(S2("a zero limit", "SUM(x) <= 2 AND SUM(x) by (flag) <= 0"));
	shapes.push_back(S2("keys that are expressions", "SUM(x) by (cap + 1, flag) <= 1 AND SUM(x) by (cap + 1) <= 2"));
	shapes.push_back(S2("a relation key inside a column key", "SUM(x) by (t) <= 1 AND SUM(x) by (flag) <= 2"));
	shapes.push_back(S2("a WHEN on the finer scope only", "when flag: SUM(x) by (name) <= 1 AND SUM(x) <= 2"));
	shapes.push_back(S2("the same WHEN on both scopes", "when flag: SUM(x) by (name) <= 1 AND when flag: SUM(x) <= 2"));
	shapes.push_back(S2("the same WHEN inside the sums of both scopes",
	                    "SUM(when flag: x) by (name) <= 1 AND SUM(when flag: x) <= 2"));
	shapes.push_back(S2("the same key under a WHEN on the finer scope",
	                    "when flag: SUM(x) by (name) <= 1 AND SUM(x) by (name) <= 2"));
	shapes.push_back(S2("the same class on both scopes",
	                    "per flag: SUM(x) by (flag) <= 1 AND per flag: SUM(x) by (flag) <= 2"
	                    " AND per flag: SUM(x) <= 3"));
	shapes.push_back(S2("the empty class on both scopes", "per (): SUM(x) by (flag) <= 1 AND per (): SUM(x) <= 2"));
	// The `per` of each clause gates its own level, so the clauses need not share it.
	shapes.push_back(S2("a `per` on the finer scope only", "per flag: SUM(x) by (flag) <= 1 AND SUM(x) <= 2"));
	shapes.push_back(S2("a `per` of another class on the coarser scope",
	                    "per flag: SUM(x) by (name, flag) <= 1 AND per name: SUM(x) by (flag) <= 2"));
	shapes.push_back(S2("rows fixed beside the scopes", S2_CHAIN + string(" AND x = 1 AND x >= flag AND x <= cap")));
	// A cap read from the data (S2-4), at each level and written each way the group bound reads it.
	shapes.push_back(S2("a cap read from the data at the finer scope", "SUM(x) by (flag) <= cap AND SUM(x) <= 3"));
	shapes.push_back(S2("a cap that is an expression of the data at the coarser scope",
	                    "SUM(x) by (flag) <= 1 AND SUM(x) <= cap + 1"));
	shapes.push_back(
	    S2("a cap that is an aggregate of the source", "SUM(x) by (flag) <= 1 AND SUM(x) <= 0.5 * SUM(cap)"));
	shapes.push_back(
	    S2("a cap that is an aggregate of its own group",
	       "SUM(x) by (name, flag) <= MAX(cap) by (name, flag) AND SUM(x) by (flag) <= COUNT(*) by (flag) / 2"));
	shapes.push_back(
	    S2("a cap that is one value of its group's key", "SUM(x) by (name, flag) <= LENGTH(name) AND SUM(x) <= 3"));
	shapes.push_back(S2("a cap read from the data beside a constant cap of its scope",
	                    "SUM(x) by (flag) <= cap AND SUM(x) by (flag) <= 2 AND SUM(x) <= 3"));
	shapes.push_back(S2("two caps read from the data on one scope",
	                    "SUM(x) by (flag) <= cap AND SUM(x) by (flag) < cap + 1 "
	                    "AND SUM(x) <= 3"));
	shapes.push_back(
	    S2("a negated count body with a cap read from the data", "SUM(-x) by (flag) >= -cap AND SUM(x) <= 3"));
	shapes.push_back(S2("a minimized objective", S2_CHAIN, nullptr, "MINIMIZE SUM(w*x)"));
	shapes.push_back(S2("a scaled objective of two parts", S2_CHAIN, nullptr, "MAXIMIZE 2 * SUM(w*x) - SUM(f*x) / 4"));
	shapes.push_back(S2("an objective WHEN", S2_CHAIN, nullptr, "MAXIMIZE when flag: SUM(w*x)"));
	shapes.push_back(S2("a feasibility problem", S2_CHAIN, nullptr, ""));
	return shapes;
}

duckdb::vector<Shape> S2DeclineShapes() {
	duckdb::vector<Shape> shapes;
	// CheckCondition: the decision, the constraints and the objective, which S1 and S3 prove as well.
	shapes.push_back(S2("two decisions", S2_CHAIN, nullptr, S2_OBJECTIVE, "x(BOOL), y(BOOL)"));
	shapes.push_back(S2("a REAL decision", S2_CHAIN, nullptr, S2_OBJECTIVE, "x(REAL)"));
	shapes.push_back(S2("a query-wide decision", "s <= 1", nullptr, "MAXIMIZE s", "per (): s(BOOL)"));
	shapes.push_back(S2("a keyed scope", S2_CHAIN, [](LogicalDecide &decide, ClientContext &context) {
		decide.bound.keyed_scopes.emplace_back();
	}));
	shapes.push_back(S2("no count clause, only a fixed value", "x = 1"));
	shapes.push_back(
	    S2("a fixed value with an infinite coefficient", string(S2_CHAIN) + " AND CAST('inf' AS DOUBLE) * x <= 1"));
	shapes.push_back(S2("an objective constant", S2_CHAIN, nullptr, "MAXIMIZE SUM(w*x + 1)"));
	shapes.push_back(S2("an objective coefficient fixed only within the query", S2_CHAIN, nullptr,
	                    "MAXIMIZE SUM(txid_current()*x)"));
	// ProveLevels: the scope of a clause (DirectReadScope).
	shapes.push_back(S2("a clause that is not a plain count", "2 * SUM(x) by (flag) <= 2 AND SUM(x) <= 3"));
	shapes.push_back(S2("an average where a count is", "AVG(x) by (flag) <= 1 AND SUM(x) <= 3"));
	shapes.push_back(
	    S2("a count whose part has a negative sign", S2_CHAIN, [](LogicalDecide &decide, ClientContext &context) {
		    Lhs(decide) = Negated(context, std::move(Lhs(decide)));
	    }));
	shapes.push_back(S2("a WHEN that reads more than the source",
	                    "when txid_current() >= 0: SUM(x) by (flag) <= 1 AND SUM(x) <= 3"));
	// ProveLevels: the body and the limit of a clause.
	shapes.push_back(S2("a count body with a column coefficient", "SUM(w*x) by (flag) <= 1 AND SUM(x) <= 3"));
	shapes.push_back(S2("a count body that adds up to two", "SUM(2*x) by (flag) <= 2 AND SUM(x) <= 3"));
	shapes.push_back(S2("a count body that is a square", "SUM(POWER(x, 2)) by (flag) <= 1 AND SUM(x) <= 3"));
	shapes.push_back(S2("a limit of 1e20", "SUM(x) by (flag) <= 1 AND SUM(x) <= 1e20"));
	shapes.push_back(S2("a limit of minus 1e20", "SUM(x) by (flag) <= 1 AND SUM(x) <= -1e20"));
	shapes.push_back(S2("a limit that is infinite", "SUM(x) by (flag) <= 1 AND SUM(x) <= 'inf'::DOUBLE"));
	// A lower limit, an equal limit and a range can force a selection, which the cascade of upper quotas cannot honor.
	shapes.push_back(S2("a lower limit on the finer scope", "SUM(x) by (flag) >= 1 AND SUM(x) <= 3"));
	shapes.push_back(S2("a lower limit on the coarser scope", "SUM(x) by (flag) <= 1 AND SUM(x) >= 1"));
	shapes.push_back(S2("an equal limit", "SUM(x) by (flag) <= 1 AND SUM(x) = 2"));
	shapes.push_back(S2("a range on one scope", "SUM(x) by (flag) <= 1 AND SUM(x) >= 1 AND SUM(x) <= 2"));
	shapes.push_back(S2("a negated body with a lower limit", "SUM(x) by (flag) <= 1 AND SUM(-x) <= 2"));
	shapes.push_back(S2("a limit that is not equal", "SUM(x) by (flag) <= 1 AND SUM(x) <> 2"));
	shapes.push_back(S2("a limit beyond the exact range", "SUM(x) by (flag) <= 1 AND SUM(x) <= 1e19"));
	// ProveLevels: one scope is S1's.
	shapes.push_back(S2("one scope", "SUM(x) <= 2"));
	shapes.push_back(S2("one scope, a key", "SUM(x) by (flag) <= 2"));
	shapes.push_back(S2("two clauses of one scope", "SUM(x) <= 2 AND SUM(x) < 5"));
	shapes.push_back(S2("two clauses of one keyed scope, the key listed in another order",
	                    "SUM(x) by (flag, name) <= 2 AND SUM(x) by (name, flag) <= 1"));
	// Contains: the key.
	shapes.push_back(S2("two scopes that do not nest", "SUM(x) by (flag) <= 1 AND SUM(x) by (name) <= 2"));
	shapes.push_back(S2("two keys that overlap, neither within the other",
	                    "SUM(x) by (name, flag) <= 1 AND SUM(x) by (name, cap) <= 2"));
	shapes.push_back(S2("a chain whose finest scope has a scope beside it",
	                    "SUM(x) by (name, flag) <= 1 AND SUM(x) by (flag) <= 2 AND SUM(x) by (cap) <= 2"));
	shapes.push_back(S2("two scopes inside one finer scope, neither inside the other",
	                    "SUM(x) by (name, flag, cap) <= 1 AND SUM(x) by (flag) <= 2 AND SUM(x) by (name) <= 2"));
	// Contains: the WHEN.
	shapes.push_back(
	    S2("another WHEN on each scope", "when flag: SUM(x) by (name) <= 1 AND when NOT flag: SUM(x) <= 2"));
	shapes.push_back(S2("a WHEN on the coarser scope only", "SUM(x) by (name) <= 1 AND when flag: SUM(x) <= 2"));
	shapes.push_back(S2("another WHEN inside the sum of the coarser scope",
	                    "when flag: SUM(x) by (name) <= 1 AND SUM(when cap > 1: x) <= 2"));
	return shapes;
}

TEST_CASE("S2 applies to the forms of its class", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	ExpectApplies(MakeS2LaminarMatroidRule, con, S2AppliesShapes());
}

TEST_CASE("S2 declines each shape that is not exactly its class", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	ExpectDeclines(MakeS2LaminarMatroidRule, con, S2DeclineShapes());
}

//===--------------------------------------------------------------------===//
// R4
//===--------------------------------------------------------------------===//

const char *R4_CONSTRAINTS = "x <= cap AND SUM(x) <= 9";
const char *R4_OBJECTIVE = "MAXIMIZE MIN(x / w)";

Shape R4(const string &branch, const string &constraints, Edit edit = nullptr, const string &objective = R4_OBJECTIVE,
         const string &declaration = "x(REAL)") {
	return {branch, declaration, constraints, objective, std::move(edit)};
}

//! A shape whose constraints are the plain ones and whose objective is the one the case is about.
Shape R4Objective(const string &branch, const string &objective, Edit edit = nullptr) {
	return R4(branch, R4_CONSTRAINTS, std::move(edit), objective);
}

duckdb::vector<Shape> R4AppliesShapes() {
	duckdb::vector<Shape> shapes;
	shapes.push_back(R4("the plain form", R4_CONSTRAINTS));
	shapes.push_back(R4("no capacity", "SUM(x) <= 9"));
	shapes.push_back(R4("the floor written out", "x >= 0 AND x <= cap AND SUM(x) <= 9"));
	shapes.push_back(R4("a constant capacity", "x <= 3 AND SUM(x) <= 9"));
	shapes.push_back(R4("a capacity under a WHEN", "when flag: x <= cap AND SUM(x) <= 9"));
	shapes.push_back(R4("a coefficient on the decision in the capacity", "2 * x <= cap AND SUM(x) <= 9"));
	shapes.push_back(R4("a constant weight", "x <= cap AND SUM(2 * x) <= 9"));
	shapes.push_back(R4("a negative constant weight", "x <= cap AND SUM(-x) <= 9"));
	shapes.push_back(R4("a weight read from a column", "x <= cap AND SUM(f * x) <= 9"));
	shapes.push_back(R4("a budget by a key", "x <= cap AND SUM(x) by (name) <= 9"));
	shapes.push_back(R4("a budget under a WHEN", "x <= cap AND when flag: SUM(x) <= 9"));
	shapes.push_back(R4("a WHEN inside the sum", "x <= cap AND SUM(when flag: x) <= 9"));
	shapes.push_back(R4("a budget read from a column", "x <= cap AND SUM(x) <= f"));
	shapes.push_back(R4("a budget by a key read from a column", "x <= cap AND SUM(x) by (name) <= f"));
	shapes.push_back(R4("like terms in the budget", "x <= cap AND SUM(x + x) <= 9"));
	shapes.push_back(R4("a budget of zero", "x <= cap AND SUM(x) <= 0"));
	shapes.push_back(R4("a negative budget", "x <= cap AND SUM(x) <= -1"));
	shapes.push_back(R4("a decision shared by a key", R4_CONSTRAINTS, nullptr, R4_OBJECTIVE, "per name: x(REAL)"));
	shapes.push_back(R4("a decision shared by a key under a budget by that key", "x <= cap AND SUM(x) by (name) <= 9",
	                    nullptr, R4_OBJECTIVE, "per name: x(REAL)"));
	shapes.push_back(R4("a decision shared by a key under a budget by a coarser key",
	                    "x <= cap AND SUM(x) by (name) <= 9", nullptr, R4_OBJECTIVE, "per name, flag: x(REAL)"));
	shapes.push_back(R4Objective("a MIN under a part WHEN", "MAXIMIZE MIN(when flag: x / w)"));
	shapes.push_back(R4Objective("a MIN under an objective WHEN", "MAXIMIZE when flag: MIN(x / w)"));
	shapes.push_back(R4Objective("a coefficient read from a column", "MAXIMIZE MIN(f * x)"));
	shapes.push_back(
	    R4Objective("a literal constant in the MIN, which canonicalization moves out", "MAXIMIZE MIN(x / w + 1)"));
	shapes.push_back(R4Objective("a constant beside the MIN", "MAXIMIZE MIN(x / w) + 2"));
	return shapes;
}

duckdb::vector<Shape> R4DeclineShapes() {
	duckdb::vector<Shape> shapes;
	// The decision.
	shapes.push_back(
	    R4("two decisions", "x <= cap AND SUM(x) <= 9 AND y <= 1", nullptr, R4_OBJECTIVE, "x(REAL), y(REAL)"));
	shapes.push_back(R4("an INT decision", R4_CONSTRAINTS, nullptr, R4_OBJECTIVE, "x(INT)"));
	shapes.push_back(R4("a decision shared by a key under a limit read from a column", "x <= cap AND SUM(x) <= f",
	                    nullptr, R4_OBJECTIVE, "per name: x(REAL)"));
	shapes.push_back(R4("a decision of the whole query", "x <= 9", nullptr, R4_OBJECTIVE, "per (): x(REAL)"));
	shapes.push_back(
	    R4("a keyed scope beside a decision on each row", R4_CONSTRAINTS,
	       [](LogicalDecide &decide, ClientContext &context) { decide.bound.keyed_scopes.emplace_back(); }));
	shapes.push_back(R4("a decision shared by a key under a budget with a WHEN", "x <= cap AND when flag: SUM(x) <= 9",
	                    nullptr, R4_OBJECTIVE, "per name: x(REAL)"));
	shapes.push_back(R4("a decision shared by a key under a budget by a finer key",
	                    "x <= cap AND SUM(x) by (name) <= 9", nullptr, R4_OBJECTIVE, "per flag: x(REAL)"));
	// ProveBudget: the clause.
	shapes.push_back(R4("no budget clause", "x <= cap"));
	shapes.push_back(R4("a per-row clause that is not one row's bound", "POWER(x, 2) <= 9 AND SUM(x) <= 9"));
	shapes.push_back(R4("two budget clauses", "x <= cap AND SUM(x) <= 9 AND SUM(2 * x) <= 20"));
	shapes.push_back(R4("a budget from below", "x <= cap AND SUM(x) >= 1"));
	shapes.push_back(R4("an equal budget", "x <= cap AND SUM(x) = 9"));
	shapes.push_back(
	    R4("a scope that reads more than the source", "x <= cap AND when txid_current() >= 0: SUM(x) <= 9"));
	shapes.push_back(R4("a budget per no class", "x <= cap AND per (): SUM(x) <= 9"));
	// ProveBudget: the weight and the limit.
	shapes.push_back(R4("a square in the budget", "x <= cap AND SUM(POWER(x, 2)) <= 9"));
	shapes.push_back(R4("a weight fixed only within the query", "x <= cap AND SUM(txid_current() * x) <= 9"));
	shapes.push_back(R4("a budget of 1e20", "x <= cap AND SUM(x) <= 1e20"));
	// ProveBox.
	shapes.push_back(
	    R4("a bound that DirectReadBounds cannot read", R4_CONSTRAINTS,
	       [](LogicalDecide &decide, ClientContext &context) { Rhs(decide, 0) = ForeignColumn(LogicalType::DOUBLE); }));
	shapes.push_back(R4("a lower bound below zero", "x >= -1 AND x <= cap AND SUM(x) <= 9"));
	shapes.push_back(R4("a lower bound read from a column", "x >= f AND x <= cap AND SUM(x) <= 9"));
	shapes.push_back(R4("a capacity with a negative coefficient on the decision", "-x <= cap AND SUM(x) <= 9"));
	shapes.push_back(R4("a capacity with a coefficient read from a column", "w * x <= cap AND SUM(x) <= 9"));
	// ProveObjective: the part.
	shapes.push_back(R4Objective("no objective", ""));
	shapes.push_back(R4Objective("a maximum", "MINIMIZE MAX(x / w)"));
	shapes.push_back(R4(
	    "a qualified MIN", R4_CONSTRAINTS,
	    [](LogicalDecide &decide, ClientContext &context) { ObjectiveReducer(decide).per = 0; }, R4_OBJECTIVE,
	    "per name: x(REAL)"));
	shapes.push_back(R4Objective("a minimized MIN", "MINIMIZE MIN(x / w)"));
	// ProveObjective: the terms and the factor.
	shapes.push_back(R4Objective("a column beside the term in the MIN", "MAXIMIZE MIN(x / w + f)"));
	shapes.push_back(R4Objective("a square in the MIN", "MAXIMIZE MIN(POWER(x, 2))"));
	shapes.push_back(R4Objective("a coefficient fixed only within the query", "MAXIMIZE MIN(txid_current() * x)"));
	shapes.push_back(
	    R4Objective("a MIN WHEN that reads more than the source", "MAXIMIZE MIN(when txid_current() >= 0: x / w)"));
	shapes.push_back(R4Objective("a constant factor on the MIN", "MAXIMIZE 2 * MIN(x / w)"));
	return shapes;
}

TEST_CASE("R4 applies to the forms of its class", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	ExpectApplies(MakeR4MaxMinFairnessRule, con, R4AppliesShapes());
}

TEST_CASE("R4 declines each shape that is not exactly its class", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	ExpectDeclines(MakeR4MaxMinFairnessRule, con, R4DeclineShapes());
}

//===--------------------------------------------------------------------===//
// No two rules apply to one query
//===--------------------------------------------------------------------===//

//===--------------------------------------------------------------------===//
// R3
//===--------------------------------------------------------------------===//

const char *R3_CONSTRAINTS = "x <= cap AND SUM(x) <= 5";
const char *R3_OBJECTIVE = "MINIMIZE SUM(POWER(x - w, 2))";

//! An R3 shape over NOT_NULL_ROWS, whose w and f the table declares NOT NULL: a square of either is on every row.
Shape R3(const string &branch, const string &constraints, Edit edit = nullptr, const string &objective = R3_OBJECTIVE,
         const string &declaration = "x(REAL)") {
	return Over({branch, declaration, constraints, objective, std::move(edit)}, NOT_NULL_ROWS);
}

//! A shape whose constraints are the plain ones and whose objective is the one the case is about.
Shape R3Objective(const string &branch, const string &objective, Edit edit = nullptr) {
	return R3(branch, R3_CONSTRAINTS, std::move(edit), objective);
}

duckdb::vector<Shape> R3AppliesShapes() {
	duckdb::vector<Shape> shapes;
	shapes.push_back(R3("the plain form", R3_CONSTRAINTS));
	// The budget: every spelling of its limits, and its weights of any sign.
	shapes.push_back(R3("a limit from below", "x <= cap AND SUM(x) >= 2"));
	shapes.push_back(R3("an equal limit", "x <= cap AND SUM(x) = 4"));
	shapes.push_back(R3("a BETWEEN limit", "x <= cap AND SUM(x) BETWEEN 1 AND 5"));
	shapes.push_back(R3("limits written apart", "x <= cap AND SUM(x) <= 5 AND SUM(x) >= 1"));
	shapes.push_back(R3("a constant weight", "x <= cap AND SUM(2 * x) <= 5"));
	shapes.push_back(R3("a column weight", "x <= cap AND SUM(w * x) <= 5"));
	shapes.push_back(R3("a negative column weight", "x <= cap AND SUM(-w * x) <= 5"));
	shapes.push_back(R3("a nullable column weight", "x <= cap AND SUM(cap * x) <= 5"));
	// The budget's scope and a limit read from the data.
	shapes.push_back(R3("a key", "x <= cap AND SUM(x) by (name) <= 5"));
	shapes.push_back(R3("a class", "x <= cap AND per flag: SUM(x) <= 5"));
	shapes.push_back(R3("a WHEN on the clause", "x <= cap AND when flag: SUM(x) <= 5"));
	shapes.push_back(R3("a WHEN inside the sum", "x <= cap AND SUM(when flag: x) <= 5"));
	shapes.push_back(R3("a column limit", "x <= cap AND SUM(x) <= cap"));
	shapes.push_back(R3("a column limit per a key", "x <= cap AND SUM(x) by (name) <= cap"));
	// The box.
	shapes.push_back(R3("the default box", "SUM(x) <= 5"));
	shapes.push_back(R3("a box of either sign", "x BETWEEN -cap AND cap AND SUM(x) <= 5"));
	shapes.push_back(R3("a free domain", "x >= -1e30 AND SUM(x) <= 5"));
	shapes.push_back(R3("a constant box", "x >= 1 AND x <= 4 AND SUM(x) <= 5"));
	// The objective.
	shapes.push_back(R3Objective("a factor on the square", "MINIMIZE SUM(3 * POWER(x - w, 2))"));
	shapes.push_back(R3Objective("a slope in the square", "MINIMIZE SUM(POWER(2 * x - w, 2))"));
	shapes.push_back(R3Objective("a negated part, maximized", "MAXIMIZE -SUM(POWER(x - w, 2))"));
	shapes.push_back(R3Objective("a concave square, maximized", "MAXIMIZE SUM(-POWER(x - w, 2))"));
	shapes.push_back(R3Objective("a linear term in the square's part", "MINIMIZE SUM(POWER(x - w, 2) + f*x)"));
	shapes.push_back(R3Objective("a constant term in the square's part", "MINIMIZE SUM(POWER(x - w, 2) + 5)"));
	shapes.push_back(R3Objective("a linear part", "MINIMIZE SUM(POWER(x - w, 2)) + SUM(f*x)"));
	shapes.push_back(R3Objective("a linear part of a nullable column", "MINIMIZE SUM(POWER(x - w, 2)) + SUM(cap*x)"));
	// Over a source that declares nothing NOT NULL, a square that reads no column is on every row.
	shapes.push_back({"the square apart from its target", "x(REAL)", R3_CONSTRAINTS,
	                  "MINIMIZE SUM(POWER(x, 2)) - SUM(2 * w * x)", nullptr});
	shapes.push_back({"a constant target", "x(REAL)", R3_CONSTRAINTS, "MINIMIZE SUM(POWER(x - 1, 2))", nullptr});
	// A division by a constant other than 0 is NULL only where its dividend is (NullOnlyFromColumns), so its NULL test
	// is the dividend's, which the table's NOT NULL passes.
	shapes.push_back(R3Objective("a target divided by a constant", "MINIMIZE SUM(POWER(x - w / 10.0, 2))"));
	shapes.push_back(R3Objective("a target's whole quotient by a constant", "MINIMIZE SUM(POWER(x - w // 2, 2))"));
	shapes.push_back(R3Objective("a target's remainder by a constant", "MINIMIZE SUM(POWER(x - w % 3, 2))"));
	// Several decisions: each has its own square, in one part or apart, and the budget may leave one out.
	shapes.push_back(R3("two decisions in one budget", "x <= cap AND y <= 1 AND SUM(x + 2 * y) <= 5", nullptr,
	                    "MINIMIZE SUM(POWER(x - w, 2)) + SUM(3 * POWER(y - f, 2))", "x(REAL), y(REAL)"));
	shapes.push_back(R3("two squares of two decisions in one part", "x <= cap AND SUM(x + y) by (name) <= 5", nullptr,
	                    "MINIMIZE SUM(POWER(x - w, 2) + POWER(y - f, 2))", "x(REAL), y(REAL)"));
	shapes.push_back(R3("a decision the budget does not name", "x <= cap AND SUM(x) <= 5", nullptr,
	                    "MINIMIZE SUM(POWER(x - w, 2)) + SUM(POWER(y - f, 2))", "x(REAL), y(REAL)"));
	return shapes;
}

duckdb::vector<Shape> R3DeclineShapes() {
	duckdb::vector<Shape> shapes;
	// CheckCondition: the decision, and the readers of the clauses and the objective.
	shapes.push_back(R3("a decision with no square", "x <= cap AND y <= 1 AND SUM(x) <= 5", nullptr, R3_OBJECTIVE,
	                    "x(REAL), y(REAL)"));
	shapes.push_back(R3("an INT decision beside a REAL one", "x <= cap AND y <= 1 AND SUM(x + y) <= 5", nullptr,
	                    "MINIMIZE SUM(POWER(x - w, 2)) + SUM(POWER(y - f, 2))", "x(REAL), y(INT)"));
	shapes.push_back(R3("an INT decision", R3_CONSTRAINTS, nullptr, R3_OBJECTIVE, "x(INT)"));
	shapes.push_back(R3("a BOOL decision", R3_CONSTRAINTS, nullptr, R3_OBJECTIVE, "x(BOOL)"));
	shapes.push_back(R3("a query-wide decision", R3_CONSTRAINTS, [](LogicalDecide &decide, ClientContext &context) {
		decide.bound.variable_scopes[0].scope = DecideVarScope::GLOBAL;
	}));
	shapes.push_back(R3Objective("an objective WHEN that reads more than the source",
	                             "MINIMIZE when txid_current() >= 0: SUM(POWER(x - w, 2))"));
	// DirectReadBudget.
	shapes.push_back(R3("no aggregate clause", "x <= cap"));
	shapes.push_back(R3("a square in the budget", "x <= cap AND SUM(POWER(x, 2)) <= 25"));
	shapes.push_back(R3("two budgets of different weights", "x <= cap AND SUM(x) <= 5 AND SUM(w * x) <= 3"));
	shapes.push_back(R3("two budgets of different scopes", "x <= cap AND SUM(x) <= 5 AND SUM(x) by (name) <= 3"));
	shapes.push_back(R3("a limit fixed only within the query", "x <= cap AND SUM(x) <= txid_current()"));
	// ProveBox.
	shapes.push_back(R3(
	    "a bound that DirectReadBounds cannot read", R3_CONSTRAINTS,
	    [](LogicalDecide &decide, ClientContext &context) { Rhs(decide, 0) = ForeignColumn(LogicalType::INTEGER); }));
	// ProveObjective: the parts.
	shapes.push_back(R3Objective("no objective", ""));
	shapes.push_back(R3Objective("a linear objective", "MINIMIZE SUM(w*x)"));
	shapes.push_back(R3Objective("an average objective", "MINIMIZE AVG(POWER(x - w, 2))"));
	shapes.push_back(R3Objective("a term that is neither linear, constant nor a square",
	                             "MINIMIZE SUM(POWER(x - w, 2)) + SUM(f*x)",
	                             [](LogicalDecide &decide, ClientContext &context) {
		                             auto shifted = Op(context, "+", decide.bound.variables[0]->Copy(), Number(1));
		                             Scale(context, ObjectiveReducer(decide, 1).children[0], std::move(shifted));
	                             }));
	shapes.push_back(R3Objective("two squares in two parts", "MINIMIZE SUM(POWER(x - w, 2)) + SUM(POWER(x - f, 2))"));
	shapes.push_back(
	    R3Objective("two squares in one part", R3_OBJECTIVE, [](LogicalDecide &decide, ClientContext &context) {
		    auto &body = ObjectiveReducer(decide).children[0];
		    body = Op(context, "+", std::move(body), DecisionSquared(decide, context));
	    }));
	// SquareOnEveryRow (D3).
	shapes.push_back(R3Objective("a square under a part WHEN", "MINIMIZE SUM(when flag: POWER(x - w, 2))"));
	shapes.push_back(R3Objective("a square under an objective WHEN", "MINIMIZE when flag: SUM(POWER(x - w, 2))"));
	shapes.push_back(R3Objective("a square of a nullable column", "MINIMIZE SUM(POWER(x - cap, 2))"));
	shapes.push_back(R3Objective("a nullable column in the square's part", "MINIMIZE SUM(POWER(x - w, 2) + cap*x)"));
	shapes.push_back({"a square of a column the source does not declare NOT NULL", "x(REAL)", R3_CONSTRAINTS,
	                  R3_OBJECTIVE, nullptr});
	// A division is NULL by a divisor of 0 (under integer_division or without IEEE floating point), so one that may
	// be 0 keeps its NULL test.
	shapes.push_back(R3Objective("a target divided by 0", "MINIMIZE SUM(POWER(x - w / 0, 2))"));
	shapes.push_back(R3Objective("a target divided by a column", "MINIMIZE SUM(POWER(x - w / f, 2))"));
	// SquareIsConvex (D4).
	shapes.push_back(R3Objective("a row-valued factor on the square", "MINIMIZE SUM(w * POWER(x - 1, 2))"));
	shapes.push_back(R3Objective("a row-valued slope in the square", "MINIMIZE SUM(POWER(w * x - 1, 2))"));
	shapes.push_back(R3Objective("a maximized convex square", "MAXIMIZE SUM(POWER(x - w, 2))"));
	shapes.push_back(R3Objective("a minimized concave square", "MINIMIZE SUM(-POWER(x - w, 2))"));
	shapes.push_back(R3Objective("a square past a DOUBLE", "MINIMIZE SUM(POWER(1e200 * x - w, 2))"));
	shapes.push_back(
	    R3Objective("a square of slope zero", R3_OBJECTIVE, [](LogicalDecide &decide, ClientContext &context) {
		    Scale(context, ColumnSlot(decide, ObjectiveReducer(decide).children[0], true), Number(0));
	    }));
	return shapes;
}

TEST_CASE("R3 applies to the forms of its class", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	CreateNotNullRows(con);
	ExpectApplies(MakeR3QuadraticKnapsackRule, con, R3AppliesShapes());
}

TEST_CASE("R3 declines each shape that is not exactly its class", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	CreateNotNullRows(con);
	ExpectDeclines(MakeR3QuadraticKnapsackRule, con, R3DeclineShapes());
}

//===--------------------------------------------------------------------===//
// R2
//===--------------------------------------------------------------------===//

const char *R2_CONSTRAINTS = "x <= cap AND SUM(x) <= 5";

//! An R2 shape over NOT_NULL_ROWS, as R3's are: an INT decision whose square of w or f is on every row.
Shape R2(const string &branch, const string &constraints, Edit edit = nullptr, const string &objective = R3_OBJECTIVE,
         const string &declaration = "x(INT)") {
	return R3(branch, constraints, std::move(edit), objective, declaration);
}

//! A shape whose constraints are the plain ones and whose objective is the one the case is about.
Shape R2Objective(const string &branch, const string &objective) {
	return R2(branch, R2_CONSTRAINTS, nullptr, objective);
}

duckdb::vector<Shape> R2AppliesShapes() {
	duckdb::vector<Shape> shapes;
	shapes.push_back(R2("the plain form", R2_CONSTRAINTS));
	// The budget: every spelling of its limits, strict ones and those that are no whole number among them.
	shapes.push_back(R2("a limit from below", "x <= cap AND SUM(x) >= 2"));
	shapes.push_back(R2("an equal limit", "x <= cap AND SUM(x) = 4"));
	shapes.push_back(R2("a BETWEEN limit", "x <= cap AND SUM(x) BETWEEN 1 AND 5"));
	shapes.push_back(R2("limits written apart", "x <= cap AND SUM(x) <= 5 AND SUM(x) >= 1"));
	shapes.push_back(R2("a strict limit", "x <= cap AND SUM(x) < 5"));
	shapes.push_back(R2("a strict limit from below", "x <= cap AND SUM(x) > 1"));
	shapes.push_back(R2("a strict limit beside an equal one", "x <= cap AND SUM(x) <= 5 AND SUM(x) < 5"));
	shapes.push_back(R2("a limit that is no whole number", "x <= cap AND SUM(x) <= 4.5"));
	// The scope and limits read from the data.
	shapes.push_back(R2("a key", "x <= cap AND SUM(x) by (name) <= 5"));
	shapes.push_back(R2("a WHEN", "x <= cap AND when flag: SUM(x) <= 5"));
	shapes.push_back(R2("a WHEN inside the sum", "x <= cap AND SUM(when flag: x) <= 5"));
	shapes.push_back(R2("a per", "x <= cap AND per name: SUM(x) by (name) <= 5"));
	shapes.push_back(R2("a limit read from the data", "x <= cap AND SUM(x) <= cap"));
	shapes.push_back(R2("a strict limit read from the data", "x <= cap AND SUM(x) > cap"));
	shapes.push_back(R2("a constant weight of 2", "x <= cap AND SUM(2 * x) <= 5"));
	shapes.push_back(R2("a weight of -1", "x <= cap AND SUM(-x) >= -5"));
	shapes.push_back(R2("a weight of 2 on a limit read from the data", "x <= cap AND SUM(-2 * x) < cap"));
	// The box.
	shapes.push_back(R2("a free box", "x >= -1e30 AND SUM(x) <= 5"));
	shapes.push_back(R2("the default box", "SUM(x) <= 5"));
	// The objective.
	shapes.push_back(R2Objective("a factor on the square", "MINIMIZE SUM(3 * POWER(x - w, 2))"));
	shapes.push_back(R2Objective("a slope in the square", "MINIMIZE SUM(POWER(2 * x - w, 2))"));
	shapes.push_back(R2Objective("a concave square, maximized", "MAXIMIZE SUM(-POWER(x - w, 2))"));
	shapes.push_back(R2Objective("a linear part", "MINIMIZE SUM(POWER(x - w, 2)) + SUM(f*x)"));
	// Over a source that declares nothing NOT NULL, a square that reads no column is on every row.
	shapes.push_back({"the square apart from its target", "x(INT)", R2_CONSTRAINTS,
	                  "MINIMIZE SUM(POWER(x, 2)) - SUM(2 * w * x)", nullptr});
	shapes.push_back({"a constant target", "x(INT)", R2_CONSTRAINTS, "MINIMIZE SUM(POWER(x - 1, 2))", nullptr});
	return shapes;
}

duckdb::vector<Shape> R2DeclineShapes() {
	duckdb::vector<Shape> shapes;
	// CheckCondition: the decision.
	shapes.push_back(R2("a REAL decision", R2_CONSTRAINTS, nullptr, R3_OBJECTIVE, "x(REAL)"));
	shapes.push_back(R2("a BOOL decision", R2_CONSTRAINTS, nullptr, R3_OBJECTIVE, "x(BOOL)"));
	shapes.push_back(R2("two INT decisions", "x <= cap AND y <= 1 AND SUM(x + y) <= 5", nullptr,
	                    "MINIMIZE SUM(POWER(x - w, 2)) + SUM(POWER(y - f, 2))", "x(INT), y(INT)"));
	shapes.push_back(R2("a query-wide decision", R2_CONSTRAINTS, [](LogicalDecide &decide, ClientContext &context) {
		decide.bound.variable_scopes[0].scope = DecideVarScope::GLOBAL;
	}));
	// DirectReadBudget: a `<>` bounds no side.
	shapes.push_back(R2("no aggregate clause", "x <= cap"));
	shapes.push_back(R2("a constant limit that is no bound", "x <= cap AND SUM(x) <> 5"));
	shapes.push_back(R2("a limit of the data that is no bound", "x <= cap AND SUM(x) <> cap"));
	// FoldWeight: one nonzero whole constant.
	shapes.push_back(R2("a weight of 0.5", "x <= cap AND SUM(0.5 * x) <= 5"));
	shapes.push_back(R2("a weight of 0", "x <= cap AND SUM(0 * x) <= 5"));
	shapes.push_back(R2("a column weight", "x <= cap AND SUM(w * x) <= 5"));
	// DirectReadPricedObjective.
	shapes.push_back(R2Objective("a linear objective", "MINIMIZE SUM(w*x)"));
	shapes.push_back(R2Objective("a square of a nullable column", "MINIMIZE SUM(POWER(x - cap, 2))"));
	shapes.push_back(R2Objective("two squares in two parts", "MINIMIZE SUM(POWER(x - w, 2)) + SUM(POWER(x - f, 2))"));
	shapes.push_back(R2Objective("a maximized convex square", "MAXIMIZE SUM(POWER(x - w, 2))"));
	shapes.push_back(R2Objective("a row-valued factor on the square", "MINIMIZE SUM(w * POWER(x - 1, 2))"));
	return shapes;
}

TEST_CASE("R2 applies to the forms of its class", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	CreateNotNullRows(con);
	ExpectApplies(MakeR2DiscreteResourceAllocationRule, con, R2AppliesShapes());
}

TEST_CASE("R2 declines each shape that is not exactly its class", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	CreateNotNullRows(con);
	ExpectDeclines(MakeR2DiscreteResourceAllocationRule, con, R2DeclineShapes());
}

//===--------------------------------------------------------------------===//
// A3
//===--------------------------------------------------------------------===//

const char *A3_DECISIONS = "x(REAL), y(REAL)";
const char *A3_BOX = "x BETWEEN 0 AND 1 AND y BETWEEN 0 AND 2";
const char *A3_OBJECTIVE = "MAXIMIZE SUM(w*x*y - x)";

Shape A3(const string &branch, const string &constraints = A3_BOX, Edit edit = nullptr,
         const string &objective = A3_OBJECTIVE, const string &declaration = A3_DECISIONS) {
	return {branch, declaration, constraints, objective, std::move(edit)};
}

Shape A3Objective(const string &branch, const string &objective) {
	return A3(branch, A3_BOX, nullptr, objective);
}

duckdb::vector<Shape> A3AppliesShapes() {
	duckdb::vector<Shape> shapes;
	shapes.push_back(A3("plain form: a constant box and a product with a column weight"));
	shapes.push_back(A3("a box narrowed by a column", "x BETWEEN 0 AND 1 AND y BETWEEN -1 AND 2 AND x <= cap"));
	shapes.push_back(A3Objective("a product of affine factors, minimized", "MINIMIZE SUM((x - w)*(y + cap))"));
	shapes.push_back(A3Objective("a scaled part beside a part with a constant", "MAXIMIZE 2 * SUM(x*y) - SUM(y + w)"));
	shapes.push_back(A3("four decisions joined by pairwise products",
	                    "x BETWEEN 0 AND 1 AND y BETWEEN 0 AND 1 AND z BETWEEN 0 AND 1 AND u BETWEEN 0 AND 1", nullptr,
	                    "MAXIMIZE SUM(w*x*y - y*z + z*u - x)", "x(REAL), y(REAL), z(REAL), u(REAL)"));
	return shapes;
}

duckdb::vector<Shape> A3DeclineShapes() {
	duckdb::vector<Shape> shapes;
	// CheckCondition: the decisions.
	shapes.push_back(A3("one decision", "x BETWEEN 0 AND 1", nullptr, "MAXIMIZE SUM(w*x)", "x(REAL)"));
	shapes.push_back(A3("five decisions",
	                    "x BETWEEN 0 AND 1 AND y BETWEEN 0 AND 1 AND z BETWEEN 0 AND 1 AND u BETWEEN 0 AND 1 AND "
	                    "v BETWEEN 0 AND 1",
	                    nullptr, "MAXIMIZE SUM(x*y + z*u + u*v)", "x(REAL), y(REAL), z(REAL), u(REAL), v(REAL)"));
	shapes.push_back(A3("an INT decision", A3_BOX, nullptr, A3_OBJECTIVE, "x(INT), y(REAL)"));
	shapes.push_back(A3("a keyed decision", A3_BOX, nullptr, A3_OBJECTIVE, "x(REAL), per id: y(REAL)"));
	// CheckCondition: the clauses.
	shapes.push_back(A3("a membership", "x IN (0.0, 1.0) AND y BETWEEN 0 AND 2"));
	shapes.push_back(A3Objective("an order-0 norm in the objective", "MAXIMIZE SUM(w*x*y) + norm(x, 0)"));
	shapes.push_back(A3("an aggregate constraint", "x BETWEEN 0 AND 1 AND y BETWEEN 0 AND 2 AND SUM(x) <= 1"));
	shapes.push_back(A3("a constraint over two decisions", "x BETWEEN 0 AND 1 AND y BETWEEN 0 AND 2 AND x + y <= 1"));
	shapes.push_back(A3("a bound under a WHEN", "x BETWEEN 0 AND 1 AND y BETWEEN 0 AND 2 AND when flag: x <= 0.5"));
	// ProveBounds.
	shapes.push_back(
	    A3("a bound whose value is a parameter", "x <= cap AND x BETWEEN 0 AND 1 AND y BETWEEN 0 AND 2",
	       [](LogicalDecide &decide, ClientContext &context) { Rhs(decide, 0) = Parameter(Value::DOUBLE(1)); }));
	shapes.push_back(A3("an upper end read from the row alone", "x <= cap AND y BETWEEN 0 AND 2"));
	shapes.push_back(A3("no lower end", "x BETWEEN -1e30 AND 1 AND y BETWEEN 0 AND 2"));
	// ProveObjective.
	shapes.push_back(A3Objective("an average objective", "MAXIMIZE AVG(w*x*y)"));
	shapes.push_back(A3Objective("an objective scaled by infinity", "MAXIMIZE 'inf'::DOUBLE * SUM(w*x*y)"));
	shapes.push_back(A3Objective("an objective part with a WHEN", "MAXIMIZE when flag: SUM(w*x*y)"));
	shapes.push_back(
	    A3Objective("an objective constant fixed only within the query", "MAXIMIZE SUM(x*y + txid_current())"));
	shapes.push_back(A3Objective("a square", "MAXIMIZE SUM(x*y - x*x)"));
	shapes.push_back(A3Objective("a product of two factors of one decision", "MAXIMIZE SUM((x - 1)*(x + 2) + x*y)"));
	shapes.push_back(A3("a factor in two decisions", "x BETWEEN 0 AND 1 AND y BETWEEN 0 AND 1 AND z BETWEEN 0 AND 1",
	                    nullptr, "MAXIMIZE SUM((x + y)*z)", "x(REAL), y(REAL), z(REAL)"));
	shapes.push_back(A3Objective("a product weight fixed only within the query", "MAXIMIZE SUM(txid_current()*x*y)"));
	shapes.push_back(A3Objective("no product", "MAXIMIZE SUM(w*x - y)"));
	shapes.push_back(A3Objective("no objective", ""));
	return shapes;
}

TEST_CASE("A3 applies to the forms of its class", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	ExpectApplies(MakeA3MultilinearBoxRule, con, A3AppliesShapes());
}

TEST_CASE("A3 declines each shape that is not exactly its class", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	ExpectDeclines(MakeA3MultilinearBoxRule, con, A3DeclineShapes());
}

//! One direct-solve rule and every shape it applies to, keyed shapes included. A new rule adds one row.
struct RuleShapes {
	MakeRule make_rule;
	duckdb::vector<Shape> shapes;
};

duckdb::vector<Shape> Join(duckdb::vector<Shape> first, const duckdb::vector<Shape> &second) {
	first.insert(first.end(), second.begin(), second.end());
	return first;
}

duckdb::vector<RuleShapes> EveryRuleWithItsShapes() {
	duckdb::vector<RuleShapes> rows;
	rows.push_back({MakeS1UniformMatroidRule, Join(S1AppliesShapes(), S1KeyedShapes())});
	rows.push_back({MakeS2LaminarMatroidRule, S2AppliesShapes()});
	rows.push_back({MakeS3MaxCardinalityKnapsackRule, S3AppliesShapes()});
	rows.push_back({MakeR1ContinuousKnapsackRule, Join(R1AppliesShapes(), R1KeyedShapes())});
	rows.push_back({MakeA1SeparableBoxRule, A1AppliesShapes()});
	rows.push_back({MakeA2SingleFacilityLocationRule, A2AppliesShapes()});
	rows.push_back({MakeN1EuclideanBallRule, N1AppliesShapes()});
	rows.push_back({MakeO1MongeAssignmentRule, O1AppliesShapes()});
	rows.push_back({MakeR4MaxMinFairnessRule, R4AppliesShapes()});
	rows.push_back({MakeR3QuadraticKnapsackRule, R3AppliesShapes()});
	rows.push_back({MakeR2DiscreteResourceAllocationRule, R2AppliesShapes()});
	rows.push_back({MakeO2MongeTransportationRule, O2AppliesShapes()});
	rows.push_back({MakeS4BottleneckKnapsackRule, S4AppliesShapes()});
	rows.push_back({MakeA3MultilinearBoxRule, A3AppliesShapes()});
	return rows;
}

// The rules partition the problems they apply to: no two rules apply to one query. Every rule is run against the
// applying shapes of every other rule, so each ordered pair is checked.
TEST_CASE("Every rule and every other rule never apply to the same query", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	CreateO1Tables(con);
	CreateO2Tables(con);
	CreateNotNullRows(con);
	auto rows = EveryRuleWithItsShapes();

	// The table holds exactly the rules the rule driver registers, so a rule added there and not here fails.
	std::set<string> table_names;
	for (auto &row : rows) {
		table_names.insert(row.make_rule()->Name());
	}
	std::set<string> registered_names;
	for (auto &rule : RegisteredDirectRules()) {
		registered_names.insert(rule->Name());
	}
	REQUIRE(table_names.size() == rows.size());
	REQUIRE(table_names == registered_names);

	idx_t pairs_checked = 0;
	for (idx_t rule = 0; rule < rows.size(); rule++) {
		for (idx_t other = 0; other < rows.size(); other++) {
			if (rule == other) {
				continue;
			}
			INFO("rule " << rows[rule].make_rule()->Name() << " against the shapes of "
			             << rows[other].make_rule()->Name());
			REQUIRE(!rows[other].shapes.empty());
			ExpectDeclines(rows[rule].make_rule, con, rows[other].shapes);
			pairs_checked++;
		}
	}
	// Every ordered pair of distinct rules.
	CHECK(pairs_checked == rows.size() * (rows.size() - 1));
}

//===--------------------------------------------------------------------===//
// Keyed plans
//===--------------------------------------------------------------------===//

// A reducer's `by` key is read into its part (DirectPart::by). S1 and R1 group by it, and their answer must equal the
// solver's on the same query.

//! Source columns: id, g (VARCHAR; rows 8 and 9 have a NULL g, which is in no group, so the keyed plans and the solver
//! both leave them ungrouped), w (DOUBLE), cap (INTEGER), flag (BOOLEAN). Within a group no two rows tie on w or on
//! w / cap, so each optimum is unique.
const char *KEYED_ROWS = "(VALUES (1, 'a', 5.0::DOUBLE, 2, TRUE), (2, 'a', 4.0::DOUBLE, 1, FALSE),"
                         " (3, 'a', 1.5::DOUBLE, 3, TRUE), (4, 'b', 3.0::DOUBLE, 2, FALSE),"
                         " (5, 'b', 6.0::DOUBLE, 1, TRUE), (6, 'c', 2.5::DOUBLE, 1, TRUE),"
                         " (7, 'c', 7.0::DOUBLE, 2, FALSE), (8, NULL, 4.5::DOUBLE, 2, FALSE),"
                         " (9, NULL, 3.5::DOUBLE, 1, FALSE)) t(id, g, w, cap, flag)";

string KeyedQuery(const string &declaration, const string &constraints, const string &objective,
                  const string &selected) {
	return "SELECT id, " + selected + " FROM (FROM " + string(KEYED_ROWS) + " DECIDE " + declaration + " SUCH THAT " +
	       constraints + " " + objective + ") q ORDER BY id";
}

duckdb::unique_ptr<MaterializedQueryResult> RunWithMode(Connection &con, const string &mode, const string &query) {
	REQUIRE_NO_FAIL(con.Query("SET decide_direct_solve='" + mode + "'"));
	return con.Query(query);
}

struct KeyedCase {
	string branch;
	//! The rule that reads the key (S1 or R1).
	string rule;
	string declaration;
	//! The constraints, with the key written where `{by}` stands.
	string constraints;
	string objective;
	string selected;
	string written_key;
};

string WithKey(const string &constraints, const string &key) {
	return StringUtil::Replace(constraints, "{by}", key);
}

TEST_CASE("S1 and R1 keyed plans answer as the solver does on the same `by` key", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	duckdb::vector<KeyedCase> cases;
	cases.push_back({"S1 counts per group", "S1_UNIFORM_MATROID", "x(BOOL)", "SUM(x){by} <= 1", "MAXIMIZE SUM(w*x)",
	                 "x", " by (g)"});
	// Fixed values and no lower bound: the plan counts the fixed rows per group but has no free count to keep.
	cases.push_back({"S1 per group with a fixed value and no lower bound", "S1_UNIFORM_MATROID", "x(BOOL)",
	                 "SUM(x){by} <= 2 AND x >= flag", "MAXIMIZE SUM(w*x)", "x", " by (g)"});
	cases.push_back({"R1 fills each group's budget by value per weight", "R1_CONTINUOUS_KNAPSACK", "x(REAL)",
	                 "x <= cap AND SUM(cap*x){by} <= 3", "MAXIMIZE SUM(w*x)", "ROUND(x, 9)", " by (g)"});
	cases.push_back({"R1 groups by two key columns", "R1_CONTINUOUS_KNAPSACK", "x(REAL)",
	                 "x <= cap AND SUM(cap*x){by} <= 2", "MAXIMIZE SUM(w*x)", "ROUND(x, 9)", " by (g, flag)"});
	// The second decision has no weight in the budget, so its rows spend nothing in any group.
	cases.push_back({"R1 per group beside a decision outside the budget", "R1_CONTINUOUS_KNAPSACK", "x(REAL), y(REAL)",
	                 "x <= cap AND y <= cap AND SUM(cap*x){by} <= 3", "MAXIMIZE SUM(w*x) + SUM(w*y)",
	                 "ROUND(x, 9), ROUND(y, 9)", " by (g)"});
	for (auto &keyed : cases) {
		INFO(keyed.branch);
		auto query = KeyedQuery(keyed.declaration, WithKey(keyed.constraints, keyed.written_key), keyed.objective,
		                        keyed.selected);
		auto solver = RunWithMode(con, "off", query);
		REQUIRE_NO_FAIL(*solver);
		auto direct = RunWithMode(con, "require", query);
		REQUIRE_NO_FAIL(*direct);
		CHECK(direct->ToString() == solver->ToString());
		auto plan = RunWithMode(con, "require", "EXPLAIN " + query);
		REQUIRE_NO_FAIL(*plan);
		CHECK(plan->ToString().find(keyed.rule) != string::npos);
	}
}

// The columns of a relation compare NULL as a value (D5), so a row whose column is NULL is still in its relation's
// group: each of the two rows of `t` below, joined with two rows of `u`, is a group of two rows with one pick.
TEST_CASE("S1 groups by a relation whose column is NULL as the solver does", "[decidb]") {
	DuckDB db(nullptr);
	Connection con(db);
	const string query =
	    "SELECT t.id, u.v, x FROM (VALUES (1, CAST(NULL AS VARCHAR), 5.0), (2, CAST(NULL AS VARCHAR), 4.0)) t(id, g, "
	    "w),"
	    " (VALUES (1), (2)) u(v) DECIDE x(BOOL) SUCH THAT SUM(x) by (t) <= 1 MAXIMIZE SUM(w * x + v * x) ORDER BY 1, 2";
	auto solver = RunWithMode(con, "off", query);
	REQUIRE_NO_FAIL(*solver);
	auto direct = RunWithMode(con, "require", query);
	REQUIRE_NO_FAIL(*direct);
	CHECK(direct->ToString() == solver->ToString());
	// Each group picks one row: two picks, not four.
	int32_t picks = 0;
	for (idx_t row = 0; row < direct->RowCount(); row++) {
		picks += direct->GetValue(2, row).GetValue<int32_t>();
	}
	CHECK(picks == 2);
}

} // namespace direct_decline_test
