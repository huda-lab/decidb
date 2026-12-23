#pragma once

#include <map>

#include "duckdb/common/common.hpp"
#include "duckdb/optimizer/decide/direct/direct_rule.hpp"
#include "duckdb/planner/column_binding.hpp"
#include "duckdb/planner/expression.hpp"

namespace duckdb {

class ClientContext;
class DirectSourceReader;
class LogicalDecide;
class Optimizer;

//! The constraint instances a direct plan skips because data they read is NULL (language/decisions.md D96), counted and
//! warned of as the solver path does (DecideSkippedInstancesWarning). A rule's plan reads a NULL limit as no limit and
//! says nothing, so the driver counts beside it, once for every rule: a side aggregate over reads of the source whose
//! one-row verdict, computed before the rule's rows are released, prints the warning (DirectSourceReader::Gate).
//!
//! A row constraint loses the rows it keeps where its bound, a coefficient or a decision's key is NULL; one that reads
//! no per-row decision is the same constraint on every row that agrees on what it reads, and counts once. A constraint
//! over reducers loses a group whose limit is NULL, or one where every row a reducer's `when` keeps has a NULL. A
//! reducer whose `when` keeps no row of the group has no value by the query's own design, so its group is not counted.
//! What no constraint of the query can lose costs no read: NOT NULL columns, columns whose statistics hold no NULL, and
//! a bound's reducer over such values.
class DirectSkippedInstances {
public:
	//! Reads the clauses of `decide`, before the driver takes its source and its bounds' reducers.
	DirectSkippedInstances(ClientContext &context, const LogicalDecide &decide);

	//! The reads of the source Count takes.
	idx_t Reads() const;
	//! Counts them over reads of `reader`, which it gates by the verdict. Nothing with no read to take.
	void Count(Optimizer &optimizer, DirectSourceReader &reader) const;

private:
	class Plan;
	struct Clause;

	//! A reducer over decisions of a comparison: the rows its written `when` keeps (null for every row), and the NULL
	//! tests of what it reads there that some row may fail.
	struct Reducer {
		unique_ptr<Expression> when;
		vector<unique_ptr<Expression>> tests;
	};
	//! One comparison: a clause's, or one end of a BETWEEN's.
	struct Comparison {
		unique_ptr<Expression> when;
		//! What it reads outside its reducers and may be NULL.
		vector<unique_ptr<Expression>> data;
		vector<Reducer> reducers;
	};
	//! A clause as written, whose comparisons share its instances.
	struct Clause {
		string text;
		bool aggregate = false;
		//! A row constraint that reads no per-row decision, and what tells its instances apart, over the source.
		bool shared = false;
		vector<unique_ptr<Expression>> fields;
		vector<DirectKeyElement> by;
		vector<DirectKeyElement> classes;
		vector<Comparison> comparisons;

		//! Whether a class of its `per K:` may have no row in a group of its `by` key, which is an instance of its own.
		bool CountsClasses() const {
			return !classes.empty() && !by.empty();
		}
		//! Whether each kept row is an instance, so that one read counts every such clause.
		bool PerRow() const {
			return !aggregate && !shared;
		}
	};
	//! A reducer over data that a bound reads (DecideBoundAggregate), which has no value by design in a group where
	//! its `when` keeps no row.
	struct BoundReducer {
		ColumnBinding column;
		unique_ptr<Expression> when;
		vector<DirectKeyElement> key;
		//! The bound reducers its argument reads, by their place in `bound_reducers`.
		vector<idx_t> inner;
	};

	//! Adds what tells the instances of a row constraint apart (DecideCanonicalizer::CollectSignatureFields, as the
	//! solver path's tree reads it): each decision's key, each bound reducer's key and each column its data reads.
	void AddFields(ClientContext &context, const LogicalDecide &decide, const Expression &comparison, Clause &clause);

	//! The clauses that may lose an instance.
	vector<Clause> clauses;
	vector<BoundReducer> bound_reducers;
};

} // namespace duckdb
