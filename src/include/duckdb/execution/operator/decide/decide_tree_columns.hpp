//===----------------------------------------------------------------------===//
//                         DeciDB
//
// duckdb/execution/operator/decide/decide_tree_columns.hpp
//
// The bottom-up half's values (language/guide.md §6.1): each node's programs computed over its entries, one executor
// per window of entries, and read as stage 08 reads a coefficient or a bound, so a value and a message are those of the
// coefficient or bound.
//===----------------------------------------------------------------------===//

#pragma once

#include "duckdb/execution/operator/decide/decide_absence.hpp"
#include "duckdb/execution/operator/decide/decide_debug.hpp"
#include "duckdb/execution/operator/decide/decide_descent.hpp"
#include "duckdb/execution/operator/decide/decide_frame_map.hpp"
#include "duckdb/function/aggregate_function.hpp"
#include "duckdb/storage/arena_allocator.hpp"

#include <functional>

namespace duckdb {

class ClientContext;
struct DecideSourceNames;
struct KeyedMapping;

//! A G over data's value per slot (language/guide.md §6.1): one AggregateFunction state per slot in a dense array, as
//! DuckDB's PerfectAggregateHashTable lays out its groups, updated a window of members at a time and finalized once.
//! The tree's columns fold a data reducer here (DecideTreeColumns::Folds).
class DecideAggregateStates {
public:
	//! `slots` states of `aggregate`. A slot that reads a NaN is NaN, whatever the aggregate: SQL's SUM gives one, and
	//! its MIN passes over it. Its reader refuses it (ThrowInvalidValue), a value over data first by its data check.
	//! A count counts a NaN.
	DecideAggregateStates(ClientContext &context, const BoundAggregateExpression &aggregate, idx_t slots);
	~DecideAggregateStates();
	//! Folds member i, entry `members[i]` of each argument's values over the operand's entries, into the state of slot
	//! `slots[i]`. A NaN of its first argument makes the slot NaN.
	void Update(const vector<const Vector *> &arguments, const vector<idx_t> &members, const vector<idx_t> &slots);
	//! Each slot's value; a slot that folded no member holds what the aggregate gives no rows.
	vector<Value> Finalize();

private:
	const BoundAggregateExpression &aggregate;
	ArenaAllocator allocator;
	AggregateInputData input;
	idx_t slot_count;
	idx_t state_size;
	data_ptr_t states;
	const bool carries_nan;
	//! Per slot, whether a member it folded held a NaN.
	vector<bool> read_nan;
};

//! `decide_debug`'s `inject=node:data:value`, a test's stand-in for a node's data value, which shows a parent reads the
//! bottom-up values (L7), checked against `tree`: the node must be a G over data.
DecideTreeInjection ReadDecideTreeInjection(const DecideTree &tree, const DecideDebug &debug);

//! A node's programs on its entries (DecideNode::programs), computed once its descent is finished: each program's
//! values on every entry, and the entries its evaluation raised on, with the error, which a read of the entry raises
//! (DecideEvaluateWindow): an entry nothing reads raises nothing.
class DecideTreeColumns {
public:
	DecideTreeColumns(const DecideTree &tree, const DecideDescent &descent, ClientContext &context,
	                  const DecideSourceNames &names, const vector<ConstraintSourceInfo> &sources,
	                  const DecideDebug &debug);
	~DecideTreeColumns();

	//! `program` on each of `node`'s entries `reads` marks, as stage 08 reads a coefficient or a bound
	//! (ExtractDoubleColumn): signed, and 0 on the others and where it is NULL, which `nulls` marks; with no `nulls` a
	//! NULL is an internal error, as for an objective's coefficient. A value or an error on an entry it does not read
	//! is never read. A value that is not finite is named where its expression stands in the query
	//! (ThrowInvalidValue).
	vector<double> Numbers(idx_t node, idx_t program, const vector<bool> &reads, vector<bool> *nulls);
	//! Of the entries of `node` that `reads` marks, those at which `program` is NULL, which is what a definition
	//! reads for its absence on the rows it keeps, and what its evaluation raised there, raised: no value is checked,
	//! which the clause's read of the program does (Numbers). Empty where the program is NULL on no entry.
	vector<bool> NullEntries(idx_t node, idx_t program, const vector<bool> &reads);
	//! `program` on the entries `entries` of `node`, as written: what its variants' names read (DecideBody::names).
	//! What it raises is never read: the descent read the same key, and the clause the same value.
	shared_ptr<Vector> ValuesAt(idx_t node, idx_t program, const vector<idx_t> &entries);
	//! The entries of `node` its member tests keep (DecideNode::tests), the rows a reducer's terms are read on: its
	//! other programs are read on these alone.
	const vector<bool> &Tested(idx_t node);
	//! The entries of `node` on which `term` has a value on at least one represented row. For a non-row node, rows
	//! represented by one entry may differ in whether the term has a value; callers still apply absence per row when
	//! they emit the term's value (D84).
	const vector<bool> &ReadEntries(idx_t node, const DecideTerm &term, vector<bool> &present);
	//! The one "no value" rule over this pass's reads (DecideAbsence).
	const DecideAbsence &Absence() const {
		return absence;
	}
	DecideAbsence &Absence() {
		return absence;
	}
	//! The frames' maps over the input's `num_rows` rows (language/guide.md §5.6), each from its O's timelines and
	//! positions (SelectDecideFramePeers), and each frame's columns
	//! (SkipDecideFrameNullReads, ComputeDecideFrameColumns), every expression they read a program on the frame's O
	//! (DecideFrameColumnPrograms): read once the descent is finished, before any program that reads a frame. What a
	//! frame refuses is raised: its range's limit and its partition (D75), a position of two payloads it reads (D73).
	void ReadFrames(const vector<DecideFrameSpec> &frames, idx_t num_rows, vector<DecideFrameMap> &maps);
	//! Frame column `column`'s value at `row` (DecideFrameReads::columns), as ReadFrames computed it.
	Value FrameValue(idx_t column, idx_t row) const;
	//! Frame column `column`, by row.
	const Vector &FrameColumn(idx_t column) const {
		return *frame_values.values[column];
	}
	//! The name of the position frame `frame` holds `row` at: its order key's least spelling over its rows (D69).
	Value PositionName(idx_t frame, idx_t row) const;
	//! Of the entries `reads` marks, the first of each instance of `node` in a class of its key, in row order: a
	//! reducer per K reads each variant of a class once in each group, at its first row (language/guide.md §5.1, §7.1),
	//! however many entries the variant holds, and nothing of a row in no class.
	vector<bool> FirstOfEachInstance(idx_t node, const vector<bool> &reads) const;

	//! The value of a G over data in each of its slots: its function folded over its operand's members there
	//! (DecideAggregateStates).
	const vector<Value> &Folds(idx_t reducer);
	//! Each data check's message, a hidden root's, where it is not NULL, raised.
	void CheckData();

	//! Each node's programs the evaluation computed, on each of its entries by its row, with the entry's instance
	//! (`decide_debug` `values`): what a node holds once it is read, as the deck's bottom-up pages show it.
	string Dump() const;

private:
	struct ProgramColumn;
	struct NodeColumns;

	//! The clause, or the objective, program `program` of `node` belongs to: its owner's (DecideProgram::owner), else
	//! the node's own; none for a node that holds neither, nor a definition's value.
	DecideClauseRef ClauseOf(idx_t node, const DecideProgram &program) const;

	const DecideTree &tree;
	const DecideDescent &descent;
	ClientContext &context;
	const DecideSourceNames &names;
	//! The clauses as written (LogicalDecide::constraint_sources), which a message about a value names (ClauseOf).
	const vector<ConstraintSourceInfo> &sources;
	vector<unique_ptr<NodeColumns>> nodes;
	DecideAbsence absence;
	const vector<DecideFrameMap> *frame_maps = nullptr;
	//! Each frame column's value on every row, of `frame_rows`, and the error a row carries, read where a reader
	//! reaches the row.
	DecideFrameColumnValues frame_values;
	idx_t frame_rows = 0;
	struct FramePeer {
		idx_t slot;
		idx_t position;
	};
	//! Per frame, each peer's timeline slot and position (DecideNodeTimelines), which name it.
	vector<vector<FramePeer>> frame_peers;

	//! Per G over data, its folds, once computed; per G, the slot each row lies in, once read.
	unordered_map<idx_t, vector<Value>> folds;
	unordered_map<idx_t, vector<idx_t>> row_slots;
	DecideTreeInjection injection;

	NodeColumns &Computed(idx_t node);
	//! `node`'s programs that read no frame column, with no frame read in its layout: an O's own frame columns are
	//! computed from them, before its other programs read those columns.
	NodeColumns &FramePrograms(idx_t node);
	//! `node`'s programs not computed yet, each with its holes' values; with `frames` false only those that read no
	//! frame column. A program reading a frame column at an entry whose row carries an error raises that error there.
	void ComputeNode(idx_t node, NodeColumns &columns, bool frames);
	//! Whether `program` of `node` reads one of its frame columns.
	bool ReadsFrame(idx_t node, idx_t program) const;
	//! A frame column's value carries the error its row raised (DecideFrameValues), which `program` of `node`, reading
	//! it there, raises as reading the row raises it.
	void CarryFrameErrors(idx_t node, idx_t program, ProgramColumn &column);
	//! A frame's map from the timelines and positions of its O `node` (DecideNodeTimelines): its anchors, timelines
	//! and peers, which SelectDecideFramePeers selects from; and each peer's timeline slot and position, which D73
	//! names a position of two payloads by.
	DecideFrameMap FrameMap(const DecideFrameSpec &frame, idx_t node, idx_t num_rows, vector<FramePeer> &peers);
	//! The offsets and the stride of the frame of the O `node` at each of `map`'s anchors (D77).
	void ReadFrameCounts(const DecideFrameSpec &frame, idx_t node, DecideFrameMap &map);
	//! D75 over the anchors of the O `node`: each class of its partition key lies in one timeline.
	void CheckPartition(const DecideFrameSpec &frame, idx_t node);
	//! The program on a frame's O that computes each expression its columns read (DecideFrameColumnPrograms) and each
	//! payload term's coefficient of a range over decisions, its helper: the linked O and the program.
	std::unordered_map<const Expression *, pair<idx_t, idx_t>> FrameExpressions() const;
	//! `program` of the O `node` on the rows `rows` marks, its anchors there, as a frame's block reads it
	//! (DecideFrameRead).
	DecideFrameValues FrameRows(idx_t node, idx_t program, const vector<bool> &rows);
	//! D73, frame after frame, position after position: a position of two payloads a frame reads is refused, once the
	//! decisions' classes are known.
	void CheckPositions(const vector<DecideFrameSpec> &frames);
	//! Each entry of `node`'s value of its hole `hole`, a vector over its entries: the fold of the hole's G in the slot
	//! the entry's row reads, or a frame's column at the entry's row.
	unique_ptr<Vector> HoleValues(idx_t node, idx_t hole);
	//! Which of its entries the node's member tests keep, and the errors they raise.
	void ReadTests(idx_t node, NodeColumns &columns);
	//! Raises the error of `program` on the first entry `reads` marks that has one.
	void Report(idx_t node, idx_t program, const vector<bool> &reads);
};

} // namespace duckdb
