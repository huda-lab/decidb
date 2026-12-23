#include "duckdb/optimizer/decide/direct/direct_rules.hpp"

#include <cmath>

#include "duckdb/optimizer/decide/direct/direct_bound_reader.hpp"
#include "duckdb/optimizer/decide/direct/direct_plan_fragments.hpp"
#include "duckdb/optimizer/decide/direct/direct_source_reader.hpp"
#include "duckdb/optimizer/decide/direct/direct_runtime_checks.hpp"
#include "duckdb/optimizer/decide/direct/direct_expression.hpp"
#include "duckdb/optimizer/optimizer.hpp"
#include "duckdb/planner/binder.hpp"

namespace duckdb {

//! Each rule keeps its helpers in its own named namespace: unity builds compile every rule file in one translation
//! unit, where two anonymous namespaces would merge and same-named helpers would collide.
namespace direct_a3_multilinear_box {

constexpr const char *RULE_NAME = "A3_MULTILINEAR_BOX";

//! Each row is answered by comparing the 2^k corners of its box, so k is capped (D1): four decisions are 16 corners.
constexpr idx_t MAX_DECISIONS = 4;

struct Decision {
	//! The decision's box before any per-row bound, finite at both ends: the per-row clauses only narrow it.
	double lower = 0.0;
	double upper = 0.0;
};

struct Condition final : DirectApplicabilityCondition {
	//! The objective as written, which a message names when a number the plan computes passes a DOUBLE (TOO_LARGE).
	DecideClauseRef objective_written;
	vector<Decision> decisions;
	vector<DirectBoundClause> clauses;
	//! Each part of the objective: its linear terms and constants (it holds no square), and its products.
	vector<DirectQuadraticPart> parts;
	vector<vector<DirectProductForm>> products;
};

//===--------------------------------------------------------------------===//
// Rule
//===--------------------------------------------------------------------===//

class Rule final : public DirectSolveRule {
public:
	const char *Name() const override {
		return RULE_NAME;
	}

	unique_ptr<DirectApplicabilityCondition> CheckCondition(const LogicalDecide &decide,
	                                                        ClientContext &context) const override {
		auto count = decide.bound.variables.size();
		if (count > MAX_DECISIONS || !DirectAreRowDecisions(decide, DirectDomain::REAL)) {
			return nullptr;
		}
		vector<DirectClause> clauses;
		DirectObjective objective;
		if (!DirectReadClauses(context, decide, clauses) || !DirectReadObjective(context, decide, objective)) {
			return nullptr;
		}
		for (auto &clause : clauses) {
			if (clause.Aggregate() || !clause.singleton_row || clause.When()) {
				return nullptr;
			}
		}
		auto condition = make_uniq<Condition>();
		condition->objective_written = objective.written;
		condition->decisions.resize(count);
		if (!ProveBounds(decide, clauses, context, *condition) ||
		    !ProveObjective(decide, objective, context, *condition)) {
			return nullptr;
		}
		// The rows are read once to validate them and once to answer.
		condition->source_reads = 2;
		return std::move(condition);
	}

	string Summary() const override {
		return "min/max SUM(c*x*y + c*x), l <= x <= u, each row's best box corner";
	}

	DirectSubstitute Apply(DirectSourceReader &reader, Optimizer &optimizer,
	                       const DirectApplicabilityCondition &candidate) const override;

private:
	bool ProveBounds(const LogicalDecide &decide, const vector<DirectClause> &clauses, ClientContext &context,
	                 Condition &condition) const;
	bool ProveObjective(const LogicalDecide &decide, const DirectObjective &objective, ClientContext &context,
	                    Condition &condition) const;
};

//! The box every row starts from must be finite: a corner with an infinite end has no value to compare, and the
//! objective may or may not improve without limit there. A clause that only narrows the box leaves it finite or empty;
//! one that replaces the default floor may replace it with -infinity, which no row says before the query runs.
bool Rule::ProveBounds(const LogicalDecide &decide, const vector<DirectClause> &clauses, ClientContext &context,
                       Condition &condition) const {
	DirectBoundReading reading;
	if (!DirectReadBounds(decide, clauses, context, reading)) {
		return false;
	}
	for (auto &clause : reading.clauses) {
		if (clause.lifts_floor) {
			return false;
		}
	}
	condition.clauses = std::move(reading.clauses);
	for (idx_t decision = 0; decision < condition.decisions.size(); decision++) {
		auto &box = reading.boxes[decision];
		if (!std::isfinite(box.lower) || !std::isfinite(box.upper)) {
			return false;
		}
		condition.decisions[decision].lower = box.lower;
		condition.decisions[decision].upper = box.upper;
	}
	return true;
}

//! Each part reads as linear terms, per-row constants and products of two decisions, on every row; the objective holds
//! at least one product (with none it is A1's).
bool Rule::ProveObjective(const LogicalDecide &decide, const DirectObjective &objective, ClientContext &context,
                          Condition &condition) const {
	idx_t products = 0;
	for (auto &part : objective.parts) {
		DirectQuadraticPart prepared;
		vector<DirectProductForm> part_products;
		if (!part.IsPlainSum() || !DirectReadLinearPart(decide, context, part, objective.written, prepared.linear) ||
		    !DirectObjectivePartKept(decide, part, prepared.kept) || prepared.kept) {
			return false;
		}
		for (auto &term : part.terms) {
			if (term.IsLinear()) {
				continue;
			}
			if (term.IsConstant()) {
				prepared.constants.emplace_back();
				if (!DirectReadConstantTerm(decide, term, objective.written, prepared.constants.back())) {
					return false;
				}
				continue;
			}
			part_products.emplace_back();
			if (!DirectReadProductTerm(decide, term, objective.written, part_products.back())) {
				return false;
			}
		}
		products += part_products.size();
		condition.parts.push_back(std::move(prepared));
		condition.products.push_back(std::move(part_products));
	}
	return products > 0;
}

//===--------------------------------------------------------------------===//
// Plan
//===--------------------------------------------------------------------===//

//! Builds the relational plan for one A3 problem whose condition holds, stage by stage. Each stage is one projection
//! that reads only the columns of the stage before it:
//!
//!   P1 raw values (every coefficient and bound)
//!   P2 per-clause bounds, each decision's linear coefficient, each product's oriented weight, and the check on every
//!      raw value
//!   P3 each decision's box
//!   P4 the objective at each of the 2^k corners of the box, and whether a box is empty
//!   P5 the least corner value
//!
//! The objective is linear in each decision with the others fixed, so a corner of the box is optimal
//! (definition.md § Correctness). Each decision then takes its end at the first corner whose value is the least.
//!
//! As in A1, one read runs P1-P5 into a verdict, `bool_and` of every row's checks, true or raising, and the reader
//! gates the second read on it (DirectSourceReader::Gate): that read runs P1-P5 again and releases each row as it
//! comes.
class PlanBuilder {
public:
	PlanBuilder(const Condition &condition_p, Optimizer &optimizer_p, const vector<ColumnBinding> &source_bindings_p,
	            const vector<LogicalType> &source_types_p)
	    : condition(condition_p), optimizer(optimizer_p), binder(optimizer_p.binder), calc(optimizer_p.context),
	      source_bindings(source_bindings_p), source_types(source_types_p),
	      corners(idx_t(1) << condition_p.decisions.size()) {
		D_ASSERT(source_bindings.size() == source_types.size());
	}

	//! One row: true when every row of `source` is valid, and otherwise the error of a row that is not.
	unique_ptr<LogicalOperator> BuildVerdict(unique_ptr<LogicalOperator> source) const {
		auto stages = RunStages(std::move(source));
		return DirectAllRowsValid(optimizer, std::move(stages.plan), ValidAnswers(stages.least));
	}

	//! The source columns and the answers, over a source the verdict has validated.
	DirectSubstitute Build(unique_ptr<LogicalOperator> source) const {
		auto stages = RunStages(std::move(source));
		DirectSubstitute substitute;
		for (idx_t d = 0; d < condition.decisions.size(); d++) {
			substitute.prunable_decisions.push_back(1);
		}
		for (idx_t i = 0; i < source_bindings.size() + condition.decisions.size(); i++) {
			substitute.slot_map.push_back(i);
		}
		DirectProjectionStage p6(binder.GenerateTableIndex());
		for (idx_t i = 0; i < source_bindings.size(); i++) {
			p6.Add(calc.Out(calc.Col(source_types[i], stages.passthrough[i])));
		}
		for (idx_t d = 0; d < condition.decisions.size(); d++) {
			p6.Add(calc.Out(Answer(stages.least, d)));
		}
		substitute.child = p6.Finish(std::move(stages.plan));
		substitute.pipelined = true;
		return substitute;
	}

private:
	//! The columns of one product in P1: its weight and each factor's slope and constant.
	struct ProductColumns {
		idx_t left = 0;
		idx_t right = 0;
		ColumnBinding k, left_w, left_t, right_w, right_t;
	};

	//! Columns of P1.
	struct Raw {
		vector<ColumnBinding> source;
		vector<DirectBoundColumns> clauses;
		vector<DirectQuadraticColumns> parts;
		vector<vector<ProductColumns>> products;
	};

	//! Columns of P2, and of P3 where `lower` and `upper` are each decision's box. A product's `k` is its weight
	//! oriented as a minimization.
	struct Values {
		vector<ColumnBinding> lower;
		vector<ColumnBinding> upper;
		vector<ExprPtr> floor;
		vector<ColumnBinding> b;
		vector<ProductColumns> products;
		ColumnBinding valid_data;
	};

	//! Columns of P4, and of P5 with `least`.
	struct Corners {
		vector<ColumnBinding> lower;
		vector<ColumnBinding> upper;
		vector<ColumnBinding> value;
		vector<ColumnBinding> infeasible;
		ColumnBinding valid_data;
		ColumnBinding least;
	};

	//! P1-P5 over a read: the plan, where each source column is in it, and the corners.
	struct Stages {
		unique_ptr<LogicalOperator> plan;
		vector<ColumnBinding> passthrough;
		Corners least;
	};

	Stages RunStages(unique_ptr<LogicalOperator> source) const {
		DirectProjectionStage p1(binder.GenerateTableIndex());
		vector<unique_ptr<Expression>> checks;
		Raw raw;
		LayoutRawValues(p1, checks, raw);
		Stages stages;
		stages.plan = p1.Finish(std::move(source));

		DirectProjectionStage p2(binder.GenerateTableIndex());
		auto passthrough = p2.Forward(raw.source, source_types);
		Values values;
		ComputeValues(p2, raw, checks, values);
		stages.plan = p2.Finish(std::move(stages.plan));

		DirectProjectionStage p3(binder.GenerateTableIndex());
		passthrough = p3.Forward(passthrough, source_types);
		Values box;
		ComputeBox(p3, values, box);
		stages.plan = p3.Finish(std::move(stages.plan));

		DirectProjectionStage p4(binder.GenerateTableIndex());
		passthrough = p4.Forward(passthrough, source_types);
		Corners corner_values;
		ComputeCorners(p4, box, corner_values);
		stages.plan = p4.Finish(std::move(stages.plan));

		DirectProjectionStage p5(binder.GenerateTableIndex());
		stages.passthrough = p5.Forward(passthrough, source_types);
		ComputeLeast(p5, corner_values, stages.least);
		stages.plan = p5.Finish(std::move(stages.plan));
		return stages;
	}

	const Condition &condition;
	Optimizer &optimizer;
	Binder &binder;
	ExpressionBuilder calc;
	vector<ColumnBinding> source_bindings;
	vector<LogicalType> source_types;
	idx_t corners;

	ExprPtr Double(ColumnBinding binding) const {
		return calc.Col(LogicalType::DOUBLE, binding);
	}

	//! A column carried unchanged to the next stage.
	ColumnBinding Carry(DirectProjectionStage &stage, ColumnBinding binding, const LogicalType &type) const {
		return stage.Add(calc.Out(calc.Col(type, binding)));
	}

	//! The end decision `d` takes at `corner`: bit `d` of the corner's number picks the upper end.
	ExprPtr End(const vector<ColumnBinding> &lower, const vector<ColumnBinding> &upper, idx_t corner, idx_t d) const {
		return Double((corner >> d) & 1 ? upper[d] : lower[d]);
	}

	//===------------------------------------------------------------------===//
	// P1: raw values
	//===------------------------------------------------------------------===//

	void LayoutRawValues(DirectProjectionStage &p1, vector<unique_ptr<Expression>> &checks, Raw &raw) const {
		for (idx_t i = 0; i < source_bindings.size(); i++) {
			raw.source.push_back(p1.Add(calc.Out(calc.Col(source_types[i], source_bindings[i]))));
		}
		raw.clauses =
		    DirectLayoutBoundClauses(optimizer, calc, p1, condition.clauses, source_bindings, nullptr, checks);
		auto checked = [&](const vector<DirectSignedValue> &values, const DecideNumberNames &names) {
			if (values.empty()) {
				return p1.Add(calc.Out(calc.Num(0.0)));
			}
			auto binding = p1.Add(calc.Out(calc.Wrap(DirectSumOf(optimizer, values))));
			if (auto check = DirectCheckNumber(optimizer, binding, names, values)) {
				checks.push_back(std::move(check));
			}
			return binding;
		};
		for (idx_t p = 0; p < condition.parts.size(); p++) {
			raw.parts.push_back(DirectLayoutQuadraticPart(
			    optimizer, calc, p1, condition.parts[p], condition.decisions.size(), source_bindings, nullptr, checks));
			raw.products.emplace_back();
			for (auto &product : condition.products[p]) {
				ProductColumns laid;
				laid.left = product.left.decision;
				laid.right = product.right.decision;
				laid.k = checked(product.weight, product.weight_names);
				laid.left_w = checked(product.left.linear, product.left.linear_names);
				laid.left_t = checked(product.left.constant, product.left.constant_names);
				laid.right_w = checked(product.right.linear, product.right.linear_names);
				laid.right_t = checked(product.right.constant, product.right.constant_names);
				raw.products.back().push_back(laid);
			}
		}
	}

	//===------------------------------------------------------------------===//
	// P2: per-clause bounds, linear coefficients, oriented weights, raw-value checks
	//===------------------------------------------------------------------===//

	void ComputeValues(DirectProjectionStage &p2, const Raw &raw, vector<unique_ptr<Expression>> &checks,
	                   Values &values) const {
		for (idx_t j = 0; j < condition.clauses.size(); j++) {
			ExprPtr lower, upper;
			DirectClauseBounds(calc, raw.clauses[j], lower, upper);
			values.lower.push_back(p2.Add(calc.Out(lower)));
			values.upper.push_back(p2.Add(calc.Out(upper)));
		}
		for (idx_t d = 0; d < condition.decisions.size(); d++) {
			// No clause lowers the static floor (ProveBounds).
			values.floor.push_back(calc.Num(condition.decisions[d].lower));
			auto sum = DirectFoldQuadratic(optimizer, calc, condition.parts, raw.parts, d);
			// The linear coefficient the parts' like terms merge into. Each part was checked before, so past a DOUBLE
			// it names the objective.
			if (sum.linear) {
				checks.push_back(DirectRaiseTooLarge(optimizer, sum.linear, condition.objective_written));
			}
			values.b.push_back(p2.Add(calc.Out(sum.b)));
		}
		for (idx_t p = 0; p < condition.parts.size(); p++) {
			auto &linear = condition.parts[p].linear;
			for (auto laid : raw.products[p]) {
				auto k = calc.Wrap(DirectScaledTerm(optimizer, calc.Out(Double(laid.k)), linear.sign, linear.factor));
				checks.push_back(DirectRaiseTooLarge(optimizer, k, condition.objective_written));
				laid.k = p2.Add(calc.Out(k));
				laid.left_w = Carry(p2, laid.left_w, LogicalType::DOUBLE);
				laid.left_t = Carry(p2, laid.left_t, LogicalType::DOUBLE);
				laid.right_w = Carry(p2, laid.right_w, LogicalType::DOUBLE);
				laid.right_t = Carry(p2, laid.right_t, LogicalType::DOUBLE);
				values.products.push_back(laid);
			}
		}
		// Every check is true or raises; a row passes when all of them do.
		values.valid_data = p2.Add(DirectAllHold(calc, std::move(checks)));
	}

	//===------------------------------------------------------------------===//
	// P3: each decision's box
	//===------------------------------------------------------------------===//

	void ComputeBox(DirectProjectionStage &p3, const Values &values, Values &box) const {
		for (idx_t d = 0; d < condition.decisions.size(); d++) {
			ExprPtr lower, upper;
			DirectDecisionRowBox(calc, condition.clauses, values.lower, values.upper, d, values.floor[d],
			                     condition.decisions[d].upper, lower, upper);
			box.lower.push_back(p3.Add(calc.Out(lower)));
			box.upper.push_back(p3.Add(calc.Out(upper)));
			box.b.push_back(Carry(p3, values.b[d], LogicalType::DOUBLE));
		}
		for (auto laid : values.products) {
			laid.k = Carry(p3, laid.k, LogicalType::DOUBLE);
			laid.left_w = Carry(p3, laid.left_w, LogicalType::DOUBLE);
			laid.left_t = Carry(p3, laid.left_t, LogicalType::DOUBLE);
			laid.right_w = Carry(p3, laid.right_w, LogicalType::DOUBLE);
			laid.right_t = Carry(p3, laid.right_t, LogicalType::DOUBLE);
			box.products.push_back(laid);
		}
		box.valid_data = Carry(p3, values.valid_data, LogicalType::BOOLEAN);
	}

	//===------------------------------------------------------------------===//
	// P4: the objective at every corner
	//===------------------------------------------------------------------===//

	void ComputeCorners(DirectProjectionStage &p4, const Values &box, Corners &columns) const {
		auto at = [&](idx_t corner, idx_t d) {
			return End(box.lower, box.upper, corner, d);
		};
		for (idx_t corner = 0; corner < corners; corner++) {
			vector<ExprPtr> terms;
			for (idx_t d = 0; d < condition.decisions.size(); d++) {
				terms.push_back(calc.Mul(Double(box.b[d]), at(corner, d)));
			}
			for (auto &laid : box.products) {
				auto left = calc.Add(calc.Mul(Double(laid.left_w), at(corner, laid.left)), Double(laid.left_t));
				auto right = calc.Add(calc.Mul(Double(laid.right_w), at(corner, laid.right)), Double(laid.right_t));
				terms.push_back(calc.Mul(Double(laid.k), calc.Mul(left, right)));
			}
			auto value = terms[0];
			for (idx_t i = 1; i < terms.size(); i++) {
				value = calc.Add(value, terms[i]);
			}
			columns.value.push_back(p4.Add(calc.Out(value)));
		}
		for (idx_t d = 0; d < condition.decisions.size(); d++) {
			columns.lower.push_back(Carry(p4, box.lower[d], LogicalType::DOUBLE));
			columns.upper.push_back(Carry(p4, box.upper[d], LogicalType::DOUBLE));
			// No row holds when the box is empty; the answer is then never read.
			columns.infeasible.push_back(
			    p4.Add(calc.Out(DirectBoxIsEmpty(calc, Double(box.lower[d]), Double(box.upper[d])))));
		}
		columns.valid_data = Carry(p4, box.valid_data, LogicalType::BOOLEAN);
	}

	//===------------------------------------------------------------------===//
	// P5: the least corner value
	//===------------------------------------------------------------------===//

	void ComputeLeast(DirectProjectionStage &p5, const Corners &corner_values, Corners &least) const {
		vector<ExprPtr> values;
		for (auto &binding : corner_values.value) {
			least.value.push_back(Carry(p5, binding, LogicalType::DOUBLE));
			values.push_back(Double(binding));
		}
		for (idx_t d = 0; d < condition.decisions.size(); d++) {
			least.lower.push_back(Carry(p5, corner_values.lower[d], LogicalType::DOUBLE));
			least.upper.push_back(Carry(p5, corner_values.upper[d], LogicalType::DOUBLE));
			least.infeasible.push_back(Carry(p5, corner_values.infeasible[d], LogicalType::BOOLEAN));
		}
		least.valid_data = Carry(p5, corner_values.valid_data, LogicalType::BOOLEAN);
		least.least = p5.Add(calc.Out(calc.Min(values)));
	}

	//! Decision `d`'s end at the first corner whose value is the least. A tie between corners may take any of them
	//! (architecture/policy.md). Adding 0.0 turns an end of -0.0 into 0.0.
	ExprPtr Answer(const Corners &columns, idx_t d) const {
		auto least = Double(columns.least);
		auto chosen = End(columns.lower, columns.upper, corners - 1, d);
		for (idx_t corner = corners - 1; corner-- > 0;) {
			auto is_least = calc.Cmp(ExpressionType::COMPARE_EQUAL, Double(columns.value[corner]), least);
			chosen = calc.If(is_least, End(columns.lower, columns.upper, corner, d), chosen);
		}
		return calc.Add(chosen, calc.Num(0.0));
	}

	//! The condition every row must meet. It is true, or the row raises the error that applies: a raw value (checked
	//! in P2 and folded into `valid_data`), an empty box, or a corner value past a DOUBLE.
	unique_ptr<Expression> ValidAnswers(const Corners &columns) const {
		vector<unique_ptr<Expression>> checks;
		checks.push_back(calc.Out(calc.Col(LogicalType::BOOLEAN, columns.valid_data)));
		for (auto &infeasible : columns.infeasible) {
			checks.push_back(DirectRaiseIf(calc, calc.Out(calc.Col(LogicalType::BOOLEAN, infeasible)),
			                               DirectInfeasibleErrorPredicate(optimizer)));
		}
		for (auto &value : columns.value) {
			checks.push_back(DirectRaiseTooLarge(optimizer, Double(value), condition.objective_written));
		}
		return DirectAllHold(calc, std::move(checks));
	}
};

DirectSubstitute Rule::Apply(DirectSourceReader &reader, Optimizer &optimizer,
                             const DirectApplicabilityCondition &candidate) const {
	auto &condition = static_cast<const Condition &>(candidate);
	PlanBuilder plan_builder(condition, optimizer, reader.SourceBindings(), reader.SourceTypes());
	// Verify, then stream: the verdict is read first, and every read after it waits for it.
	reader.Gate(DirectBuildOverRead(reader, reader.ReadSource(), [&](unique_ptr<LogicalOperator> rows) {
		return plan_builder.BuildVerdict(std::move(rows));
	}));
	return DirectBuildOverOneRead(
	    reader, [&](unique_ptr<LogicalOperator> rows) { return plan_builder.Build(std::move(rows)); });
}

} // namespace direct_a3_multilinear_box

unique_ptr<DirectSolveRule> MakeA3MultilinearBoxRule() {
	return make_uniq<direct_a3_multilinear_box::Rule>();
}

} // namespace duckdb
