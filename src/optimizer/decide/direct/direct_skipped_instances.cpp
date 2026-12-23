#include "duckdb/optimizer/decide/direct/direct_skipped_instances.hpp"

#include "duckdb/optimizer/decide/direct/direct_expression.hpp"
#include "duckdb/optimizer/decide/direct/direct_plan_fragments.hpp"
#include "duckdb/optimizer/decide/direct/direct_source_reader.hpp"
#include "duckdb/optimizer/optimizer.hpp"
#include "duckdb/planner/binder.hpp"
#include "duckdb/planner/decide/decide_canonicalizer.hpp"
#include "duckdb/planner/expression/bound_case_expression.hpp"
#include "duckdb/planner/expression/bound_columnref_expression.hpp"
#include "duckdb/planner/expression/bound_decide_null_test_expression.hpp"
#include "duckdb/planner/expression/bound_operator_expression.hpp"
#include "duckdb/planner/expression/bound_window_expression.hpp"
#include "duckdb/planner/expression_iterator.hpp"
#include "duckdb/planner/operator/decide/logical_decide.hpp"
#include "duckdb/planner/operator/logical_aggregate.hpp"
#include "duckdb/planner/operator/logical_cross_product.hpp"
#include "duckdb/planner/operator/logical_filter.hpp"
#include "duckdb/planner/operator/logical_projection.hpp"
#include "duckdb/planner/operator/logical_window.hpp"

#include <algorithm>

namespace duckdb {

static bool MayBeNull(ClientContext &context, const DirectSourceFacts &source, const Expression &expr);

//! Leaves each bound reducer's value in `expr` without the test that its row is in a group of the reducer's key
//! (RhsBoundRewriter::InKey) where the key holds no NULL, so that every row is.
static void DropKeyTests(ClientContext &context, const DirectSourceFacts &source, unique_ptr<Expression> &expr) {
	ExpressionIterator::EnumerateChildren(
	    *expr, [&](unique_ptr<Expression> &child) { DropKeyTests(context, source, child); });
	if (expr->GetExpressionClass() != ExpressionClass::BOUND_CASE) {
		return;
	}
	auto &check = expr->Cast<BoundCaseExpression>().case_checks[0];
	if (check.when_expr->GetExpressionClass() != ExpressionClass::BOUND_DECIDE_NULL_TEST) {
		return;
	}
	auto &test = check.when_expr->Cast<BoundDecideNullTestExpression>().test->Cast<BoundOperatorExpression>();
	if (!MayBeNull(context, source, *test.children[0])) {
		auto value = std::move(check.then_expr);
		expr = std::move(value);
	}
}

//! Whether some row may hold a NULL in `written`: it is NULL only from its columns, and one of them may be.
static bool MayBeNull(ClientContext &context, const DirectSourceFacts &source, const Expression &written) {
	auto expr = written.Copy();
	DropKeyTests(context, source, expr);
	std::function<bool(const Expression &)> reads_nullable = [&](const Expression &part) {
		if (part.GetExpressionClass() == ExpressionClass::BOUND_COLUMN_REF) {
			return !source.HoldsNoNull(part.Cast<BoundColumnRefExpression>().binding);
		}
		bool nullable = false;
		ExpressionIterator::EnumerateChildren(
		    part, [&](const Expression &child) { nullable = nullable || reads_nullable(child); });
		return nullable;
	};
	return !DecideNullOnlyFromColumns(context, *expr) || reads_nullable(*expr);
}

//! Whether `expr` reads the bound reducer whose value `column` holds, at any depth.
static bool ReadsReducer(const ColumnBinding &column, const Expression &expr) {
	if (expr.GetExpressionClass() == ExpressionClass::BOUND_COLUMN_REF) {
		return expr.Cast<BoundColumnRefExpression>().binding == column;
	}
	bool reads = false;
	ExpressionIterator::EnumerateChildren(
	    expr, [&](const Expression &child) { reads = reads || ReadsReducer(column, child); });
	return reads;
}

//! Whether a reducer that reads the rows `reads` keeps (null for every row) reads every row a clause's `when` keeps
//! (null likewise), so that its group holds the row the clause reads it at.
static bool ReadsEveryKeptRow(const ExpressionBuilder &calc, const Expression *reads, const Expression *when) {
	return !reads || (when && reads->Equals(*DecideActiveWhen(calc, when)));
}

//===--------------------------------------------------------------------===//
// Reading the clauses
//===--------------------------------------------------------------------===//

DirectSkippedInstances::DirectSkippedInstances(ClientContext &context, const LogicalDecide &decide) {
	const DirectSourceFacts source_facts(context, decide, true);
	const ExpressionBuilder calc(context);
	auto copy = [](const Expression *expr) {
		return expr ? expr->Copy() : nullptr;
	};
	for (auto &record : decide.bound.bound_aggregates) {
		BoundReducer reducer;
		reducer.column = record.column;
		reducer.when = copy(record.reads.get());
		if (!DirectReadKey(decide, record.key, reducer.key)) {
			throw InternalException("Direct solve took a bound whose key it cannot read");
		}
		for (idx_t i = 0; i < bound_reducers.size(); i++) {
			for (auto &argument : record.arguments) {
				if (ReadsReducer(bound_reducers[i].column, *argument)) {
					reducer.inner.push_back(i);
					break;
				}
			}
		}
		bound_reducers.push_back(std::move(reducer));
	}
	//! What holds no NULL on the rows `when` keeps: the source's facts, and each bound reducer whose group holds the
	//! row that reads it and whose values and classes hold none, since every reducer over data has a value over one
	//! that is not NULL. A row in no group is told by the test around the value (DropKeyTests). An inner reducer
	//! stands before the one that reads it.
	auto facts_under = [&](const Expression *when) {
		DirectSourceFacts facts(source_facts);
		for (auto &record : decide.bound.bound_aggregates) {
			vector<DirectKeyElement> classes;
			if (!DirectReadKey(decide, record.class_key, classes)) {
				throw InternalException("Direct solve took a bound whose key it cannot read");
			}
			bool has_value = ReadsEveryKeptRow(calc, record.reads.get(), when);
			for (auto &element : classes) {
				has_value = has_value && !(element.no_group && MayBeNull(context, facts, *element.grouping));
			}
			for (auto &argument : record.arguments) {
				has_value = has_value && !MayBeNull(context, facts, *argument);
			}
			if (has_value) {
				facts.not_null.push_back(record.column);
			}
		}
		return facts;
	};
	vector<DirectClause> read;
	if (!DirectReadClauses(context, decide, read)) {
		throw InternalException("Direct solve took a clause it cannot read");
	}
	std::map<idx_t, Clause> written;
	for (auto &clause : read) {
		Comparison comparison;
		comparison.when = copy(clause.When());
		const auto source = facts_under(comparison.when.get());
		auto add = [&](const Expression &value) {
			if (MayBeNull(context, source, value)) {
				comparison.data.push_back(value.Copy());
			}
		};
		//! What a term outside the reducers reads: its coefficients, and the keys of its decisions, whose NULL leaves
		//! the row none.
		auto add_decision = [&](idx_t decision) {
			if (decision == DConstants::INVALID_INDEX) {
				return;
			}
			auto &scope = decide.bound.variable_scopes[decision];
			if (scope.scope != DecideVarScope::KEYED) {
				return;
			}
			auto &keyed = decide.bound.keyed_scopes[scope.keyed_scope_idx];
			for (auto &element : DecideKeyElements(decide.bound.keys, keyed.key)) {
				if (element.null_mode == DecideKeyNullMode::NO_GROUP) {
					add(*element.expression);
				}
			}
		};
		std::function<void(const DecideSplitTerm &)> add_term = [&](const DecideSplitTerm &term) {
			if (term.coefficient) {
				add(*term.coefficient);
			}
			add_decision(term.var_a);
			for (auto &factor : term.factors) {
				for (auto &part : factor.form) {
					add_term(part);
				}
			}
			for (auto &inner : term.inner) {
				add_term(inner);
			}
		};
		add(clause.Rhs());
		const auto id = WrittenClauseId(decide.bound.constraint_sources, clause.clause.origin.source_clause_id);
		auto &as_written = written[id];
		const bool first = as_written.text.empty();
		if (first) {
			as_written.text = QuoteWrittenClause(decide.bound.constraint_sources, id, decide.bound.source_text);
			as_written.aggregate = clause.Aggregate();
			for (auto &element : clause.classes) {
				as_written.classes.push_back(element.Copy());
			}
		}
		if (!as_written.aggregate) {
			AddFields(context, decide, *clause.clause.body, as_written);
		}
		bool loses = false;
		for (auto &part : clause.lhs) {
			if (part.scale) {
				add(*part.scale);
			}
			if (!part.reduced) {
				for (auto &term : part.terms) {
					add_term(term);
				}
				continue;
			}
			Reducer reducer;
			reducer.when = copy(part.when.get());
			for (auto &test : part.null_tests) {
				auto &value = *test->Cast<BoundOperatorExpression>().children[0];
				if (MayBeNull(context, source, value)) {
					reducer.tests.push_back(test->Copy());
				}
			}
			vector<DirectKeyElement> qualifier;
			if (part.qualifier != DConstants::INVALID_INDEX &&
			    !DirectReadKey(decide, decide.bound.keyed_scopes[part.qualifier].key, qualifier)) {
				throw InternalException("Direct solve took a reducer whose key it cannot read");
			}
			for (auto &element : qualifier) {
				if (element.no_group && MayBeNull(context, source, *element.grouping)) {
					reducer.tests.push_back(MakeDecideNullTest(element.grouping->Copy()));
				}
			}
			loses = loses || !reducer.tests.empty();
			comparison.reducers.push_back(std::move(reducer));
			if (as_written.by.empty()) {
				for (auto &element : part.by) {
					as_written.by.push_back(element.Copy());
				}
			}
		}
		// A class whose rows are in no group of the `by` key holds an instance with no value.
		for (auto &element : as_written.by) {
			loses = loses || (!as_written.classes.empty() && element.no_group &&
			                  MayBeNull(context, source, *element.grouping));
		}
		if (loses || !comparison.data.empty()) {
			as_written.comparisons.push_back(std::move(comparison));
		}
	}
	for (auto &entry : written) {
		if (!entry.second.comparisons.empty()) {
			clauses.push_back(std::move(entry.second));
		}
	}
}

void DirectSkippedInstances::AddFields(ClientContext &context, const LogicalDecide &decide,
                                       const Expression &comparison, Clause &clause) {
	const DecideCanonicalizer canonicalizer(context, decide.decide_index, decide.bound);
	vector<DecideSignatureField> fields;
	canonicalizer.CollectSignatureFields(comparison, DConstants::INVALID_INDEX, fields);
	const ExpressionBuilder calc(context);
	clause.shared = true;
	for (auto &field : fields) {
		if (field.kind == DecideSignatureFieldKind::DECISION) {
			auto &scope = decide.bound.variable_scopes[field.decision];
			if (scope.scope == DecideVarScope::ROW) {
				clause.shared = false;
				return;
			}
			vector<DirectKeyElement> key;
			if (scope.scope == DecideVarScope::KEYED &&
			    !DirectReadKey(decide, decide.bound.keyed_scopes[scope.keyed_scope_idx].key, key)) {
				throw InternalException("Direct solve took a decision whose key it cannot read");
			}
			// The rows on which a NULL in the key leaves the decision none read the same absent one.
			vector<ExprPtr> nulls;
			for (auto &element : key) {
				if (element.no_group) {
					nulls.push_back(calc.IsNull(calc.Of(*element.grouping)));
				}
			}
			const auto none = calc.Any(nulls);
			for (auto &element : key) {
				auto value = calc.Of(*element.grouping);
				clause.fields.push_back(calc.Out(calc.If(none, calc.Constant(Value(value->return_type)), value)));
			}
			continue;
		}
		D_ASSERT(field.kind == DecideSignatureFieldKind::VALUE);
		// A bound reducer's value is told apart by its key, whatever it holds.
		auto reducer = std::find_if(bound_reducers.begin(), bound_reducers.end(), [&](const BoundReducer &bound) {
			return field.value->GetExpressionClass() == ExpressionClass::BOUND_COLUMN_REF &&
			       field.value->Cast<BoundColumnRefExpression>().binding == bound.column;
		});
		if (reducer == bound_reducers.end()) {
			clause.fields.push_back(std::move(field.value));
			continue;
		}
		for (auto &element : reducer->key) {
			clause.fields.push_back(element.grouping->Copy());
		}
	}
}

//===--------------------------------------------------------------------===//
// Counting
//===--------------------------------------------------------------------===//

//! The one-row counts of the clauses, each over reads of the source, joined into one row.
class DirectSkippedInstances::Plan {
public:
	Plan(const DirectSkippedInstances &instances_p, Optimizer &optimizer_p, DirectSourceReader &reader_p)
	    : instances(instances_p), optimizer(optimizer_p), reader(reader_p), calc(optimizer_p.context) {
	}

	unique_ptr<LogicalOperator> Verdict() {
		vector<ExprPtr> arguments;
		vector<const Clause *> by_row;
		for (auto &clause : instances.clauses) {
			if (clause.PerRow()) {
				by_row.push_back(&clause);
			}
		}
		if (!by_row.empty()) {
			CountRows(by_row, arguments);
		}
		for (auto &clause : instances.clauses) {
			if (!clause.PerRow()) {
				arguments.push_back(calc.Constant(Value(clause.text)));
				arguments.push_back(clause.shared ? CountShared(clause) : CountGroups(clause));
			}
		}
		vector<unique_ptr<Expression>> columns;
		columns.push_back(calc.Out(calc.Fn("__internal_decide_warn_skipped", arguments)));
		auto verdict = make_uniq<LogicalProjection>(optimizer.binder.GenerateTableIndex(), std::move(columns));
		verdict->children.push_back(std::move(counts));
		return std::move(verdict);
	}

private:
	const DirectSkippedInstances &instances;
	Optimizer &optimizer;
	DirectSourceReader &reader;
	ExpressionBuilder calc;
	//! The counts made so far, side by side in one row.
	unique_ptr<LogicalOperator> counts;
	//! The read being counted: its rows, its table index, and whether each bound reducer has no value there by design
	//! (null where it always has one).
	unique_ptr<LogicalOperator> rows;
	idx_t read_index = DConstants::INVALID_INDEX;
	vector<ExprPtr> empty_by_design;

	//! An expression over the source, re-pointed at the read.
	ExprPtr Over(const Expression &expr) const {
		return calc.Wrap(DirectOverProjection(expr, reader.SourceBindings(), read_index));
	}
	//! Whether `when` keeps the row (null: every row does).
	ExprPtr Keeps(const unique_ptr<Expression> &when) const {
		return when ? calc.And(Over(*when), calc.Bool(true)) : calc.Bool(true);
	}
	//! Whether a NULL puts the row in no group of `key`.
	ExprPtr InNoGroup(const vector<DirectKeyElement> &key) const {
		vector<ExprPtr> nulls;
		for (auto &element : key) {
			if (element.no_group) {
				nulls.push_back(calc.IsNull(Over(*element.grouping)));
			}
		}
		return calc.Any(nulls);
	}
	//! Whether something the comparison reads outside its reducers is NULL.
	ExprPtr ReadsNull(const Comparison &comparison) const {
		vector<ExprPtr> nulls;
		for (auto &value : comparison.data) {
			nulls.push_back(calc.IsNull(Over(*value)));
		}
		return calc.Any(nulls);
	}
	//! Whether a bound reducer the comparison reads has no value by design.
	ExprPtr ByDesign(const Comparison &comparison) const {
		vector<ExprPtr> empty;
		for (idx_t i = 0; i < empty_by_design.size(); i++) {
			for (auto &value : comparison.data) {
				if (empty_by_design[i] && Reads(i, *value)) {
					empty.push_back(empty_by_design[i]);
					break;
				}
			}
		}
		return calc.Any(empty);
	}
	bool Reads(idx_t reducer, const Expression &expr) const {
		return ReadsReducer(instances.bound_reducers[reducer].column, expr);
	}

	//! Takes a new read of the source, for clauses whose comparisons `read` lists: a window per bound reducer they
	//! read whose `when` can keep no row of its group.
	void Read(const vector<const Comparison *> &read) {
		auto source = reader.ReadSource();
		rows = std::move(source.plan);
		read_index = source.table_index;
		auto &reducers = instances.bound_reducers;
		vector<bool> needed(reducers.size(), false);
		//! Whether a comparison that reads the reducer keeps a row its `when` may not.
		vector<bool> own_when(reducers.size(), false);
		for (auto comparison : read) {
			vector<bool> reads(reducers.size(), false);
			for (idx_t i = reducers.size(); i > 0; i--) {
				const auto at = i - 1;
				for (auto &value : comparison->data) {
					reads[at] = reads[at] || Reads(at, *value);
				}
				if (!reads[at]) {
					continue;
				}
				needed[at] = true;
				own_when[at] =
				    own_when[at] || !ReadsEveryKeptRow(calc, reducers[at].when.get(), comparison->when.get());
				for (auto inner : reducers[at].inner) {
					reads[inner] = true;
				}
			}
		}
		empty_by_design.assign(reducers.size(), nullptr);
		for (idx_t i = 0; i < reducers.size(); i++) {
			vector<ExprPtr> inner_empty;
			for (auto inner : reducers[i].inner) {
				if (empty_by_design[inner]) {
					inner_empty.push_back(empty_by_design[inner]);
				}
			}
			if (!needed[i] || (!own_when[i] && inner_empty.empty())) {
				continue;
			}
			auto holds = calc.And(Keeps(reducers[i].when), calc.Not(calc.Any(inner_empty)));
			auto reached = DirectWindowExtremum(optimizer, "bool_or", calc.Out(holds));
			for (auto &element : reducers[i].key) {
				reached->partitions.push_back(calc.Out(Over(*element.grouping)));
			}
			auto window = make_uniq<LogicalWindow>(optimizer.binder.GenerateTableIndex());
			const auto value = calc.Col(LogicalType::BOOLEAN, ColumnBinding(window->window_index, 0));
			window->expressions.push_back(std::move(reached));
			window->children.push_back(std::move(rows));
			rows = std::move(window);
			empty_by_design[i] = calc.And(calc.Not(InNoGroup(reducers[i].key)), calc.Not(value));
		}
	}

	void Filter(const ExprPtr &kept) {
		auto filter = make_uniq<LogicalFilter>(calc.Out(kept));
		filter->children.push_back(std::move(rows));
		rows = std::move(filter);
	}

	//! COUNT of the rows where `condition` holds.
	unique_ptr<Expression> CountWhere(const ExprPtr &condition) const {
		return DirectHashAggregate(optimizer, calc, "count",
		                           calc.If(condition, calc.Constant(Value::INTEGER(1)),
		                                   calc.Constant(Value(LogicalType::INTEGER))));
	}

	//! Sets a one-row aggregate of `rows` beside the counts made so far; returns its table index.
	idx_t AddCounts(vector<unique_ptr<Expression>> aggregates) {
		auto counted = DirectAggregateOver(optimizer, std::move(rows), {}, std::move(aggregates));
		const auto index = counted->aggregate_index;
		counts = counts ? LogicalCrossProduct::Create(std::move(counts), std::move(counted)) : std::move(counted);
		return index;
	}

	//! Whether one of a row constraint's comparisons keeps the row and has no value there, for missing data.
	ExprPtr Skips(const Clause &clause) const {
		vector<ExprPtr> either;
		for (auto &comparison : clause.comparisons) {
			auto missing = calc.And(ReadsNull(comparison), calc.Not(ByDesign(comparison)));
			either.push_back(comparison.when ? calc.And(Over(*comparison.when), missing) : missing);
		}
		return calc.Any(either);
	}

	//! A row constraint that reads no per-row decision: each instance among the rows it skips.
	ExprPtr CountShared(const Clause &clause) {
		vector<const Comparison *> comparisons;
		for (auto &comparison : clause.comparisons) {
			comparisons.push_back(&comparison);
		}
		Read(comparisons);
		Filter(Skips(clause));
		DirectAggregateStage instances_of(optimizer.binder);
		for (auto &field : clause.fields) {
			instances_of.Group(calc.Out(Over(*field)));
		}
		// With no field the clause is one instance, which holds a row or is not there: NULL over no rows.
		auto holds = calc.Col(LogicalType::BOOLEAN,
		                      instances_of.Add(DirectHashAggregate(optimizer, calc, "bool_or", calc.Bool(true))));
		rows = instances_of.Finish(std::move(rows));
		vector<unique_ptr<Expression>> aggregates;
		aggregates.push_back(CountWhere(holds));
		return calc.Col(LogicalType::BIGINT, ColumnBinding(AddCounts(std::move(aggregates)), 0));
	}

	//! The other row constraints, counted together over one read.
	void CountRows(const vector<const Clause *> &by_row, vector<ExprPtr> &arguments) {
		vector<const Comparison *> comparisons;
		for (auto clause : by_row) {
			for (auto &comparison : clause->comparisons) {
				comparisons.push_back(&comparison);
			}
		}
		Read(comparisons);
		vector<ExprPtr> skipped;
		vector<unique_ptr<Expression>> aggregates;
		for (auto clause : by_row) {
			skipped.push_back(Skips(*clause));
			aggregates.push_back(CountWhere(skipped.back()));
		}
		Filter(calc.Any(skipped));
		const auto index = AddCounts(std::move(aggregates));
		for (idx_t i = 0; i < by_row.size(); i++) {
			arguments.push_back(calc.Constant(Value(by_row[i]->text)));
			arguments.push_back(calc.Col(LogicalType::BIGINT, ColumnBinding(index, i)));
		}
	}

	//! A constraint over reducers: each group of its `by` key one of its comparisons leaves with no value, and under
	//! `per K:` each class of K whose rows are in no group.
	ExprPtr CountGroups(const Clause &clause) {
		vector<const Comparison *> comparisons;
		// The comparisons of one clause share its `when`.
		auto &when = clause.comparisons[0].when;
		bool reducers_lose = false;
		for (auto &comparison : clause.comparisons) {
			comparisons.push_back(&comparison);
			for (auto &reducer : comparison.reducers) {
				reducers_lose = reducers_lose || !reducer.tests.empty() || reducer.when;
			}
		}
		Read(comparisons);
		Filter(calc.And(Keeps(when), calc.Not(InNoGroup(clause.by))));
		vector<ExprPtr> any_null;
		for (auto &comparison : clause.comparisons) {
			any_null.push_back(ReadsNull(comparison));
		}
		if (!reducers_lose) {
			// What stands outside the reducers has one value in a group, so the rows with a NULL are the groups
			// skipped.
			Filter(calc.Any(any_null));
		}
		vector<ExprPtr> keys;
		for (auto &element : clause.by) {
			keys.push_back(Over(*element.grouping));
		}
		DirectAggregateStage groups(optimizer.binder);
		for (auto &key : keys) {
			groups.Group(calc.Out(key));
		}
		auto any_row = [&](const ExprPtr &condition) {
			auto column = groups.Add(DirectHashAggregate(optimizer, calc, "bool_or", condition));
			return calc.Col(LogicalType::BOOLEAN, column);
		};
		vector<ExprPtr> missing;
		for (idx_t c = 0; c < clause.comparisons.size(); c++) {
			auto &comparison = clause.comparisons[c];
			vector<ExprPtr> skips {any_row(any_null[c])};
			auto by_data = any_row(calc.Not(ByDesign(comparison)));
			for (auto &reducer : comparison.reducers) {
				auto kept = Keeps(reducer.when);
				if (reducer.when) {
					by_data = calc.And(by_data, any_row(kept));
				}
				if (reducer.tests.empty()) {
					continue;
				}
				auto member = kept;
				for (auto &test : reducer.tests) {
					member = calc.And(member, Over(*test));
				}
				skips.push_back(calc.Not(any_row(member)));
			}
			missing.push_back(calc.And(by_data, calc.Any(skips)));
		}
		auto counted = calc.Any(missing);
		if (!clause.classes.empty()) {
			counted = calc.And(any_row(calc.Not(InNoGroup(clause.classes))), counted);
		}
		rows = groups.Finish(std::move(rows));
		vector<unique_ptr<Expression>> aggregates;
		aggregates.push_back(CountWhere(counted));
		auto count = calc.Col(LogicalType::BIGINT, ColumnBinding(AddCounts(std::move(aggregates)), 0));
		if (!clause.CountsClasses()) {
			return count;
		}
		Read({});
		Filter(calc.And(Keeps(when), calc.Not(InNoGroup(clause.classes))));
		DirectAggregateStage classes(optimizer.binder);
		for (auto &element : clause.classes) {
			classes.Group(calc.Out(Over(*element.grouping)));
		}
		auto reaches = calc.Col(LogicalType::BOOLEAN, classes.Add(DirectHashAggregate(
		                                                  optimizer, calc, "bool_or", calc.Not(InNoGroup(clause.by)))));
		rows = classes.Finish(std::move(rows));
		vector<unique_ptr<Expression>> classes_counted;
		classes_counted.push_back(CountWhere(calc.Not(reaches)));
		return calc.Add(count,
		                calc.Col(LogicalType::BIGINT, ColumnBinding(AddCounts(std::move(classes_counted)), 0)));
	}
};

idx_t DirectSkippedInstances::Reads() const {
	idx_t reads = 0;
	bool by_row = false;
	for (auto &clause : clauses) {
		by_row = by_row || clause.PerRow();
		reads += clause.PerRow() ? 0 : 1 + (clause.CountsClasses() ? 1 : 0);
	}
	return reads + (by_row ? 1 : 0);
}

void DirectSkippedInstances::Count(Optimizer &optimizer, DirectSourceReader &reader) const {
	if (!clauses.empty()) {
		reader.Gate(Plan(*this, optimizer, reader).Verdict());
	}
}

} // namespace duckdb
